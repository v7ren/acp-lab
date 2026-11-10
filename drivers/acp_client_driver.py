#!/usr/bin/env python3
"""ACP client driver: puts a NATIVE ACP agent behind the shared core.

Usage (started by the core): acp_client_driver.py -- <native agent command and args...>
The driver is an ACP client of the native agent and a driver (DRIVER-PROTOCOL.md) of the core. It
translates the agent's session/update, session/request_permission and prompt result into driver
messages, so the core's guarantees (one answer per prompt, cancel, late answers dropped) apply to
agents that have their own ACP but get these wrong.

Handled here, because native agents differ:
- cancel: send session/cancel, give the agent 2 s to answer, then drop the turn. Some agents destroy
  the session on cancel (gptme does), so the next prompt opens a new native session and carries the
  earlier exchanges as text. A real resume would be better; this is the fallback.
- an agent that ends a turn as "cancelled" when nobody cancelled it (gptme does this for model and
  tool errors) is reported as an error, with the tail of its text.
Lab only. Standard library plus driver_kit.
"""
import json
import os
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core"))
import driver_kit  # noqa: E402
from driver_kit import send  # noqa: E402

INIT_SECONDS = 90
CANCEL_GRACE = 2.0
NATIVE = []
for i, a in enumerate(sys.argv):
    if a == "--":
        NATIVE = sys.argv[i + 1:]
        break
if NATIVE:
    import shutil
    NATIVE[0] = shutil.which(NATIVE[0]) or NATIVE[0]      # a bare name (kimi) is found on PATH, .cmd shims included


def clean(s):
    return s.encode("utf-8", "replace").decode("utf-8", "replace")


class ClientTurn(driver_kit.Turn):
    def __init__(self, n, agent):
        super().__init__(n)
        self.agent = agent
        self.wake = threading.Event()      # set by cancel so the worker stops waiting
        self.text = []                      # the agent's message text, for error reports and history
        self.started = set()                # tool call ids already announced

    def cancel(self, wait=False):
        super().cancel(wait)
        self.agent.native_cancel(self)
        self.wake.set()


class Agent:
    def __init__(self, cwd):
        if not NATIVE:
            raise SystemExit("acp_client_driver: no native agent command after --")
        self.cwd = cwd
        self.lock = threading.Lock()
        self.next_id = 0
        self.pending = {}                   # request id -> {"ev": Event, "msg": dict}
        self.sid = None
        self.turn = None                    # the turn whose updates are being forwarded
        self.history = []                   # (user text, agent text) pairs, for a replacement session
        self.replay = False                 # the native session was lost: carry history in the next prompt
        self.opts = []                      # options for the core: {id, name, category, current, values, via}
        self.chosen = {}                    # option id -> value the user picked (re-applied on a replacement session)
        env = dict(os.environ)
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        self.proc = subprocess.Popen(NATIVE, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None,
                                     env=env, cwd=cwd, creationflags=driver_kit.NO_WINDOW)
        threading.Thread(target=self.read_loop, daemon=True).start()
        r = self.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, INIT_SECONDS)
        self.init = r.get("result") or {}
        resume = driver_kit.START.get("resume")
        if resume:
            self.restore(resume)
        else:
            self.new_session()

    # --- JSON-RPC client ---
    def write(self, obj):
        data = (json.dumps(obj) + "\n").encode("utf-8")
        with self.lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def call(self, method, params, timeout=None):
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            box = self.pending[rid] = {"ev": threading.Event(), "msg": None}
        self.write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        if not box["ev"].wait(timeout):
            self.pending.pop(rid, None)
            raise RuntimeError(f"the native agent did not answer {method} in {timeout} s")
        return box["msg"]

    def read_loop(self):
        for raw in self.proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            method = msg.get("method")
            if method is None and "id" in msg:
                box = self.pending.pop(msg["id"], None)
                if box:
                    box["msg"] = msg
                    box["ev"].set()
            elif method == "session/update":
                params = msg.get("params") or {}
                if params.get("sessionId") not in (None, self.sid):
                    continue        # a session this driver has already replaced (late chunks after a cancel)
                self.on_update(params.get("update") or {})
            elif method == "session/request_permission":
                threading.Thread(target=self.on_permission, args=(msg,), daemon=True).start()
            elif "id" in msg:      # a request we do not serve (fs, terminal): refuse
                self.write({"jsonrpc": "2.0", "id": msg["id"],
                            "error": {"code": -32601, "message": "not supported by this client"}})
        # native agent gone: wake everything waiting
        for box in list(self.pending.values()):
            box["msg"] = {"error": {"message": f"the native agent exited (code {self.proc.poll()})"}}
            box["ev"].set()

    def new_session(self):
        r = self.call("session/new", {"cwd": self.cwd, "mcpServers": []}, INIT_SECONDS)
        if "error" in r:
            raise RuntimeError("session/new failed: " + json.dumps(r["error"])[:300])
        res = r.get("result") or {}
        self.sid = res.get("sessionId")
        self.read_options(res)
        for oid, val in list(self.chosen.items()):      # a replacement session starts with defaults
            self.apply_option(oid, val)

    def restore(self, sid):
        """Continue the native agent's own session (session/load, or session/resume). Raise when it cannot."""
        caps = (self.init.get("agentCapabilities") or {})
        method = "session/load" if caps.get("loadSession") else "session/resume"
        params = {"sessionId": sid, "cwd": self.cwd, "mcpServers": []}
        self.sid = sid
        self.restoring = True
        r = self.call(method, params, INIT_SECONDS)
        self.restoring = False
        if "error" in r:
            raise RuntimeError("could not restore the session: " + json.dumps(r["error"])[:300])
        self.read_options(r.get("result") or {})
        self.restored = True

    def read_options(self, res):
        """Map the native session/new reply (configOptions, models, modes) to core options."""
        opts = []
        for o in res.get("configOptions") or []:
            if not isinstance(o, dict) or not o.get("id"):
                continue
            vals = []
            for v in o.get("options") or []:
                if isinstance(v, dict) and "options" in v:          # grouped
                    vals += [{"value": x.get("value"), "name": x.get("name")} for x in v["options"] if isinstance(x, dict)]
                elif isinstance(v, dict):
                    vals.append({"value": v.get("value"), "name": v.get("name")})
            if vals:
                opts.append({"id": o["id"], "name": o.get("name") or o["id"], "category": o.get("category"),
                             "current": self.chosen.get(o["id"], o.get("currentValue")), "values": vals, "via": "config"})
        have = {o["id"] for o in opts}
        m = res.get("models") or {}
        if m.get("availableModels") and "model" not in have:
            opts.append({"id": "model", "name": "Model", "category": "model",
                         "current": self.chosen.get("model", m.get("currentModelId")),
                         "values": [{"value": x.get("modelId"), "name": x.get("name") or x.get("modelId")}
                                    for x in m["availableModels"] if isinstance(x, dict)], "via": "model"})
        md = res.get("modes") or {}
        if md.get("availableModes") and "mode" not in have:
            opts.append({"id": "mode", "name": "Mode", "category": "mode",
                         "current": self.chosen.get("mode", md.get("currentModeId")),
                         "values": [{"value": x.get("id"), "name": x.get("name") or x.get("id")}
                                    for x in md["availableModes"] if isinstance(x, dict)], "via": "mode"})
        self.opts = opts

    def set_current(self, oid, value):
        for o in self.opts:
            if o["id"] == oid:
                o["current"] = value

    def apply_option(self, oid, value):
        o = next((x for x in self.opts if x["id"] == oid), None)
        if o is None or not self.sid:
            return
        if o["via"] == "model":
            r = self.call("session/set_model", {"sessionId": self.sid, "modelId": value}, 30)
        elif o["via"] == "mode":
            r = self.call("session/set_mode", {"sessionId": self.sid, "modeId": value}, 30)
        else:
            r = self.call("session/set_config_option", {"sessionId": self.sid, "configId": oid, "value": value}, 30)
        if "error" not in r:
            o["current"] = value
        else:
            sys.stderr.write(f"set {oid}={value} failed: {json.dumps(r['error'])[:200]}\n")

    # --- core side ---
    def capabilities(self):
        return {"t": "capabilities", "session_id": self.sid, "streaming": True, "permissions": True, "diffs": False, "cancel": True,
                "usage": True, "thoughts": True,
                "options": [{k: v for k, v in o.items() if k != "via"} for o in self.opts]}

    def set_option(self, key, value):
        self.chosen[key] = value
        try:
            self.apply_option(key, value)
        except Exception as err:      # noqa: BLE001
            sys.stderr.write(f"set_option {key}: {err}\n")

    def prompt(self, n, text):
        turn = ClientTurn(n, self)
        threading.Thread(target=self.run, args=(turn, clean(text)), daemon=True).start()

    def native_cancel(self, turn):
        if self.turn is turn and self.sid:
            self.write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.sid}})

    def run(self, turn, text):
        try:
            stop = self.run_turn(turn, text)
            send({"t": "done", "turn": turn.n, "stop": stop})
        except Exception as err:
            if turn.cancelled():
                send({"t": "done", "turn": turn.n, "stop": "cancelled"})
            else:
                send({"t": "error", "turn": turn.n, "message": str(err)[:600]})
        finally:
            turn.finished.set()
            if self.turn is turn:
                self.turn = None

    def run_turn(self, turn, text):
        if self.replay or not self.sid:
            self.new_session()
            carried = ""
            if self.history:
                carried = "Earlier in this conversation:\n" + "\n".join(
                    f"User: {u}\nAssistant: {a}" for u, a in self.history[-10:]) + "\n\nNow:\n"
            text_to_send = carried + text
            self.replay = False
        else:
            text_to_send = text
        self.turn = turn
        box = {"ev": threading.Event(), "msg": None}
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            self.pending[rid] = box
        self.write({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                    "params": {"sessionId": self.sid, "prompt": [{"type": "text", "text": text_to_send}]}})
        while not box["ev"].is_set():
            if turn.wake.wait(0.05):
                break
        if turn.cancelled():
            box["ev"].wait(CANCEL_GRACE)         # let the agent confirm; do not wait longer
            self.pending.pop(rid, None)
            self.replay = True                   # the agent may have dropped the session
            self.history.append((text, "".join(turn.text)))
            return "cancelled"
        msg = box["msg"] or {}
        answer = "".join(turn.text)
        if "error" in msg:
            err = msg["error"]
            detail = (err.get("data") or {}).get("details") if isinstance(err.get("data"), dict) else None
            raise RuntimeError(f"{err.get('message', 'error')}: {detail or ''}".strip(": "))
        stop = (msg.get("result") or {}).get("stopReason", "end_turn")
        if stop == "cancelled":
            self.replay = True                   # nobody cancelled this turn: the agent failed it
            tail = answer.strip()[-300:] or "no text"
            raise RuntimeError(f"the agent ended the turn as cancelled without being cancelled: {tail}")
        if stop not in ("end_turn", "max_tokens", "max_turn_requests", "refusal"):
            raise RuntimeError(f"unexpected stopReason {stop!r}")
        self.history.append((text, answer))
        return "end_turn"

    # --- native agent -> core ---
    def on_update(self, u):
        kind = u.get("sessionUpdate")
        # session-level updates are forwarded even between turns
        if kind == "available_commands_update":
            send({"t": "commands", "commands": [
                {"name": c.get("name"), "description": c.get("description"),
                 "hint": (c.get("input") or {}).get("hint") if isinstance(c.get("input"), dict) else None}
                for c in u.get("availableCommands") or [] if isinstance(c, dict)]})
            return
        if kind == "plan":
            send({"t": "plan", "entries": u.get("entries") or []})
            return
        if kind == "current_mode_update":
            self.set_current("mode", u.get("currentModeId"))
            send({"t": "mode", "id": u.get("currentModeId")})
            return
        if kind == "session_info_update":
            if u.get("title"):
                send({"t": "title", "title": u.get("title")})
            return
        if kind == "config_option_update":
            for o in u.get("configOptions") or []:
                if isinstance(o, dict) and o.get("id") and "currentValue" in o:
                    self.set_current(o["id"], o["currentValue"])
                    send({"t": "config", "id": o["id"], "value": o["currentValue"]})
            return
        turn = self.turn
        if turn is None or turn.cancelled():
            return
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            c = u.get("content") or {}
            t = c.get("text") if isinstance(c, dict) else None
            if t:
                if kind == "agent_message_chunk":
                    turn.text.append(t)
                send({"t": "text" if kind == "agent_message_chunk" else "thought", "turn": turn.n, "text": t})
        elif kind == "tool_call":
            tid = u.get("toolCallId")
            if tid and tid not in turn.started:
                turn.started.add(tid)
                locs = u.get("locations") or []
                msg = {"t": "tool_start", "turn": turn.n, "id": tid, "title": u.get("title") or "tool",
                       "kind": u.get("kind") or "other"}
                if locs and isinstance(locs[0], dict) and locs[0].get("path"):
                    msg["path"] = locs[0]["path"]
                if u.get("rawInput") is not None:
                    msg["input"] = u.get("rawInput")
                send(msg)
            if u.get("status") in ("completed", "failed"):
                self.tool_end(turn, u)
        elif kind == "tool_call_update":
            tid = u.get("toolCallId")
            if tid and tid not in turn.started:
                turn.started.add(tid)
                send({"t": "tool_start", "turn": turn.n, "id": tid, "title": u.get("title") or "tool",
                      "kind": u.get("kind") or "other"})
            if u.get("status") in ("completed", "failed"):
                self.tool_end(turn, u)
        elif kind == "usage_update":
            if isinstance(u.get("used"), int) and isinstance(u.get("size"), int):
                send({"t": "usage", "turn": turn.n, "used": u["used"], "size": u["size"]})

    def tool_end(self, turn, u):
        msg = {"t": "tool_end", "turn": turn.n, "id": u.get("toolCallId"), "status": u.get("status")}
        text = []
        for c in u.get("content") or []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "diff" and c.get("path"):
                msg["diff"] = {"path": c["path"], "old": c.get("oldText"), "new": c.get("newText", "")}
            elif c.get("type") == "content" and isinstance(c.get("content"), dict) and c["content"].get("text"):
                text.append(c["content"]["text"])
        if not text and u.get("rawOutput") is not None:
            ro = u["rawOutput"]
            text.append(ro if isinstance(ro, str) else json.dumps(ro)[:4000])
        if text:
            msg["text"] = "".join(text)[:20000]
        send(msg)

    def on_permission(self, req):
        params = req.get("params") or {}
        turn = self.turn
        opts = [o for o in (params.get("options") or []) if isinstance(o, dict)]
        tc = params.get("toolCall") or {}
        if turn is None or turn.cancelled():
            self.write({"jsonrpc": "2.0", "id": req["id"], "result": {"outcome": {"outcome": "cancelled"}}})
            return
        allowed = turn.ask(tc.get("title") or "Permission needed", tc.get("kind") or "other")
        want = "allow" if allowed else "reject"
        pick = next((o for o in opts if str(o.get("kind", "")).startswith(want)), None)
        if pick is None:
            outcome = {"outcome": "cancelled"}
        else:
            outcome = {"outcome": "selected", "optionId": pick.get("optionId")}
        self.write({"jsonrpc": "2.0", "id": req["id"], "result": {"outcome": outcome}})


if __name__ == "__main__":
    driver_kit.serve(Agent)
