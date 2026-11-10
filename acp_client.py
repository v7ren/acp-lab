"""acp_client.py: a small, complete ACP client used by the chat window (acp_studio.py). Lab only.

    c = AcpClient(argv, cwd, on_event)      # on_event(kind, data) is called from reader threads
    c.start()  ->  initialize + session/new; returns the state dict
    c.prompt(blocks) / c.cancel() / c.set_config(id, value) / c.answer(request_id, option_id)
    c.close()

Events: ("update", update_dict) every session/update; ("permission", {id, title, kind, options});
("turn_end", {stop, error}); ("agent_exit", {code}); ("stderr", line).
"""
import json
import os
import subprocess
import sys
import threading
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def kill_tree(proc):
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=NO_WINDOW, timeout=15)
        else:
            proc.kill()
    except Exception:  # noqa: BLE001
        pass


class AcpClient:
    def __init__(self, argv, cwd, on_event, env=None):
        self.argv, self.cwd, self.on_event = argv, cwd, on_event
        self.env = dict(os.environ if env is None else env)
        self.env.setdefault("PYTHONUTF8", "1")
        self.proc = None
        self.lock = threading.Lock()
        self.next_id = 0
        self.pending = {}
        self.perms = {}                 # request id -> JSON-RPC id waiting for the user
        self.sid = None
        self.init = {}
        self.new = {}
        self.busy = False
        self.stderr_tail = []
        self.closed = False

    # --- wire ---
    def _write(self, obj):
        data = (json.dumps(obj) + "\n").encode("utf-8")
        with self.lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def call(self, method, params, timeout=60):
        if not self.alive():
            return {"error": {"message": "the adapter has stopped; start a new chat"}}
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            box = self.pending[rid] = {"ev": threading.Event(), "msg": None}
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        if not box["ev"].wait(timeout):
            self.pending.pop(rid, None)
            raise TimeoutError(f"{method}: no answer in {timeout} s")
        return box["msg"]

    def _read_out(self):
        for raw in self.proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            m = msg.get("method")
            if m is None and "id" in msg:
                box = self.pending.pop(msg["id"], None)
                if box:
                    box["msg"] = msg
                    box["ev"].set()
            elif m == "session/update":
                self.on_event("update", (msg.get("params") or {}).get("update") or {})
            elif m == "session/request_permission":
                p = msg.get("params") or {}
                tc = p.get("toolCall") or {}
                key = str(msg["id"])
                self.perms[key] = msg["id"]
                self.on_event("permission", {"id": key, "title": tc.get("title") or "Permission needed",
                                             "kind": tc.get("kind") or "other", "toolCallId": tc.get("toolCallId"),
                                             "options": p.get("options") or [], "raw": tc.get("rawInput")})
            elif "id" in msg:
                self._write({"jsonrpc": "2.0", "id": msg["id"],
                             "error": {"code": -32601, "message": "not supported by this client"}})
        for box in list(self.pending.values()):
            box["msg"] = {"error": {"message": f"the adapter exited (code {self.proc.poll()})"}}
            box["ev"].set()
        if not self.closed:
            self.on_event("agent_exit", {"code": self.proc.poll(), "stderr": "\n".join(self.stderr_tail[-8:])})

    def _read_err(self):
        for raw in self.proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            self.stderr_tail.append(line)
            del self.stderr_tail[:-60]
            self.on_event("stderr", line)

    # --- session ---
    def start(self, mcp_servers=None):
        self.proc = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=self.env, cwd=self.cwd, creationflags=NO_WINDOW)
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        r = self.call("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                                                                  "terminal": False}}, 120)
        if "error" in r:
            raise RuntimeError("initialize failed: " + json.dumps(r["error"])[:400])
        self.init = r.get("result") or {}
        r = self.call("session/new", {"cwd": self.cwd, "mcpServers": mcp_servers or []}, 180)
        if "error" in r:
            e = r["error"]
            raise RuntimeError("session/new failed: " + (e.get("message") or "") + " " +
                               json.dumps(e.get("data"))[:300] if e.get("data") else "session/new failed: " + str(e.get("message")))
        self.new = r.get("result") or {}
        self.sid = self.new.get("sessionId")
        return self.state()

    def state(self):
        return {"agentInfo": self.init.get("agentInfo") or {}, "authMethods": self.init.get("authMethods") or [],
                "agentCapabilities": self.init.get("agentCapabilities") or {},
                "configOptions": self.new.get("configOptions") or [], "modes": self.new.get("modes"),
                "models": self.new.get("models"), "sessionId": self.sid}

    def prompt(self, blocks):
        if not self.alive():
            raise RuntimeError("the adapter has stopped; start a new chat")
        if self.busy:
            raise RuntimeError("a turn is already running")
        self.busy = True

        def run():
            stop, err = None, None
            try:
                r = self.call("session/prompt", {"sessionId": self.sid, "prompt": blocks}, 3600)
                if "error" in r:
                    e = r["error"]
                    err = (e.get("message") or "error") + ((": " + json.dumps(e["data"])[:300]) if e.get("data") else "")
                else:
                    stop = (r.get("result") or {}).get("stopReason")
            except Exception as ex:  # noqa: BLE001
                err = str(ex)
            self.busy = False
            self.on_event("turn_end", {"stop": stop, "error": err})
        threading.Thread(target=run, daemon=True).start()

    def cancel(self):
        if self.sid:
            self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.sid}})

    def set_config(self, cid, value):
        r = self.call("session/set_config_option", {"sessionId": self.sid, "configId": cid, "value": value}, 60)
        if "error" in r:
            raise RuntimeError((r["error"] or {}).get("message") or "set_config_option failed")
        self.new["configOptions"] = (r.get("result") or {}).get("configOptions") or self.new.get("configOptions")
        return self.new["configOptions"]

    def answer(self, key, option_id):
        rid = self.perms.pop(str(key), None)
        if rid is None:
            return False
        if option_id is None:
            res = {"outcome": {"outcome": "cancelled"}}
        else:
            res = {"outcome": {"outcome": "selected", "optionId": option_id}}
        self._write({"jsonrpc": "2.0", "id": rid, "result": res})
        return True

    def close(self):
        self.closed = True
        try:
            if self.proc and self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        end = time.monotonic() + 3
        while self.proc and self.proc.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        if self.proc and self.proc.poll() is None:
            kill_tree(self.proc)
