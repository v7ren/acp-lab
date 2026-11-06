#!/usr/bin/env python3
"""Aider driver for acp_core (see core/DRIVER-PROTOCOL.md). Runs Aider in-process, one driver per
session. Environment: AIDER_MODEL, optional AIDER_MODEL_2, OPENAI_API_BASE / OPENAI_API_KEY."""
import gc
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid

_OUT = sys.stdout.buffer
sys.stdout = sys.stderr   # Aider and litellm print to stdout; the protocol owns the real one

import psutil  # noqa: E402
import tiktoken.core as _tiktoken_core  # noqa: E402
from aider import models  # noqa: E402
from aider.coders import base_coder  # noqa: E402
from aider.coders.editblock_coder import EditBlockCoder  # noqa: E402
from aider.io import InputOutput  # noqa: E402
from aider.reasoning_tags import REASONING_TAG  # noqa: E402

EFFORTS = ["low", "medium", "high"]
DEFAULT_MODEL = "openai/gpt-4o-mini"
TOKEN_CHUNK = 4096
SHELL_SHOW_CHARS = 20000
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
SEARCH_LINE = re.compile(r"<{5,9} SEARCH\s*$")
REPLACE_LINE = re.compile(r">{5,9} REPLACE\s*$")
SEARCH_PREFIX = re.compile(r"<{0,9}( ?S?E?A?R?C?H?)?")
MAX_CANDIDATES = 2
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
LIST_SKIP_DIRS = {"node_modules", "__pycache__", "site-packages"}
LIST_BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".pdf", ".zip", ".gz", ".tar", ".7z",
                   ".exe", ".dll", ".so", ".dylib", ".pyc", ".pyd", ".class", ".jar", ".wasm", ".bin",
                   ".mp3", ".mp4", ".mov", ".wav", ".ttf", ".otf", ".woff", ".woff2", ".sqlite", ".db"}
LIST_MAX_FILES, LIST_MAX_VISITED, LIST_MAX_BYTES = 500, 5000, 256 * 1024

base_coder.RETRY_TIMEOUT = 4    # Aider's retry backoff gives up after about 8 s instead of 60 s
_orig_encode = _tiktoken_core.Encoding.encode
_out_lock = threading.Lock()
_tls = threading.local()


def _encode_in_chunks(self, text, *args, **kwargs):
    """tiktoken is quadratic on one long run of characters; counting in slices keeps it linear."""
    if len(text) <= 2 * TOKEN_CHUNK:
        return _orig_encode(self, text, *args, **kwargs)
    tokens = []
    for start in range(0, len(text), TOKEN_CHUNK):
        tokens.extend(_orig_encode(self, text[start:start + TOKEN_CHUNK], *args, **kwargs))
    return tokens


_tiktoken_core.Encoding.encode = _encode_in_chunks


def send(obj):
    data = (json.dumps(obj) + "\n").encode("ascii")
    with _out_lock:
        _OUT.write(data)
        _OUT.flush()


def clean(obj):
    """Copy of obj with lone surrogates replaced, so it can be sent to a model."""
    if isinstance(obj, str):
        return LONE_SURROGATE.sub("�", obj)
    if isinstance(obj, dict):
        return {(clean(k) if isinstance(k, str) else k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(clean(v) for v in obj)
    return obj


def kill_tree(pid):
    try:
        root = psutil.Process(pid)
    except psutil.Error:
        return
    victims = {}
    for _ in range(10):
        try:
            fresh = [p for p in root.children(recursive=True) if p.pid not in victims]
        except psutil.Error:
            break
        if not fresh:
            break
        for p in fresh:
            victims[p.pid] = p
            _kill(p)
    _kill(root)
    psutil.wait_procs(list(victims.values()) + [root], timeout=5)


def _kill(proc):
    try:
        proc.kill()
    except psutil.Error:
        pass


def run_cmd(command, verbose=False, error_print=None, cwd=None):
    """Replaces Aider's run_cmd so a cancelled turn can stop its command and the whole tree."""
    turn = getattr(_tls, "turn", None)
    if turn is None or turn.cancelled():
        return 1, "not run: the turn was cancelled"
    try:
        proc = subprocess.Popen(command, shell=True, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    except OSError as err:
        return 1, str(err)
    if not turn.track(proc):
        kill_tree(proc.pid)
        return 1, "not run: the turn was cancelled"
    chunks = []
    reader = threading.Thread(target=lambda: [chunks.append(p) for p in iter(lambda: proc.stdout.read(4096), b"")],
                              daemon=True)
    tid = "shell-" + uuid.uuid4().hex[:12]
    send({"t": "tool_start", "turn": turn.n, "id": tid, "title": command, "kind": "execute",
          "input": {"command": command}})
    reader.start()
    try:
        while proc.poll() is None and not turn.cancelled():
            time.sleep(0.05)
        if proc.poll() is None:
            kill_tree(proc.pid)
            proc.wait(timeout=5)
    finally:
        turn.untrack(proc)
    reader.join(5)
    output = b"".join(chunks).decode("utf-8", "replace")
    if turn.cancelled():
        output += "\n[cancelled]"
    rc = proc.returncode
    shown = output if len(output) <= SHELL_SHOW_CHARS else output[:SHELL_SHOW_CHARS] + "\n[output cut]"
    send({"t": "tool_end", "turn": turn.n, "id": tid, "status": "completed" if rc == 0 else "failed",
          "text": shown or "(no output)", "exit": rc})
    return (1, output) if turn.cancelled() else (rc, output)


base_coder.run_cmd = run_cmd


class BlockFilter:
    """Cuts Aider's SEARCH/REPLACE blocks out of the streamed answer text, piece by piece.

    A block is: a filename line, then a SEARCH line, the search and replace lines, a REPLACE line,
    and optionally a closing fence. Everything else is prose and streams as it arrives. A prose line
    with no space in it may be the filename, so it is held back until the next line shows whether a
    SEARCH line follows; a block's filename is then dropped, never shown."""

    def __init__(self):
        self.mode = "prose"       # prose | edit (inside a block) | after (just past REPLACE)
        self.buf = ""
        self.committed = False    # the current line is prose and its text is already shown
        self.dropping = False     # the rest of the current line is a closing fence: dropped
        self.candidates = []      # held-back single-word prose lines, oldest first

    def _release(self):
        out, self.candidates = self.candidates, []
        return out

    def feed(self, piece):
        out = []
        self.buf += piece
        while True:
            if self.dropping:
                nl = self.buf.find("\n")
                if nl < 0:
                    self.buf = ""
                    break
                self.buf = self.buf[nl + 1:]
                self.dropping = False
                continue
            if self.mode == "edit":
                nl = self.buf.find("\n")
                if nl < 0:
                    break
                line, self.buf = self.buf[:nl], self.buf[nl + 1:]
                if REPLACE_LINE.match(line):
                    self.mode = "after"
                continue
            if self.committed:
                nl = self.buf.find("\n")
                if nl < 0:
                    out.append(self.buf)
                    self.buf = ""
                    break
                out.append(self.buf[:nl + 1])
                self.buf = self.buf[nl + 1:]
                self.committed = False
                continue
            nl = self.buf.find("\n")
            line = self.buf if nl < 0 else self.buf[:nl]
            if self.mode == "after":
                if line.startswith("```"):
                    self.mode = "prose"
                    self.dropping = True
                    continue
                if nl < 0 and "```".startswith(line):
                    break
                self.mode = "prose"
            if nl < 0:
                if not line or SEARCH_PREFIX.fullmatch(line):
                    break
                if " " in line or "\t" in line:
                    out.extend(self._release())
                    self.committed = True
                    continue
                break
            self.buf = self.buf[nl + 1:]
            if SEARCH_LINE.match(line):
                self.candidates = []
                self.mode = "edit"
                continue
            text = line + "\n"
            if line.strip() and not any(c.isspace() for c in line) and len(line) <= 300:
                self.candidates.append(text)
                if len(self.candidates) > MAX_CANDIDATES:
                    out.append(self.candidates.pop(0))
            else:
                out.extend(self._release())
                out.append(text)
        return [s for s in out if s]

    def finish(self):
        out = []
        if self.mode != "edit" and not self.dropping:
            out.extend(self._release())
            if self.buf and not (self.mode == "after" or SEARCH_LINE.match(self.buf)):
                out.append(self.buf)
        self.buf, self.candidates, self.mode, self.dropping = "", [], "prose", False
        return [s for s in out if s]


class InlineThink:
    """Splits content text at think tags, which may be cut across pieces. Yields (is_reasoning, text)."""

    def __init__(self, names):
        self.tags = [f"<{n}>" for n in names] + [f"</{n}>" for n in names]
        self.opens = {f"<{n}>" for n in names}
        self.buf = ""
        self.inside = False

    def feed(self, piece):
        s, self.buf = self.buf + piece, ""
        out, i = [], 0
        while True:
            hits = [(s.find(t, i), t) for t in self.tags if s.find(t, i) >= 0]
            if not hits:
                break
            j, t = min(hits, key=lambda h: (h[0], -len(h[1])))
            if j > i:
                out.append((self.inside, s[i:j]))
            i = j + len(t)
            self.inside = t in self.opens
        rest = s[i:]
        for k in range(min(len(rest), max((len(t) for t in self.tags), default=1) - 1), 0, -1):
            if any(t.startswith(rest[-k:]) for t in self.tags):
                self.buf, rest = rest[-k:], rest[:-k]
                break
        if rest:
            out.append((self.inside, rest))
        return out

    def flush(self):
        out = [(self.inside, self.buf)] if self.buf else []
        self.buf = ""
        return out


def inside_root(root, path):
    base = os.path.normcase(os.path.realpath(root))
    full = os.path.normcase(os.path.realpath(path))
    try:
        return os.path.commonpath([base, full]) == base
    except ValueError:
        return False


def _looks_binary(full):
    try:
        with open(full, "rb") as f:
            return b"\0" in f.read(8192)
    except OSError:
        return True


def _read_file(path):
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as f:
            return f.read()
    except OSError:
        return ""


def list_session_files(root):
    """Relative paths of text files under root that Aider may offer: no hidden entries, venvs,
    binary or oversized files, or symlinks that leave the folder. Bounded."""
    out, visited = [], 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames) if not d.startswith(".") and d not in LIST_SKIP_DIRS
                       and not os.path.isfile(os.path.join(dirpath, d, "pyvenv.cfg"))]
        for name in sorted(filenames):
            visited += 1
            if visited > LIST_MAX_VISITED or len(out) >= LIST_MAX_FILES:
                return sorted(out)
            full = os.path.join(dirpath, name)
            if name.startswith(".") or os.path.splitext(name)[1].lower() in LIST_BINARY_EXT:
                continue
            if os.path.islink(full) and not inside_root(root, full):
                continue
            try:
                if not os.path.isfile(full) or os.path.getsize(full) > LIST_MAX_BYTES:
                    continue
            except OSError:
                continue
            if not _looks_binary(full):
                out.append(os.path.relpath(full, root))
    return sorted(out)


class Turn:
    """One prompt. cancel() makes it stale: its edits and commands are refused, its asks end at once."""

    def __init__(self, n, coder):
        self.n, self.coder = n, coder
        self.shell_allowed = False
        self.finished = threading.Event()
        self.last_error = None
        self.asks = {}                     # ask id -> {"ev": Event, "allow": bool}
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._procs = []

    def cancelled(self):
        return self._cancel.is_set()

    def cancel(self, wait=False):
        with self._lock:
            self._cancel.set()
            procs, self._procs = self._procs, []
            boxes = list(self.asks.values())
        for box in boxes:
            box["ev"].set()
        threads = [threading.Thread(target=kill_tree, args=(p.pid,), daemon=True) for p in procs]
        for th in threads:
            th.start()
        if wait:
            for th in threads:
                th.join(10)

    def track(self, proc):
        with self._lock:
            if self.cancelled():
                return False
            self._procs.append(proc)
            return True

    def untrack(self, proc):
        with self._lock:
            if proc in self._procs:
                self._procs.remove(proc)


class DriverIO(InputOutput):
    """Aider's InputOutput with no console output. Permission asks go to the core."""

    def __init__(self, agent):
        super().__init__(pretty=False, fancy_input=False, yes=False)
        self.agent = agent

    def confirm_ask(self, question, default="y", subject=None, explicit_yes_required=False,
                    group=None, allow_never=False):
        turn = getattr(_tls, "turn", None)
        if question == "Add command output to the chat?":
            # Aider's second shell question is never shown to the client: yes only if the command was allowed.
            if turn is None:
                return False
            allowed, turn.shell_allowed = turn.shell_allowed, False
            return allowed
        return self.agent.ask(question, subject, turn)

    def offer_url(self, url, prompt="Open URL for more info?", allow_never=True):
        return False

    def tool_output(self, *messages, **kw):
        pass

    tool_warning = tool_error = assistant_output = ai_output = print = tool_output

    def llm_started(self):
        pass

    def ring_bell(self):
        pass


class HookedCoder(EditBlockCoder):
    """Aider's SEARCH/REPLACE coder with hooks for streaming, edits, usage and send errors."""

    acp = None
    acp_turn = None

    def keyboard_interrupt(self):
        pass

    def get_all_relative_files(self):
        return list_session_files(self.root)

    def allowed_to_edit(self, path):
        if not inside_root(self.root, self.abs_root_path(path)):
            return None
        return super().allowed_to_edit(path)

    def send(self, messages, model=None, functions=None):
        turn = self.acp_turn
        if turn is not None:
            if turn.cancelled():
                raise KeyboardInterrupt()
            turn.last_error = None
        try:
            yield from super().send(clean(messages), model=model, functions=functions)
        except KeyboardInterrupt:
            raise
        except Exception as err:
            if turn is not None:
                turn.last_error = err
            raise

    def calculate_and_show_tokens_and_cost(self, messages, completion=None):
        before = self.message_tokens_sent
        super().calculate_and_show_tokens_and_cost(messages, completion)
        used = self.message_tokens_sent - before
        window = (getattr(self.main_model, "info", None) or {}).get("max_input_tokens") or 0
        turn = self.acp_turn
        if turn is not None and not turn.cancelled() and used > 0 and window > 0:
            send({"t": "usage", "turn": turn.n, "used": int(used), "size": int(window)})

    def show_send_output_stream(self, completion):
        """Aider's stream loop, yielding ("thought", text) and ("text", text) with SEARCH/REPLACE
        blocks cut out. partial_response_content still gets the raw text, because Aider parses edits from it."""
        inline = InlineThink({"think", self.main_model.reasoning_tag} - {None, ""})
        blocks = BlockFilter()
        received_content = False

        def typed(pairs):
            events = []
            for is_reasoning, seg in pairs:
                if is_reasoning:
                    events.append(("thought", seg))
                else:
                    events.extend(("text", s) for s in blocks.feed(seg))
            return events

        for chunk in completion:
            if len(chunk.choices) == 0:
                continue
            if getattr(chunk.choices[0], "finish_reason", None) == "length":
                raise base_coder.FinishReasonLength()
            delta = chunk.choices[0].delta
            try:
                for k, v in delta.function_call.items():
                    self.partial_response_function_call[k] = self.partial_response_function_call.get(k, "") + v \
                        if k in self.partial_response_function_call else v
                received_content = True
            except AttributeError:
                pass
            text, events = "", []
            reasoning_content = getattr(delta, "reasoning_content", None)
            if reasoning_content is None:
                reasoning_content = getattr(delta, "reasoning", None)
            if reasoning_content:
                if not self.got_reasoning_content:
                    text += f"<{REASONING_TAG}>\n\n"
                text += reasoning_content
                self.got_reasoning_content = True
                received_content = True
                events.append(("thought", reasoning_content))
            content = getattr(delta, "content", None)
            if content:
                if self.got_reasoning_content and not self.ended_reasoning_content:
                    text += f"\n\n</{self.reasoning_tag_name}>\n\n"
                    self.ended_reasoning_content = True
                text += content
                received_content = True
                events.extend(typed(inline.feed(content)))
            if received_content:
                self._stop_waiting_spinner()
            self.partial_response_content += text
            yield from events
        yield from typed(inline.flush())
        for s in blocks.finish():
            yield ("text", s)

    def apply_edits(self, edits, dry_run=False):
        turn = self.acp_turn
        if turn is not None and turn.cancelled():
            return None
        edits = clean(edits)
        if dry_run or not edits or turn is None:
            return super().apply_edits(edits, dry_run=dry_run)
        rows = []
        for path, _original, _updated in edits:
            full = self.abs_root_path(path)
            existed = os.path.isfile(full)
            tid = "edit-" + uuid.uuid4().hex[:12]
            send({"t": "tool_start", "turn": turn.n, "id": tid, "title": f"Edit {path}", "kind": "edit",
                  "path": full})
            rows.append((tid, full, existed, _read_file(full) if existed else ""))
        try:
            return super().apply_edits(edits, dry_run=dry_run)
        finally:
            for tid, full, existed, before in rows:
                exists_now = os.path.isfile(full)
                after = _read_file(full) if exists_now else ""
                if exists_now != existed or after != before:
                    send({"t": "tool_end", "turn": turn.n, "id": tid, "status": "completed",
                          "diff": {"path": full, "old": before if existed else None, "new": after}})
                else:
                    send({"t": "tool_end", "turn": turn.n, "id": tid, "status": "failed",
                          "text": "No change: the SEARCH block did not match."})


class Agent:
    def __init__(self, cwd):
        self.cwd = cwd
        self.models = {}
        for name in ("AIDER_MODEL", "AIDER_MODEL_2"):
            full = (os.environ.get(name) or "").strip()
            if full:
                bare = full.split("/", 1)[-1]
                self.models[full if bare in self.models and self.models[bare] != full else bare] = full
        if not self.models:
            self.models[DEFAULT_MODEL.split("/", 1)[-1]] = DEFAULT_MODEL
        self.model_value = next(iter(self.models))
        self.effort = "medium"
        self.turns = []
        self.mu = threading.Lock()
        self.io = DriverIO(self)
        self.coder = self.new_coder(self.build_model())

    def new_coder(self, main_model, history=None):
        coder = HookedCoder(main_model=main_model, io=self.io, use_git=False, fnames=[], stream=True,
                            auto_lint=False, auto_test=False, suggest_shell_commands=True, map_tokens=0,
                            detect_urls=False)
        coder.root, coder.acp = self.cwd, self
        if history is not None:
            coder.done_messages = list(history)
        return coder

    def build_model(self):
        m = models.Model(self.models[self.model_value])
        m.set_reasoning_effort(self.effort)
        return m

    def capabilities(self):
        return {"t": "capabilities", "streaming": True, "permissions": True, "diffs": True, "cancel": True,
                "usage": True, "thoughts": True,
                "options": [{"id": "model", "name": "Model", "category": "model", "current": self.model_value,
                             "values": [{"value": k, "name": v} for k, v in self.models.items()]},
                            {"id": "effort", "name": "Reasoning effort", "category": "thought_level",
                             "current": self.effort, "values": EFFORTS}]}

    def set_option(self, key, value):
        if key == "model" and value in self.models:
            self.model_value = value
        elif key == "effort" and value in EFFORTS:
            self.effort = value
        else:
            return
        self.coder.main_model = self.build_model()

    def prompt(self, n, text):
        coder = self.coder
        if coder.acp_turn is not None and not coder.acp_turn.finished.is_set():
            # A cancelled turn's worker still holds this coder: continue on a fresh one with the history.
            coder = self.coder = self.new_coder(coder.main_model, history=coder.done_messages)
        turn = Turn(n, coder)
        coder.acp_turn = turn
        with self.mu:
            self.turns.append(turn)
        threading.Thread(target=self.run, args=(turn, clean(text)), daemon=True).start()

    def cancel(self, n):
        for turn in self.turns:
            if turn.n == n:
                turn.cancel()

    def answer(self, aid, allow):
        for turn in self.turns:
            box = turn.asks.get(aid)
            if box:
                box["allow"] = allow
                box["ev"].set()

    def ask(self, question, subject, turn):
        """Block the turn's worker until the client answers. A cancel ends the wait with a denial."""
        if turn is None or turn.cancelled():
            return False
        shell = question.lower().startswith("run shell")
        aid = "ask-" + uuid.uuid4().hex[:12]
        box = turn.asks[aid] = {"ev": threading.Event(), "allow": False}
        if turn.cancelled():
            turn.asks.pop(aid, None)
            return False
        send({"t": "ask", "turn": turn.n, "ask": aid, "title": question if not subject else f"{question}\n{subject}",
              "kind": "execute" if shell else "edit"})
        box["ev"].wait()
        turn.asks.pop(aid, None)
        allowed = box["allow"] and not turn.cancelled()
        if shell:
            turn.shell_allowed = allowed
        return allowed

    def run(self, turn, text):
        _tls.turn = turn
        try:
            stop = self.run_turn(turn, text)
            send({"t": "done", "turn": turn.n, "stop": stop})
        except Exception as err:
            send({"t": "error", "turn": turn.n, "message": str(err)})
        finally:
            turn.finished.set()
            # A cancelled turn leaves an abandoned HTTP stream in a reference cycle. If the automatic
            # collector finalized it inside a later request, it could wait on the connection pool lock
            # that the same thread already holds, and hang. So collect here, on the turn's own thread.
            gc.collect()
            with self.mu:
                self.turns = [t for t in self.turns if not t.finished.is_set()]

    def run_turn(self, turn, text):
        coder = turn.coder
        coder.init_before_message()
        message, first = text, True
        while message:
            coder.reflected_message = None
            if first:
                first = False
                note = coder.check_for_file_mentions(message)   # each file the prompt names asks first
                if turn.cancelled():
                    return "cancelled"
                if note:
                    message += "\n\n" + note
            if self.drain(turn, coder.send_message(message)):
                return "cancelled"
            if turn.last_error is not None:
                detail = str(turn.last_error)
                key = os.environ.get("OPENAI_API_KEY") or ""
                if key:
                    detail = detail.replace(key, "***")
                raise RuntimeError(f"model request failed: {type(turn.last_error).__name__}: {detail[:500]}")
            if turn.cancelled():
                return "cancelled"
            if not coder.reflected_message or coder.num_reflections >= coder.max_reflections:
                break
            coder.num_reflections += 1
            message = coder.reflected_message
        return "cancelled" if turn.cancelled() else "end_turn"

    def drain(self, turn, gen):
        """Stream the generator's pieces. Returns True if the turn was cancelled."""
        while True:
            if turn.cancelled():
                try:
                    gen.throw(KeyboardInterrupt())   # Aider's own interrupt path records the partial reply
                except (StopIteration, KeyboardInterrupt):
                    pass
                return True
            try:
                kind, text = next(gen)
            except StopIteration:
                return turn.cancelled()
            if text:
                send({"t": kind, "turn": turn.n, "text": text})

    def shutdown(self):
        for turn in list(self.turns):
            turn.cancel(wait=True)   # stops every command this driver started


def main():
    gc.disable()   # see Agent.run: a cancelled model stream must not be finalized inside a later request
    agent = None
    why = "end of stdin"
    for raw in sys.stdin.buffer:
        try:
            msg = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        t = msg.get("t")
        if t == "start":
            agent = Agent(msg.get("cwd") or os.getcwd())
            send(agent.capabilities())
        elif t == "stop":
            why = "stop message"
            break
        elif agent is not None:
            if t == "prompt":
                agent.prompt(msg["turn"], msg.get("text", ""))
            elif t == "answer":
                agent.answer(msg.get("ask"), bool(msg.get("allow")))
            elif t == "cancel":
                agent.cancel(msg.get("turn"))
            elif t == "set_option":
                agent.set_option(msg.get("id"), msg.get("value"))
    sys.stderr.write(f"driver: main loop ended: {why}\n")
    sys.stderr.flush()
    if agent is not None:
        agent.shutdown()
    _OUT.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
