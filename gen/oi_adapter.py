#!/usr/bin/env python3
"""Stdio ACP adapter that drives Open Interpreter 0.4.3 in-process.

Protocol on stdout only (one JSON-RPC 2.0 message per line). Everything else goes to stderr.

How the agent is driven:
- interpreter.chat(message, display=False, stream=True) runs in a worker thread per prompt.
- auto_run stays False. Each code block the model writes arrives as a "confirmation" chunk
  before it runs. The adapter asks session/request_permission for it. Allow resumes the
  generator (code runs). Reject closes the generator, so the code never runs.
- Files named in the prompt that are inside the session folder are added to the model
  request only after session/request_permission allows it.
- File changes are found by comparing a snapshot of the session folder before and after each
  allowed code block, then reported as tool_call / tool_call_update with diff items.
"""
import json
import os
import re
import sys
import threading
import traceback
import uuid

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

# Protocol goes to the real stdout buffer. Anything else printed by the agent goes to stderr.
_PROTO = sys.stdout.buffer
sys.stdout = sys.stderr
try:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

MODELS = [m.strip() for m in os.environ.get("ADAPTER_MODELS", "gpt-4o,gpt-4o-mini").split(",") if m.strip()]
START_MODEL = os.environ.get("ADAPTER_MODEL", "").strip() or MODELS[0]
EFFORTS = ["low", "high"]
SNAP_MAX_FILES = 3000
SNAP_TEXT_MAX = 256 * 1024
READ_MAX = 256 * 1024
TOKEN_RE = re.compile(r"[^\s'\"`<>()\[\]{},;]+")
SURR_RE = re.compile(r"[\ud800-\udfff]")  # lone surrogates cannot be encoded as UTF-8


def clean_text(s):
    return SURR_RE.sub("�", s)

_send_lock = threading.Lock()
_pending = {}
_pending_lock = threading.Lock()
_next_req_id = [1000]
sessions = {}
_state_lock = threading.Lock()  # guards sess.turn; never held while sending


class _Cancelled(Exception):
    """Raised inside run_turn to leave the turn body when cancel arrived before the model call."""


def log(*parts):
    print("[oi-adapter]", *parts, file=sys.stderr, flush=True)


def send(msg):
    data = (clean_text(json.dumps(msg, ensure_ascii=False)) + "\n").encode("utf-8")
    with _send_lock:
        _PROTO.write(data)
        _PROTO.flush()


def rpc_error(req_id, code, message):
    send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def emit_update(sess, turn, update):
    if turn is not None and turn.cancelled.is_set():
        return
    send({"jsonrpc": "2.0", "method": "session/update",
          "params": {"sessionId": sess.id, "update": update}})


class Turn:
    def __init__(self, req_id):
        self.req_id = req_id
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.done = False

    def finish(self, result=None, error=None):
        with self.lock:
            if self.done:
                return
            self.done = True
        if error is not None:
            send({"jsonrpc": "2.0", "id": self.req_id, "error": error})
        else:
            send({"jsonrpc": "2.0", "id": self.req_id, "result": result})


class Session:
    def __init__(self, sid, cwd):
        self.id = sid
        self.cwd = cwd
        self.model = START_MODEL
        self.effort = EFFORTS[0]
        self.turn = None
        self.worker = None
        self.oi = None
        self.running_code = False  # True while an allowed code block is running in OI


def client_request(method, params, cancelled):
    """Send a request to the client and wait for its reply. Returns None if cancelled first."""
    with _pending_lock:
        rid = _next_req_id[0]
        _next_req_id[0] += 1
        slot = {"event": threading.Event(), "msg": None}
        _pending[rid] = slot
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    while not slot["event"].wait(0.2):
        if cancelled():
            with _pending_lock:
                _pending.pop(rid, None)
            return None
    return slot["msg"]


def ask_permission(sess, turn, tool_call_id, title, kind, text):
    """Real session/request_permission round trip. True only on an allow answer."""
    if turn.cancelled.is_set():
        return False
    params = {
        "sessionId": sess.id,
        "toolCall": {
            "toolCallId": tool_call_id,
            "title": title,
            "kind": kind,
            "status": "pending",
            "content": [{"type": "content", "content": {"type": "text", "text": text}}],
            "locations": [],
        },
        "options": [
            {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
            {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
        ],
    }
    reply = client_request("session/request_permission", params, turn.cancelled.is_set)
    if reply is None or "error" in reply:
        return False
    outcome = (reply.get("result") or {}).get("outcome") or {}
    if outcome.get("outcome") != "selected":
        return False
    return "allow" in str(outcome.get("optionId", "")).lower()


def tool_update(sess, turn, tool_call_id, status, content=None, locations=None):
    update = {"sessionUpdate": "tool_call_update", "toolCallId": tool_call_id, "status": status}
    if content is not None:
        update["content"] = content
    if locations is not None:
        update["locations"] = locations
    emit_update(sess, turn, update)


def snapshot(cwd):
    snap = {}
    count = 0
    for root, dirs, files in os.walk(cwd):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            count += 1
            if count > SNAP_MAX_FILES:
                return snap
            path = os.path.join(root, name)
            try:
                st = os.stat(path)
                data = None
                if st.st_size <= SNAP_TEXT_MAX:
                    with open(path, "rb") as f:
                        data = f.read()
                snap[os.path.relpath(path, cwd)] = (data, st.st_size, st.st_mtime_ns)
            except OSError:
                pass
    return snap


def decode(data):
    return None if data is None else data.decode("utf-8", errors="replace")


def file_changes(cwd, before):
    after = snapshot(cwd)
    diffs = []
    for rel in sorted(set(before) | set(after)):
        b, a = before.get(rel), after.get(rel)
        if b is not None and a is not None:
            if b[0] is not None and a[0] is not None:
                if b[0] == a[0]:
                    continue
            elif b[0] is None and a[0] is None and b[1:] == a[1:]:
                continue
        elif b is None and a is None:
            continue
        diffs.append({
            "type": "diff",
            "path": os.path.join(cwd, rel),
            "oldText": decode(b[0]) if b is not None else None,
            "newText": decode(a[0]) if a is not None else None,
        })
    return diffs


def inside(root, path):
    try:
        return os.path.commonpath([root, path]) == root and path != root
    except ValueError:
        return False


def mentioned_files(text, cwd):
    """Files named in the prompt that resolve to a real file inside the session folder."""
    root = os.path.realpath(cwd)
    found, seen = [], set()
    for raw in TOKEN_RE.findall(text):
        tok = raw.rstrip(".:!?")
        if "." not in os.path.basename(tok) or tok in seen:
            continue
        seen.add(tok)
        cand = tok if os.path.isabs(tok) else os.path.join(cwd, tok)
        real = os.path.realpath(cand)
        if inside(root, real) and os.path.isfile(real):
            found.append(real)
    return found[:5]


def attach_mentions(sess, turn, text):
    """Add named session files to the model request, only after permission."""
    blocks = []
    for path in mentioned_files(text, sess.cwd):
        rel = os.path.relpath(path, sess.cwd)
        tid = "read-" + uuid.uuid4().hex[:8]
        emit_update(sess, turn, {"sessionUpdate": "tool_call", "toolCallId": tid,
                                 "title": f"Read {rel}", "kind": "read", "status": "pending",
                                 "locations": [{"path": path}]})
        if not ask_permission(sess, turn, tid, f"Add {rel} to the model context", "read",
                              f"Read {rel} and send it to the model"):
            tool_update(sess, turn, tid, "failed", [{"type": "content", "content": {
                "type": "text", "text": "Rejected; file not sent to the model"}}])
            continue
        try:
            with open(path, "rb") as f:
                data = f.read(READ_MAX)
        except OSError as e:
            tool_update(sess, turn, tid, "failed", [{"type": "content", "content": {
                "type": "text", "text": f"Could not read: {e}"}}])
            continue
        tool_update(sess, turn, tid, "completed", [{"type": "content", "content": {
            "type": "text", "text": f"Sent {rel} to the model"}}], [{"path": path}])
        body = data.decode("utf-8", errors="replace")
        blocks.append(f"\n\nContents of {rel}:\n```\n{body}\n```")
    return text + "".join(blocks)


def make_interpreter(sess):
    from interpreter import OpenInterpreter
    from interpreter.core.llm.llm import fixed_litellm_completions

    oi = OpenInterpreter(
        auto_run=False,
        safe_mode="off",
        offline=True,
        disable_telemetry=True,
        conversation_history=False,
        multi_line=False,
    )
    llm = oi.llm
    llm.model = "openai/" + sess.model
    llm.api_base = os.environ.get("OPENAI_API_BASE") or os.environ.get("OPENAI_BASE_URL")
    llm.api_key = os.environ.get("OPENAI_API_KEY")
    llm.supports_vision = False
    # Text path: OI runs only fenced code blocks from the content stream. Function-calling
    # models get an "execute" tool; their tool-call arguments are turned into the same fence
    # form in completions() below, so one permission gate sees every kind of code.
    llm.supports_functions = False
    # OI trims the request to context_window and silently drops the oldest text. Turn that off:
    # the full prompt is sent, and one too big for the real model comes back as a model error.
    llm.context_window = None
    disable_stream_token_count()
    disable_context_trim()

    def completions(**params):
        # Effort goes in the request body, read at request time so a change applies to the next call.
        params["extra_body"] = {"reasoning_effort": sess.effort}
        if fn_capable:
            params["tools"] = [EXEC_TOOL]
        yield from tool_calls_as_fences(fixed_litellm_completions(**params))

    fn_capable = False
    try:
        import litellm
        fn_capable = bool(litellm.supports_function_calling(sess.model))
    except Exception:
        fn_capable = False
    llm.completions = completions
    return oi


EXEC_TOOL = {
    "type": "function",
    "function": {
        "name": "execute",
        "description": "Run code on the user's machine in the session folder.",
        "parameters": {
            "type": "object",
            "properties": {
                "language": {"type": "string", "description": "python, shell, javascript, ..."},
                "code": {"type": "string"},
            },
            "required": ["language", "code"],
        },
    },
}


_stream_patched = [False]


def disable_stream_token_count():
    """litellm counts tokens over the whole reply when a stream ends, only for usage and cost.
    tiktoken takes about 15 s on a 200 KB unbroken line and overflows its stack on a 1 MB reply,
    which stalls or kills the turn. OI does not use that usage figure, so it is skipped here."""
    if _stream_patched[0]:
        return
    _stream_patched[0] = True
    try:
        from litellm.litellm_core_utils import streaming_chunk_builder_utils as scu
        from litellm.types.utils import Usage

        def calculate_usage(self, chunks, model, completion_output, messages=None,
                            reasoning_tokens=None):
            return Usage()

        scu.ChunkProcessor.calculate_usage = calculate_usage
    except Exception:
        log("could not disable stream token counting:", traceback.format_exc())


def disable_context_trim():
    """OI's llm.run trims the request to a token budget (8000 tokens when the model is unknown) and
    drops the oldest text without saying so. Replace the trim with a no-op: the full text is sent,
    and a request too big for the real model fails with the provider's own error."""
    try:
        import tokentrim
        tokentrim.trim = lambda messages, *args, **kwargs: messages
    except Exception:
        log("could not disable context trimming:", traceback.format_exc())


def _field(obj, name):
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _fence_pieces(text):
    """Split text so each fence marker is its own piece and the language line is its own piece.
    OI's text parser drops the language cleanly only when the fence and the language arrive apart."""
    pieces = []
    for i, part in enumerate(text.split("```")):
        if i:
            pieces.append("```")
        if not part:
            continue
        if i and "\n" in part:
            head, _, rest = part.partition("\n")
            pieces.append(head + "\n")
            if rest:
                pieces.append(rest)
        else:
            pieces.append(part)
    return pieces


def tool_calls_as_fences(stream):
    """Normalize the content stream for OI's text parser, and turn tool-call arguments into one
    fenced code block at the end of the stream."""
    calls = {}
    pending = ""  # trailing backticks held back until the next chunk shows whether they form a fence
    for chunk in stream:
        choices = _field(chunk, "choices") or []
        delta = _field(choices[0], "delta") if choices else None
        if delta is not None:
            for tc in (_field(delta, "tool_calls") or []):
                idx = _field(tc, "index") or 0
                fn = _field(tc, "function")
                entry = calls.setdefault(idx, {"name": "", "args": ""})
                if _field(fn, "name"):
                    entry["name"] += _field(fn, "name")
                if _field(fn, "arguments"):
                    entry["args"] += _field(fn, "arguments")
        content = _field(delta, "content") if delta is not None else None
        if isinstance(content, str) and content:
            text = pending + content
            pending = ""
            stripped = text.rstrip("`")
            if len(stripped) != len(text):
                pending = text[len(stripped):]
                text = stripped
            for piece in _fence_pieces(text):
                yield {"choices": [{"index": 0, "delta": {"content": piece}}]}
            continue
        yield chunk
    if pending:
        for piece in _fence_pieces(pending):
            yield {"choices": [{"index": 0, "delta": {"content": piece}}]}
    for idx in sorted(calls):
        entry = calls[idx]
        try:
            args = json.loads(entry["args"])
        except ValueError:
            log("ignored tool call with bad arguments")
            continue
        if not isinstance(args, dict):
            continue
        if entry["name"] in ("python", "functions"):
            language = "python"
            code = args.get("code", "")
        else:
            language = str(args.get("language") or "python")
            code = str(args.get("code") or "")
        if code.strip():
            fence = "\n```" + language + "\n" + code + "\n```\n"
            yield {"choices": [{"index": 0, "delta": {"content": fence}}]}


def run_turn_safe(sess, turn, text):
    """Runs run_turn. A BaseException from a native library (not an Exception) still gets one reply."""
    try:
        run_turn(sess, turn, text)
    except BaseException as e:
        log("turn failed:", repr(e)[:300])
        with _state_lock:
            if sess.turn is turn:
                sess.turn = None
        if turn.cancelled.is_set():
            turn.finish({"stopReason": "cancelled"})
        else:
            turn.finish(error={"code": -32603, "message": f"model error: {type(e).__name__}"})


def run_turn(sess, turn, text):
    gen = None
    denied = False
    open_tool = None
    prev_cwd = os.getcwd()
    mark = len(sess.oi.messages)  # messages before this turn, for rollback
    result, error = None, None
    try:
        drain_stale_output(sess)
        os.chdir(sess.cwd)
        message = attach_mentions(sess, turn, text)
        if turn.cancelled.is_set():
            raise _Cancelled()
        gen = sess.oi.chat(message, display=False, stream=True)
        for chunk in gen:
            if turn.cancelled.is_set():
                break
            content = chunk.get("content")
            if chunk.get("type") == "confirmation":
                info = content if isinstance(content, dict) else {}
                lang = str(info.get("format", "code"))
                code = str(info.get("content", ""))
                tid = "exec-" + uuid.uuid4().hex[:8]
                before = snapshot(sess.cwd)
                emit_update(sess, turn, {"sessionUpdate": "tool_call", "toolCallId": tid,
                                         "title": f"Run {lang} code", "kind": "execute",
                                         "status": "pending",
                                         "content": [{"type": "content", "content": {
                                             "type": "text", "text": code}}],
                                         "locations": []})
                if not ask_permission(sess, turn, tid, f"Run {lang} code in the session folder",
                                      "execute", code):
                    denied = True
                    tool_update(sess, turn, tid, "failed", [{"type": "content", "content": {
                        "type": "text", "text": "Rejected; code not run"}}])
                    sess.oi.messages.append({
                        "role": "computer", "type": "console", "format": "output",
                        "content": "The user rejected this code. It was not run."})
                    break
                tool_update(sess, turn, tid, "in_progress")
                open_tool = (tid, before)
                sess.running_code = True
                continue
            if chunk.get("type") == "console" and chunk.get("format") == "output":
                log("code output:", str(content)[:300].replace("\n", " | "))
            if chunk.get("format") == "active_line" and content is None and open_tool:
                tid, before = open_tool
                open_tool = None
                sess.running_code = False
                diffs = file_changes(sess.cwd, before)
                locs = [{"path": d["path"]} for d in diffs]
                tool_update(sess, turn, tid, "completed", diffs or None, locs or None)
                continue
            if chunk.get("role") == "assistant" and chunk.get("type") == "message" \
                    and isinstance(content, str) and content:
                emit_update(sess, turn, {"sessionUpdate": "agent_message_chunk",
                                         "content": {"type": "text", "text": content}})
        if open_tool:
            tid, before = open_tool
            open_tool = None
            diffs = file_changes(sess.cwd, before)
            tool_update(sess, turn, tid, "completed", diffs or None,
                        [{"path": d["path"]} for d in diffs] or None)
        result = {"stopReason": "cancelled" if turn.cancelled.is_set() else "end_turn"}
    except _Cancelled:
        result = {"stopReason": "cancelled"}
    except Exception as e:
        log("turn error:", traceback.format_exc())
        if turn.cancelled.is_set():
            result = {"stopReason": "cancelled"}
        else:
            error = {"code": -32603, "message": f"model error: {str(e)[:500]}"}
    finally:
        if gen is not None:
            try:
                gen.close()
            except Exception:
                pass
        if sess.oi is not None:
            sess.oi.responding = False
            # A cancelled or failed turn, or one with no reply at all, leaves nothing in the
            # conversation the next turn sends. A bare user message would be merged into the next one.
            no_reply = len(sess.oi.messages) <= mark + 1
            if error is not None or not result or result.get("stopReason") != "end_turn" or no_reply:
                try:
                    del sess.oi.messages[mark:]
                except Exception:
                    pass
        sess.running_code = False
        try:
            os.chdir(prev_cwd)
        except OSError:
            pass
        with _state_lock:
            if sess.turn is turn:
                sess.turn = None
        if denied:
            log("code rejected; turn ends without running it")
    # The reply goes out only after the turn state is cleared, so the client's next prompt is accepted.
    if result is None and error is None:
        error = {"code": -32603, "message": "turn ended without a result"}
    turn.finish(result, error)


def config_options(sess):
    return [
        {"id": "model", "name": "Model", "category": "model", "type": "select",
         "currentValue": sess.model,
         "options": [{"value": m, "name": m} for m in MODELS]},
        {"id": "effort", "name": "Effort", "category": "thought_level", "type": "select",
         "currentValue": sess.effort,
         "options": [{"value": e, "name": e} for e in EFFORTS]},
    ]


def handle_request(msg):
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        send({"jsonrpc": "2.0", "id": req_id, "result": {
            "protocolVersion": 1,
            "agentCapabilities": {"loadSession": False,
                                  "promptCapabilities": {"image": False, "audio": False,
                                                         "embeddedContext": False}},
            "authMethods": [],
            "agentInfo": {"name": "open-interpreter-adapter", "version": "0.1"},
        }})
        return

    if method == "session/new":
        cwd = params.get("cwd")
        if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
            rpc_error(req_id, -32602, "session/new needs an absolute existing cwd")
            return
        sid = uuid.uuid4().hex
        sess = Session(sid, os.path.realpath(cwd))
        try:
            sess.oi = make_interpreter(sess)
        except Exception as e:
            rpc_error(req_id, -32603, f"could not start the agent: {e}")
            return
        sessions[sid] = sess
        send({"jsonrpc": "2.0", "id": req_id, "result": {
            "sessionId": sid, "configOptions": config_options(sess)}})
        return

    if method == "session/prompt":
        sess = sessions.get(params.get("sessionId"))
        if sess is None:
            rpc_error(req_id, -32602, "unknown sessionId")
            return
        if sess.turn is not None:
            rpc_error(req_id, -32000, "a turn is already running in this session")
            return
        if sess.worker is not None and sess.worker.is_alive():
            sess.worker.join(30)
            if sess.worker.is_alive():
                rpc_error(req_id, -32000, "the previous cancelled turn is still stopping")
                return
        text = clean_text("".join(b.get("text", "") for b in params.get("prompt", [])
                                  if isinstance(b, dict) and b.get("type") == "text"))
        turn = Turn(req_id)
        sess.turn = turn
        sess.worker = threading.Thread(target=run_turn_safe, args=(sess, turn, text), daemon=True)
        sess.worker.start()
        return

    if method == "session/set_config_option":
        sess = sessions.get(params.get("sessionId"))
        if sess is None:
            rpc_error(req_id, -32602, "unknown sessionId")
            return
        cfg, value = params.get("configId"), params.get("value")
        if sess.turn is not None:
            rpc_error(req_id, -32000, "cannot change options while a turn is running")
            return
        if cfg == "model" and value in MODELS:
            sess.model = value
            sess.oi.llm.model = "openai/" + value
        elif cfg == "effort" and value in EFFORTS:
            sess.effort = value
        else:
            rpc_error(req_id, -32602, f"unknown option {cfg!r} or value {value!r}")
            return
        send({"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": config_options(sess)}})
        return

    if req_id is not None:
        rpc_error(req_id, -32601, f"method not supported: {method}")


def drain_stale_output(sess):
    """Drop output lines left in OI's queues by a stopped process, so they never reach a new turn.
    Only called when no turn is running (the prompt handler joins the old worker first)."""
    for lang in list(_active_languages(sess).values()):
        q = getattr(lang, "output_queue", None)
        while q is not None and not q.empty():
            try:
                q.get_nowait()
            except Exception:
                break


def _active_languages(sess):
    try:
        return sess.oi.computer.terminal._active_languages
    except AttributeError:
        return {}


def _language_process(lang):
    """The OS process a language runs code in: the shell/subprocess Popen, or the Jupyter kernel."""
    proc = getattr(lang, "process", None)
    if proc is not None:
        return proc
    km = getattr(lang, "km", None)
    if km is None:
        return None
    prov = getattr(km, "provisioner", None)
    return getattr(prov, "process", None) or getattr(km, "kernel", None)


def stop_running_code(sess):
    """Kill the code OI is running for this session: each tracked language process and its whole
    tree (children first), then let OI's output loop end. Only PIDs of processes this adapter started."""
    try:
        import psutil
    except ImportError:
        psutil = None
    registry = _active_languages(sess)
    for name, lang in list(registry.items()):
        proc = _language_process(lang)
        if proc is None:
            continue  # not started: no process of this adapter to kill
        victims = []
        if psutil is not None:
            try:
                root = psutil.Process(proc.pid)
                victims = root.children(recursive=True) + [root]
            except Exception:
                victims = []
        for p in victims:
            try:
                p.kill()
            except Exception:
                pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        log("cancel: killed code process tree", name, [p.pid for p in victims] or [proc.pid])
        # Drop the language so the next code block starts a fresh process with a fresh output queue.
        # Output still in the old queue can then never reach a later turn.
        if registry.get(name) is lang:
            del registry[name]
        done = getattr(lang, "done", None)
        if done is not None:
            done.set()  # ends OI's output loop for the killed block (subprocess languages)
        if hasattr(lang, "finish_flag"):
            lang.finish_flag = True  # ends OI's loop for the killed kernel (Jupyter/Python)


def handle_cancel(params):
    sess = sessions.get(params.get("sessionId"))
    if sess is None:
        return
    with _state_lock:
        turn = sess.turn
        if turn is None:
            return
        # Clear the turn before the cancel reply goes out, so the next prompt is accepted.
        sess.turn = None
    turn.cancelled.set()
    if sess.running_code:
        try:
            stop_running_code(sess)
        except Exception:
            log("cancel: stop failed:", traceback.format_exc())
    # The worker thread is joined before the next prompt, so its rollback happens first.
    turn.finish({"stopReason": "cancelled"})


def dispatch(msg):
    if "method" in msg:
        if msg["method"] == "session/cancel":
            handle_cancel(msg.get("params") or {})
            return
        handle_request(msg)
        return
    # A reply to one of our client requests (permission)
    rid = msg.get("id")
    with _pending_lock:
        slot = _pending.pop(rid, None)
    if slot is not None:
        slot["msg"] = msg
        slot["event"].set()


def shutdown():
    for sess in list(sessions.values()):
        try:
            if sess.oi is not None:
                sess.oi.computer.terminate()
        except Exception:
            pass
    try:
        import psutil
        for child in psutil.Process().children(recursive=True):
            try:
                child.kill()
            except Exception:
                pass
    except Exception:
        pass


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            rpc_error(None, -32700, "parse error: line is not valid JSON")
            continue
        if not isinstance(msg, dict):
            rpc_error(None, -32600, "invalid request: a JSON-RPC message is an object")
            continue
        try:
            dispatch(msg)
        except Exception:
            log("dispatch error:", traceback.format_exc())
    shutdown()


if __name__ == "__main__":
    main()
