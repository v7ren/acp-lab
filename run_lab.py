"""Lab driver: acts as an ACP client over pipes to acp_shim.py + fake agent. Prints PASS/FAIL."""
import json, os, queue, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class Lab:
    def __init__(self):
        self.p = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "acp_shim.py"), os.path.join(HERE, "fake.toml")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1, creationflags=NO_WINDOW)
        self.inbox, self.err = queue.Queue(), []
        self.updates, self.perms, self.responses = [], [], {}
        self.perm_answer = "allow_once"  # optionId to answer with; None answers "cancelled"
        self.next_id = 0
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read_out(self):
        for line in self.p.stdout:
            self.inbox.put(line)
        self.inbox.put(None)

    def _read_err(self):
        for line in self.p.stderr:
            self.err.append(line.strip())

    def _send(self, obj):
        self.p.stdin.write(json.dumps(obj) + "\n")
        self.p.stdin.flush()

    def request(self, method, params):
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        return self.next_id

    def notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def pump(self, timeout):
        try:
            line = self.inbox.get(timeout=timeout)
        except queue.Empty:
            return
        if line is None:
            raise RuntimeError("shim closed its stdout")
        msg = json.loads(line)
        if msg.get("method") == "session/request_permission":
            self.perms.append(msg["params"])
            answer = {"outcome": "cancelled"} if self.perm_answer is None else \
                {"outcome": "selected", "optionId": self.perm_answer}
            self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": answer}})
        elif msg.get("method") == "session/update":
            self.updates.append(msg["params"]["update"])
        elif "id" in msg and "method" not in msg:
            self.responses[msg["id"]] = msg

    def wait(self, rid, timeout=15):
        end = time.time() + timeout
        while rid not in self.responses:
            if time.time() > end:
                raise TimeoutError(f"no reply to request {rid}")
            self.pump(0.2)
        return self.responses.pop(rid)

    def find_err(self, prefix, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            hits = [l for l in self.err if l.startswith(prefix)]
            if hits:
                return hits[-1][len(prefix):].strip()
            time.sleep(0.05)
        raise TimeoutError(f"no shim log line starting {prefix!r}")


def prompt(lab, sid, text):
    lab.updates, lab.perms = [], []
    rid = lab.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})
    resp = lab.wait(rid)
    return resp.get("result", {}), lab.updates


def agent_text(ups):
    return [u["content"]["text"] for u in ups if u.get("sessionUpdate") == "agent_message_chunk"]


def pid_alive(pid):
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                             text=True, creationflags=NO_WINDOW, timeout=10).stdout
        return str(pid) in out.split()
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def run(lab):
    results = []

    def check(name, ok, detail=""):
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f"  [{detail}]"))
        results.append(bool(ok))

    init = lab.wait(lab.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}))
    caps = init.get("result", {})
    bogus = lab.wait(lab.request("bogus/method", {}))
    sid = lab.wait(lab.request("session/new", {"cwd": HERE, "mcpServers": []})).get("result", {}).get("sessionId")
    check("handshake", caps.get("protocolVersion") == 1
          and caps.get("agentCapabilities", {}).get("loadSession") is False
          and bogus.get("error", {}).get("code") == -32601 and sid, f"{init} {bogus}")

    resp, ups = prompt(lab, sid, "hello")
    texts = agent_text(ups)
    check("streamed text in order", texts == ["alpha ", "beta ", "gamma"]
          and resp.get("stopReason") == "end_turn", f"{texts} {resp}")
    tools = [(u["sessionUpdate"], u.get("status"), u.get("toolCallId")) for u in ups
             if u.get("sessionUpdate") in ("tool_call", "tool_call_update")]
    check("tool call start and update", tools == [("tool_call", "in_progress", "t1"),
                                                  ("tool_call_update", "completed", "t1")], tools)

    agent1 = lab.find_err("[shim] agent session ")
    resp, ups = prompt(lab, sid, "hello again")
    first = agent_text(ups)[:1]
    check("second prompt passes --resume", first == [f"resumed {agent1}"], first)

    lab.perm_answer = "allow_once"
    resp, ups = prompt(lab, sid, "ask delete a.txt")
    check("permission allow", len(lab.perms) == 1 and lab.perms[0]["toolCall"]["toolCallId"] == "p1"
          and "allowed a.txt" in agent_text(ups), f"{lab.perms} {agent_text(ups)}")

    lab.perm_answer = "reject_once"
    resp, ups = prompt(lab, sid, "ask delete a.txt")
    check("permission deny", len(lab.perms) == 1 and "denied a.txt" in agent_text(ups),
          f"{lab.perms} {agent_text(ups)}")

    lab.updates, lab.perms = [], []
    rid = lab.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "slow"}]})
    end = time.time() + 10
    while not agent_text(lab.updates) and time.time() < end:
        lab.pump(0.2)
    pid = int(lab.find_err("[shim] agent pid "))
    lab.notify("session/cancel", {"sessionId": sid})
    stop = lab.wait(rid).get("result", {}).get("stopReason")
    check("cancel returns cancelled", stop == "cancelled", stop)
    check("cancel kills agent pid", not pid_alive(pid), f"pid {pid} still alive")

    return all(results)


def close(lab):
    try:
        lab.p.stdin.close()
        lab.p.wait(5)
    except Exception:
        lab.p.kill()


def main():
    lab = Lab()
    try:
        ok = run(lab)
    except Exception as e:
        print(f"FAIL lab error: {e!r}")
        ok = False
    finally:
        close(lab)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
