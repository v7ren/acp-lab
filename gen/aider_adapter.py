#!/usr/bin/env python3
"""ACP (Agent Client Protocol) stdio adapter for Aider.

One long-lived process. Speaks JSON-RPC 2.0 on stdin/stdout, one object per line, and runs
Aider in-process (Coder.send_message), not as the aider CLI. Anything Aider prints goes to stderr.
Stdlib plus Aider only.

Run with: aider-env\\venv\\Scripts\\python.exe gen\\aider_adapter.py
Environment: AIDER_MODEL (e.g. openai/gpt-4o), optional AIDER_MODEL_2 (second choice),
OPENAI_API_BASE / OPENAI_API_KEY as litellm reads them.
"""
import json
import os
import sys
import threading
import traceback
import uuid

# The protocol owns the real stdout. Aider and litellm print to sys.stdout, so route them to stderr.
_OUT = sys.stdout.buffer
sys.stdout = sys.stderr

from aider import models  # noqa: E402
from aider.coders.editblock_coder import EditBlockCoder  # noqa: E402
from aider.io import InputOutput  # noqa: E402

PROTOCOL_VERSION = 1
EFFORTS = ["low", "medium", "high"]
DEFAULT_EFFORT = "medium"
DEFAULT_MODEL = "openai/gpt-4o-mini"
NO_REPLY = object()

_out_lock = threading.Lock()


def send(obj):
    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    with _out_lock:
        _OUT.write(data)
        _OUT.flush()


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _read_file(path):
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as f:
            return f.read()
    except OSError:
        return ""


def _model_choices():
    """Map each config value (bare model id) to the full Aider model name."""
    choices = {}
    for name in ("AIDER_MODEL", "AIDER_MODEL_2"):
        full = (os.environ.get(name) or "").strip()
        if not full:
            continue
        bare = full.split("/", 1)[-1]
        if bare in choices and choices[bare] != full:
            bare = full
        choices[bare] = full
    if not choices:
        choices[DEFAULT_MODEL.split("/", 1)[-1]] = DEFAULT_MODEL
    return choices


class AcpIO(InputOutput):
    """Aider's InputOutput with no console output. Permission asks go to the ACP client."""

    def __init__(self, session):
        super().__init__(pretty=False, fancy_input=False, yes=False)
        self.session = session

    def confirm_ask(self, question, default="y", subject=None, explicit_yes_required=False,
                    group=None, allow_never=False):
        return self.session.ask_permission(question, subject)

    def offer_url(self, url, prompt="Open URL for more info?", allow_never=True):
        return False  # never open a browser

    def tool_output(self, *messages, log_only=False, bold=False):
        pass

    def tool_warning(self, message="", strip=True):
        pass

    def tool_error(self, message="", strip=True):
        pass

    def assistant_output(self, message, pretty=None):
        pass

    def ai_output(self, content):
        pass

    def llm_started(self):
        pass

    def ring_bell(self):
        pass

    def print(self, message=""):
        pass


class AcpCoder(EditBlockCoder):
    """Aider's SEARCH/REPLACE coder, with ACP hooks for streaming edits and send errors."""

    acp = None  # set to the Session after construction

    def keyboard_interrupt(self):
        pass  # never exit the adapter; cancel is handled by the ACP session

    def check_for_file_mentions(self, content):
        # Aider would stop the reply to ask "Add file to the chat?" before applying its edits.
        # ACP asks per file at edit time instead (allowed_to_edit), so reply mentions are ignored.
        return None

    def send(self, messages, model=None, functions=None):
        self.acp.last_send_error = None
        try:
            yield from super().send(messages, model=model, functions=functions)
        except KeyboardInterrupt:
            raise
        except Exception as err:
            self.acp.last_send_error = err
            raise

    def apply_edits(self, edits, dry_run=False):
        if dry_run or not edits or self.acp is None:
            return super().apply_edits(edits, dry_run=dry_run)
        rows = []
        for path, _original, _updated in edits:
            full = self.abs_root_path(path)
            existed = os.path.isfile(full)
            before = _read_file(full) if existed else ""
            tid = "edit-" + uuid.uuid4().hex[:12]
            self.acp.emit({"sessionUpdate": "tool_call", "toolCallId": tid, "title": f"Edit {path}",
                           "kind": "edit", "status": "pending", "locations": [{"path": full}]})
            rows.append((tid, full, existed, before))
        for tid, full, _e, _b in rows:
            self.acp.emit({"sessionUpdate": "tool_call_update", "toolCallId": tid,
                           "status": "in_progress", "locations": [{"path": full}]})
        try:
            return super().apply_edits(edits, dry_run=dry_run)
        finally:
            for tid, full, existed, before in rows:
                after_exists = os.path.isfile(full)
                after = _read_file(full) if after_exists else ""
                if after_exists != existed or after != before:
                    self.acp.emit({"sessionUpdate": "tool_call_update", "toolCallId": tid,
                                   "status": "completed", "locations": [{"path": full}],
                                   "content": [{"type": "diff", "path": full,
                                                "oldText": before if existed else None,
                                                "newText": after}]})
                else:
                    self.acp.emit({"sessionUpdate": "tool_call_update", "toolCallId": tid,
                                   "status": "failed", "locations": [{"path": full}],
                                   "content": [{"type": "content", "content": {"type": "text",
                                                "text": "No change: the SEARCH block did not match."}}]})


class Session:
    def __init__(self, server, sid, cwd):
        self.server = server
        self.sid = sid
        self.cwd = cwd
        self.busy = False
        self.cancel = threading.Event()
        self.last_send_error = None
        self.models = _model_choices()
        self.model_value = next(iter(self.models))
        self.effort = DEFAULT_EFFORT
        self.io = AcpIO(self)
        self.coder = AcpCoder(main_model=self.build_model(), io=self.io, use_git=False,
                              fnames=[], stream=True, auto_lint=False, auto_test=False,
                              suggest_shell_commands=True, map_tokens=0, detect_urls=False)
        self.coder.root = cwd
        self.coder.acp = self

    def build_model(self):
        m = models.Model(self.models[self.model_value])
        m.set_reasoning_effort(self.effort)
        return m

    def apply_model(self):
        self.coder.main_model = self.build_model()

    def config_options(self):
        return [
            {"id": "model", "name": "Model", "category": "model", "type": "select",
             "currentValue": self.model_value,
             "options": [{"value": k, "name": v} for k, v in self.models.items()]},
            {"id": "effort", "name": "Reasoning effort", "category": "thought_level", "type": "select",
             "currentValue": self.effort,
             "options": [{"value": e, "name": e} for e in EFFORTS]},
        ]

    def emit(self, update):
        send({"jsonrpc": "2.0", "method": "session/update",
              "params": {"sessionId": self.sid, "update": update}})

    def emit_text(self, text):
        self.emit({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})

    def ask_permission(self, question, subject):
        """Block the turn thread until the client answers. Deny when cancelled."""
        if self.cancel.is_set():
            return False
        shell = "shell" in question.lower()
        title = question if not subject else f"{question}\n{subject}"
        tid = "perm-" + uuid.uuid4().hex[:12]
        ev, box = self.server.request("session/request_permission", {
            "sessionId": self.sid,
            "toolCall": {"toolCallId": tid, "title": title, "kind": "execute" if shell else "edit",
                         "status": "pending"},
            "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "reject", "name": "Deny", "kind": "reject_once"}]})
        try:
            while not ev.wait(0.1):
                if self.cancel.is_set():
                    return False
        finally:
            self.server.forget(box)
        if "error" in box.get("msg", {}):
            return False
        outcome = (box.get("msg", {}).get("result") or {}).get("outcome") or {}
        return outcome.get("outcome") == "selected" and outcome.get("optionId") == "allow"


class Server:
    def __init__(self):
        self.sessions = {}
        self.lock = threading.Lock()
        self.pending = {}
        self.next_req = 0

    # --- agent -> client requests ---
    def request(self, method, params):
        with self.lock:
            self.next_req += 1
            rid = f"agent-{self.next_req}"
            ev = threading.Event()
            box = {"id": rid}
            self.pending[rid] = (ev, box)
        send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return ev, box

    def forget(self, box):
        with self.lock:
            self.pending.pop(box.get("id"), None)

    def on_response(self, msg):
        with self.lock:
            entry = self.pending.pop(msg.get("id"), None)
        if entry:
            ev, box = entry
            box["msg"] = msg
            ev.set()

    # --- client -> agent ---
    def reply(self, rid, result=None, error=None):
        if rid is None:
            return
        if error is not None:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": error.code, "message": error.message}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": result})

    def session_for(self, params):
        sess = self.sessions.get((params or {}).get("sessionId"))
        if sess is None:
            raise RpcError(-32602, "unknown sessionId")
        return sess

    def dispatch(self, method, params, rid):
        if method == "initialize":
            return {"protocolVersion": PROTOCOL_VERSION,
                    "agentCapabilities": {"loadSession": False,
                                          "promptCapabilities": {"image": False, "audio": False,
                                                                 "embeddedContext": False}},
                    "authMethods": [],
                    "agentInfo": {"name": "aider-acp", "title": "Aider", "version": "0.86.2"}}
        if method == "session/new":
            sid = uuid.uuid4().hex
            cwd = (params or {}).get("cwd") or os.getcwd()
            sess = Session(self, sid, cwd)
            self.sessions[sid] = sess
            return {"sessionId": sid, "configOptions": sess.config_options()}
        if method == "session/prompt":
            sess = self.session_for(params)
            if sess.busy:
                raise RpcError(-32000, "a turn is already running in this session")
            text = "\n".join(b.get("text", "") for b in (params.get("prompt") or [])
                             if isinstance(b, dict) and b.get("type") == "text")
            sess.busy = True
            sess.cancel.clear()
            threading.Thread(target=self.run_prompt, args=(sess, rid, text), daemon=True).start()
            return NO_REPLY
        if method == "session/cancel":
            sess = self.sessions.get((params or {}).get("sessionId"))
            if sess is not None:
                sess.cancel.set()
            return {}
        if method == "session/set_config_option":
            sess = self.session_for(params)
            if sess.busy:
                raise RpcError(-32000, "cannot change config while a turn is running")
            cfg, value = (params or {}).get("configId"), (params or {}).get("value")
            if cfg == "model":
                if value not in sess.models:
                    raise RpcError(-32602, f"unknown model {value!r}")
                sess.model_value = value
                sess.apply_model()
            elif cfg == "effort":
                if value not in EFFORTS:
                    raise RpcError(-32602, f"unknown effort {value!r}")
                sess.effort = value
                sess.apply_model()
            else:
                raise RpcError(-32602, f"unknown configId {cfg!r}")
            return {"configOptions": sess.config_options()}
        raise RpcError(-32601, f"method not found: {method}")

    def run_prompt(self, sess, rid, text):
        try:
            stop = self.run_turn(sess, text)
            sess.busy = False
            self.reply(rid, {"stopReason": stop})
        except RpcError as err:
            sess.busy = False
            self.reply(rid, error=err)
        except Exception as err:  # keep the adapter alive on bugs
            traceback.print_exc(file=sys.stderr)
            sess.busy = False
            self.reply(rid, error=RpcError(-32603, f"adapter error: {err}"))

    def run_turn(self, sess, text):
        coder = sess.coder
        coder.init_before_message()
        sess.last_send_error = None
        message = text
        while message:
            coder.reflected_message = None
            if self.drain(sess, coder.send_message(message)):
                return "cancelled"
            if sess.last_send_error is not None:
                err = sess.last_send_error
                key = os.environ.get("OPENAI_API_KEY") or ""
                detail = str(err)
                if key:
                    detail = detail.replace(key, "***")
                raise RpcError(-32000, f"model request failed: {type(err).__name__}: {detail[:500]}")
            if sess.cancel.is_set():
                return "cancelled"
            if not coder.reflected_message:
                break
            if coder.num_reflections >= coder.max_reflections:
                break
            coder.num_reflections += 1
            message = coder.reflected_message
        return "cancelled" if sess.cancel.is_set() else "end_turn"

    def drain(self, sess, gen):
        """Stream the generator's text as chunks. Returns True if the turn was cancelled."""
        while True:
            if sess.cancel.is_set():
                try:
                    gen.throw(KeyboardInterrupt())  # Aider's own interrupt path records the partial reply
                except (StopIteration, KeyboardInterrupt):
                    pass
                return True
            try:
                piece = next(gen)
            except StopIteration:
                return sess.cancel.is_set()
            if piece:
                sess.emit_text(piece)


def main():
    server = Server()
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if not isinstance(msg, dict):
            continue
        if "method" not in msg:
            if "id" in msg:
                server.on_response(msg)
            continue
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        try:
            result = server.dispatch(method, params, rid)
        except RpcError as err:
            server.reply(rid, error=err)
            continue
        except Exception as err:
            traceback.print_exc(file=sys.stderr)
            server.reply(rid, error=RpcError(-32603, f"adapter error: {err}"))
            continue
        if result is NO_REPLY or rid is None:
            continue
        server.reply(rid, result)


if __name__ == "__main__":
    main()
