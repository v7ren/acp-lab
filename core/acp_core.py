#!/usr/bin/env python3
"""ACP core: agent-independent. Speaks ACP (JSON-RPC 2.0, one object per line) to the client on
stdio and runs one driver child process per session. See DRIVER-PROTOCOL.md for the driver side.

Usage: acp_core.py [--name N] [--title T] -- <driver command and args...>
The core knows nothing about any agent. It owns: turns, one answer per prompt, dropping the
updates of cancelled turns, permission asks (a cancel ends a waiting ask at once and a late client
answer is discarded), the tool_call lifecycle, usage_update, config options, and stopping the
driver's process tree. Standard library only.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid

_OUT = sys.stdout.buffer
sys.stdout = sys.stderr          # stdout carries protocol lines only

PROTOCOL_VERSION = 1
MAX_LIVE_TURNS = 3               # turns (cancelled ones included) the driver has not finished yet
DRIVER_START_SECONDS = 180       # a driver may take a while to import its agent
DRIVER_STOP_SECONDS = 3
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_out_lock = threading.Lock()
NO_REPLY = object()


def clean(obj):
    """Copy of obj with lone surrogates replaced, so it can be written as UTF-8."""
    if isinstance(obj, str):
        return _LONE_SURROGATE.sub("�", obj)
    if isinstance(obj, dict):
        return {clean(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [clean(v) for v in obj]
    return obj


def send(obj):
    data = (json.dumps(clean(obj), ensure_ascii=False) + "\n").encode("utf-8", "replace")
    with _out_lock:
        _OUT.write(data)
        _OUT.flush()


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def kill_tree(proc):
    """Stop a child and everything it started, by PID. Never by image name."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=NO_WINDOW, timeout=15)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass


class Turn:
    def __init__(self, n, rid):
        self.n, self.rid = n, rid
        self.cancelled = False     # session/cancel arrived: updates are dropped from now on
        self.answered = False      # the prompt request has been replied to
        self.finished = False      # the driver sent done or error for it
        self.asks = {}             # ask id -> id of the request_permission sent to the client
        self.tools = {}            # tool id -> {"path": ..., "text": ...}


class Session:
    def __init__(self, server, sid, cwd, argv, resume=None):
        self.server, self.sid, self.cwd = server, sid, cwd
        self.lock = threading.RLock()      # one lock for updates and replies, so no update follows a reply
        self.turn = None                   # the prompt the client is waiting on
        self.turns = {}                    # turn number -> Turn, until the driver finishes it
        self.next_turn = 0
        self.caps = None
        self.ready = threading.Event()
        self.dead = None                   # reason, once the driver is gone
        self.wlock = threading.Lock()
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None,
                                     creationflags=NO_WINDOW, start_new_session=(sys.platform != "win32"))
        threading.Thread(target=self._read, daemon=True).start()
        self.to_driver({"t": "start", "cwd": cwd, "resume": resume})
        end = time.monotonic() + DRIVER_START_SECONDS
        while not self.ready.wait(0.2):
            if time.monotonic() > end:
                self.dead = "the driver did not declare its capabilities in time"
                break
        if self.caps is None:
            self.stop()
            raise RpcError(-32603, self.dead or "the driver did not declare its capabilities")
        self.options = {o["id"]: dict(o) for o in self.caps.get("options") or []}

    # --- driver pipe ---
    def to_driver(self, obj):
        data = (json.dumps(obj) + "\n").encode("ascii")
        with self.wlock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def _read(self):
        for raw in self.proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                sys.stderr.write("driver stdout, not JSON: %r\n" % raw[:200])
                continue
            if isinstance(msg, dict):
                try:
                    self.on_driver(msg)
                except Exception:
                    traceback.print_exc(file=sys.stderr)
        self.on_driver_exit()

    def on_driver_exit(self):
        with self.lock:
            if self.dead is None:
                try:
                    code = self.proc.wait(2)
                except subprocess.TimeoutExpired:
                    code = "still running"
                self.dead = f"the driver process exited (code {code})"
            self.ready.set()
            for turn in list(self.turns.values()):
                turn.finished = True
                if not turn.answered:
                    turn.answered = True
                    if self.turn is turn:
                        self.turn = None
                    self.server.reply(turn.rid, error=RpcError(-32603, self.dead))
            self.turns.clear()

    def stop(self):
        self.to_driver({"t": "stop"})
        end = time.monotonic() + DRIVER_STOP_SECONDS
        while self.proc.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        if self.proc.poll() is None:
            kill_tree(self.proc)

    # --- driver -> client ---
    def emit(self, turn, update):
        with self.lock:
            if turn.cancelled or turn.answered:
                return                      # stale: a cancelled turn adds nothing
            send({"jsonrpc": "2.0", "method": "session/update",
                  "params": {"sessionId": self.sid, "update": update}})

    def on_driver(self, msg):
        t = msg.get("t")
        if t == "capabilities":
            self.caps = msg
            self.ready.set()
            return
        if t in ("commands", "plan", "mode", "title", "config"):
            self.session_level(t, msg)
            return
        turn = self.turns.get(msg.get("turn"))
        if turn is None:
            return
        if t in ("done", "error"):
            self.finish(turn, msg)
        elif t == "text":
            self.emit(turn, {"sessionUpdate": "agent_message_chunk",
                             "content": {"type": "text", "text": str(msg.get("text", ""))}})
        elif t == "thought":
            self.emit(turn, {"sessionUpdate": "agent_thought_chunk",
                             "content": {"type": "text", "text": str(msg.get("text", ""))}})
        elif t == "usage":
            self.emit(turn, {"sessionUpdate": "usage_update", "used": int(msg.get("used", 0)),
                             "size": int(msg.get("size", 0))})
        elif t in ("tool_start", "tool_output", "tool_end"):
            self.tool_event(turn, t, msg)
        elif t == "ask":
            self.ask(turn, msg)

    def session_level(self, t, msg):
        """Updates the agent sends outside a turn (slash commands, plan, mode, title, option values)."""
        with self.lock:
            if t == "commands":
                cmds = []
                for c in msg.get("commands") or []:
                    if isinstance(c, dict) and c.get("name"):
                        item = {"name": str(c["name"]), "description": str(c.get("description") or "")}
                        if c.get("hint"):
                            item["input"] = {"hint": str(c["hint"])}
                        cmds.append(item)
                upd = {"sessionUpdate": "available_commands_update", "availableCommands": cmds}
            elif t == "plan":
                ents = [{"content": str(e.get("content", "")), "priority": e.get("priority") or "medium",
                         "status": e.get("status") or "pending"} for e in msg.get("entries") or [] if isinstance(e, dict)]
                upd = {"sessionUpdate": "plan", "entries": ents}
            elif t == "mode":
                upd = {"sessionUpdate": "current_mode_update", "currentModeId": str(msg.get("id"))}
                if "mode" in self.options:
                    self.options["mode"]["current"] = msg.get("id")
            elif t == "title":
                upd = {"sessionUpdate": "session_info_update", "title": str(msg.get("title") or "")}
            else:                                   # config: an option value changed on the agent's side
                if msg.get("id") in self.options:
                    self.options[msg["id"]]["current"] = msg.get("value")
                upd = {"sessionUpdate": "config_option_update", "configOptions": self.config_options()}
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": self.sid, "update": upd}})

    def finish(self, turn, msg):
        with self.lock:
            turn.finished = True
            self.turns.pop(turn.n, None)
            if turn.answered:
                return                      # cancel already answered this prompt
            turn.answered = True
            if self.turn is turn:
                self.turn = None
            if msg.get("t") == "error":
                self.server.reply(turn.rid, error=RpcError(-32000, str(msg.get("message") or "driver error")))
            else:
                self.server.reply(turn.rid, {"stopReason": msg.get("stop") or "end_turn"})

    def tool_event(self, turn, t, msg):
        tid = str(msg.get("id"))
        with self.lock:
            if turn.cancelled or turn.answered:
                return
            tool = turn.tools.setdefault(tid, {"path": None, "text": ""})
            if t == "tool_start":
                tool["path"] = msg.get("path")
                update = {"sessionUpdate": "tool_call", "toolCallId": tid, "title": msg.get("title") or tid,
                          "kind": msg.get("kind") or "other", "status": "in_progress"}
                if msg.get("input") is not None:
                    update["rawInput"] = msg["input"]
            else:
                update = {"sessionUpdate": "tool_call_update", "toolCallId": tid}
                if t == "tool_output":
                    tool["text"] += str(msg.get("text", ""))
                    update["status"] = "in_progress"
                else:
                    if msg.get("text") is not None:
                        tool["text"] = str(msg["text"])
                    update["status"] = "failed" if msg.get("status") == "failed" else "completed"
                    if msg.get("exit") is not None:
                        update["rawOutput"] = {"exitCode": msg["exit"]}
                diff = msg.get("diff") if t == "tool_end" else None
                if diff:
                    update["content"] = [{"type": "diff", "path": diff.get("path"),
                                          "oldText": diff.get("old"), "newText": diff.get("new")}]
                elif tool["text"]:
                    update["content"] = [{"type": "content", "content": {"type": "text", "text": tool["text"]}}]
            if tool["path"]:
                update["locations"] = [{"path": tool["path"]}]
            self.emit(turn, update)

    def ask(self, turn, msg):
        aid = str(msg.get("ask"))
        with self.lock:
            if turn.cancelled or turn.answered:
                return                      # the driver was told to cancel; nothing is asked
            rid = self.server.request("session/request_permission", {
                "sessionId": self.sid,
                "toolCall": {"toolCallId": "perm-" + aid, "title": str(msg.get("title") or "Permission needed"),
                             "kind": msg.get("kind") or "other", "status": "pending"},
                "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                            {"optionId": "reject", "name": "Deny", "kind": "reject_once"}]},
                lambda reply: self.on_permission(turn, aid, reply))
            turn.asks[aid] = rid

    def on_permission(self, turn, aid, reply):
        with self.lock:
            if turn.asks.pop(aid, None) is None or turn.cancelled:
                return                      # late answer to a cancelled turn: discarded, not forwarded
            outcome = (reply.get("result") or {}).get("outcome") or {}
            allow = ("error" not in reply and outcome.get("outcome") == "selected"
                     and outcome.get("optionId") == "allow")
        self.to_driver({"t": "answer", "ask": aid, "allow": allow})

    # --- client -> driver ---
    def prompt(self, rid, text):
        with self.lock:
            if self.dead:
                raise RpcError(-32603, self.dead)
            if self.turn is not None:
                raise RpcError(-32000, "a turn is already running in this session")
            if len(self.turns) >= MAX_LIVE_TURNS:
                raise RpcError(-32000, "earlier cancelled turns are still stopping; retry in a few seconds")
            self.next_turn += 1
            turn = Turn(self.next_turn, rid)
            self.turns[turn.n] = turn
            self.turn = turn
        self.to_driver({"t": "prompt", "turn": turn.n, "text": text})

    def cancel(self):
        with self.lock:
            turn = self.turn
            if turn is None:
                return
            self.turn = None
            turn.cancelled = turn.answered = True
            for rid in turn.asks.values():
                self.server.forget(rid)     # a late answer from the client is dropped on arrival
            turn.asks.clear()
            self.to_driver({"t": "cancel", "turn": turn.n})
            self.server.reply(turn.rid, {"stopReason": "cancelled"})

    def config_options(self):
        out = []
        for o in self.options.values():
            vals = [v if isinstance(v, dict) else {"value": v, "name": v} for v in o.get("values") or []]
            out.append({"id": o["id"], "name": o.get("name") or o["id"], "category": o.get("category"),
                        "type": "select", "currentValue": o.get("current"),
                        "options": [{"value": v["value"], "name": v.get("name") or v["value"]} for v in vals]})
        return out

    def set_option(self, cfg, value):
        with self.lock:
            if self.turn is not None:
                raise RpcError(-32000, "cannot change config while a turn is running")
            opt = self.options.get(cfg)
            if opt is None:
                raise RpcError(-32602, f"unknown configId {cfg!r}")
            values = [v["value"] if isinstance(v, dict) else v for v in opt.get("values") or []]
            if value not in values:
                raise RpcError(-32602, f"unknown {cfg} {value!r}")
            opt["current"] = value
            self.to_driver({"t": "set_option", "id": cfg, "value": value})


class Server:
    def __init__(self, argv, name, title, init_info=None):
        self.argv, self.name, self.title = argv, name, title
        self.init_info = init_info or {}
        self.sessions = {}
        self.lock = threading.Lock()
        self.pending = {}          # request id -> callback(reply)
        self.next_req = 0

    def request(self, method, params, callback):
        with self.lock:
            self.next_req += 1
            rid = f"agent-{self.next_req}"
            self.pending[rid] = callback
        send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return rid

    def forget(self, rid):
        with self.lock:
            self.pending.pop(rid, None)

    def on_response(self, msg):
        with self.lock:
            callback = self.pending.pop(msg.get("id"), None)
        if callback:
            callback(msg)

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
            info = self.init_info or {}
            ai = info.get("agentInfo") or {}
            return {"protocolVersion": PROTOCOL_VERSION,
                    "agentCapabilities": {"loadSession": bool((info.get("agentCapabilities") or {}).get("loadSession")),
                                          "sessionCapabilities": ({"resume": {}, "close": {}} if (info.get("agentCapabilities") or {}).get("loadSession") else {"close": {}}),
                                          "promptCapabilities": {"image": False, "audio": False,
                                                                 "embeddedContext": False}},
                    "authMethods": info.get("authMethods") or [],
                    "agentInfo": {"name": ai.get("name") or self.name, "title": ai.get("title") or ai.get("name") or self.title,
                                  "version": str(ai.get("version") or "0")}}
        if method in ("session/load", "session/resume"):
            want = params.get("sessionId")
            if not want or want in self.sessions:
                raise RpcError(-32602, "unknown session")
            try:
                sess = Session(self, want, params.get("cwd") or os.getcwd(), self.argv, resume=want)
            except RpcError:
                raise RpcError(-32602, "unknown session: the agent could not restore it")
            if sess.caps.get("session_id") != want:
                sess.stop()
                raise RpcError(-32602, "unknown session")
            self.sessions[want] = sess
            return {"configOptions": sess.config_options()}
        if method == "session/close":
            sess = self.sessions.pop(params.get("sessionId"), None)
            if sess is not None:
                sess.stop()
            return {}
        if method == "session/new":
            sid = uuid.uuid4().hex
            sess = Session(self, sid, params.get("cwd") or os.getcwd(), self.argv)
            sid = str(sess.caps.get("session_id") or sid)     # a native agent's own id lets the session be restored later
            sess.sid = sid
            self.sessions[sid] = sess
            return {"sessionId": sid, "configOptions": sess.config_options(),
                    "_meta": {"driver": {k: v for k, v in sess.caps.items() if k not in ("t", "options")}}}
        if method == "session/prompt":
            sess = self.session_for(params)
            text = "\n".join(b.get("text", "") for b in (params.get("prompt") or [])
                             if isinstance(b, dict) and b.get("type") == "text")
            sess.prompt(rid, text)
            return NO_REPLY
        if method == "session/cancel":
            sess = self.sessions.get(params.get("sessionId"))
            if sess is not None:
                sess.cancel()
            return {}
        if method == "session/set_config_option":
            sess = self.session_for(params)
            sess.set_option(params.get("configId"), params.get("value"))
            return {"configOptions": sess.config_options()}
        raise RpcError(-32601, f"method not found: {method}")

    def shutdown(self):
        stoppers = [threading.Thread(target=s.stop) for s in self.sessions.values()]
        for th in stoppers:
            th.start()
        for th in stoppers:
            th.join()


def serve(argv, name="acp-agent", title="Agent", init_info=None):
    server = Server(argv, name, title, init_info)
    try:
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
                server.reply(rid, error=RpcError(-32603, f"core error: {err}"))
                continue
            if result is not NO_REPLY and rid is not None:
                server.reply(rid, result)
    finally:
        server.shutdown()


def main(args=None):
    args = list(sys.argv[1:] if args is None else args)
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="acp-agent")
    ap.add_argument("--title", default="Agent")
    ap.add_argument("driver", nargs=argparse.REMAINDER)
    ns = ap.parse_args(args)
    argv = ns.driver[1:] if ns.driver[:1] == ["--"] else ns.driver
    if not argv:
        sys.exit("usage: acp_core.py [--name N] [--title T] -- <driver command...>")
    serve(argv, ns.name, ns.title)


if __name__ == "__main__":
    main()
