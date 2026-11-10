"""check_studio.py: drive acp_studio.py's HTTP API against the fake native agent (no model, no cost). Lab only.

    python check_studio.py [--agent fakenat] [--port 8766]
Starts its own studio server, then checks: open, config chips, model switch reaches the agent, prompt/stream,
memory, permission allow and reject, cancel and the next prompt, error turn, attachment link, close.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 8766
BASE = f"http://127.0.0.1:{PORT}"
res = []


def rec(name, ok, detail=""):
    res.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def api(path, body=None, timeout=60):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"_status": e.code, **json.loads(e.read().decode() or "{}")}


class Events:
    def __init__(self, chat):
        self.items, self.lock = [], threading.Lock()
        self.r = urllib.request.urlopen(f"{BASE}/api/events?chat={chat}&from=0", timeout=120)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            for raw in self.r:
                if raw.startswith(b"data: "):
                    with self.lock:
                        self.items.append(json.loads(raw[6:].decode()))
        except Exception:  # noqa: BLE001
            pass

    def mark(self):
        with self.lock:
            return len(self.items)

    def since(self, n):
        with self.lock:
            return list(self.items[n:])

    def wait(self, n, pred, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            for e in self.since(n):
                if pred(e):
                    return e
            time.sleep(0.05)
        return None

    def text(self, n):
        return "".join(((e["data"].get("content") or {}).get("text", "")) for e in self.since(n)
                       if e["kind"] == "update" and e["data"].get("sessionUpdate") == "agent_message_chunk")


def main():
    agent = "fakenat"
    if "--agent" in sys.argv:
        agent = sys.argv[sys.argv.index("--agent") + 1]
    srv = subprocess.Popen([sys.executable, str(HERE / "acp_studio.py"), "--no-browser", "--port", str(PORT)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=HERE)
    try:
        for _ in range(50):
            try:
                api("/api/agents")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        names = [a["name"] for a in api("/api/agents")["agents"]]
        rec("agents listed", agent in names, f"{len(names)} adapters")
        r = api("/api/open", {"name": agent})
        chat = r.get("chat")
        rec("open chat", bool(chat) and "state" in r, r.get("error", "")[:200])
        if not chat:
            return
        st = r["state"]
        opts = st.get("configOptions") or []
        rec("config chips offered", len(opts) >= 1, ", ".join(f"{o['id']}({o.get('category')})" for o in opts))
        ev = Events(chat)
        # model switch
        model = next((o for o in opts if o.get("category") == "model"), opts[0] if opts else None)
        if model:
            other = next(x["value"] for x in model["options"] if x["value"] != model.get("currentValue"))
            out = api("/api/config", {"chat": chat, "id": model["id"], "value": other})
            got = next((o.get("currentValue") for o in out.get("configOptions", []) if o["id"] == model["id"]), None)
            rec("model switch", got == other, f"{model['id']}: {model.get('currentValue')} -> {got}")
            bad = api("/api/config", {"chat": chat, "id": model["id"], "value": "nope-xyz"})
            rec("bad value refused", bool(bad.get("error")), str(bad.get("error"))[:80])
        # stream + memory
        n = ev.mark()
        api("/api/prompt", {"chat": chat, "text": "say pineapple"})
        end = ev.wait(n, lambda e: e["kind"] == "turn_end")
        rec("prompt streams, ends", end is not None and not end["data"]["error"] and "pineapple" in ev.text(n), repr(ev.text(n)))
        n = ev.mark()
        api("/api/prompt", {"chat": chat, "text": "what word did I say"})
        ev.wait(n, lambda e: e["kind"] == "turn_end")
        rec("memory", "pineapple" in ev.text(n), repr(ev.text(n)))
        # permission allow / reject (tool card + ask)
        work = Path(r["cwd"])
        for choice, label in (("reject_once", "reject"), ("allow_once", "allow")):
            n = ev.mark()
            api("/api/prompt", {"chat": chat, "text": "create hello.txt please"})
            p = ev.wait(n, lambda e: e["kind"] == "permission")
            if not p:
                rec(f"permission {label}", False, "no ask")
                continue
            want = "allow" if choice == "allow_once" else "reject"
            opt = next((o["optionId"] for o in p["data"]["options"] if o.get("kind", "").startswith(want)), None)
            api("/api/permission", {"chat": chat, "id": p["data"]["id"], "option": opt})
            ev.wait(n, lambda e: e["kind"] == "turn_end")
            wrote = (work / "hello.txt").exists()
            rec(f"permission {label}", wrote == (choice == "allow_once"),
                f"file={wrote} text={ev.text(n)!r} title={p['data']['title']!r}")
        # unknown permission id is refused politely
        rec("stale permission id", api("/api/permission", {"chat": chat, "id": "999", "option": "x"}).get("ok") is False)
        # error turn
        n = ev.mark()
        api("/api/prompt", {"chat": chat, "text": "401 test"})
        end = ev.wait(n, lambda e: e["kind"] == "turn_end")
        rec("error turn shown", bool(end and end["data"]["error"]), str(end and end["data"]["error"])[:80])
        # second prompt while busy is refused
        n = ev.mark()
        api("/api/prompt", {"chat": chat, "text": "count from 1"})
        time.sleep(0.5)
        again = api("/api/prompt", {"chat": chat, "text": "hi"})
        rec("prompt while busy refused", bool(again.get("error")), str(again.get("error"))[:60])
        # cancel
        t0 = time.time()
        api("/api/cancel", {"chat": chat})
        end = ev.wait(n, lambda e: e["kind"] == "turn_end", 10)
        rec("cancel", bool(end) and end["data"]["stop"] == "cancelled" and time.time() - t0 < 5,
            f"{end and end['data']} {time.time()-t0:.2f}s")
        n = ev.mark()
        api("/api/prompt", {"chat": chat, "text": "say pineapple again"})
        end = ev.wait(n, lambda e: e["kind"] == "turn_end")
        rec("prompt after cancel", bool(end) and not end["data"]["error"], ev.text(n)[:40])
        # attachment becomes a link the agent sees
        n = ev.mark()
        api("/api/prompt", {"chat": chat, "text": "look", "files": [str(HERE / "LAB-REPORT.md")]})
        end = ev.wait(n, lambda e: e["kind"] == "turn_end")
        rec("attachment accepted", bool(end) and not end["data"]["error"])
        # close, then closed chat is refused
        api("/api/close", {"chat": chat})
        rec("closed chat refused", bool(api("/api/prompt", {"chat": chat, "text": "x"}).get("error")))
        rec("unknown adapter refused", bool(api("/api/open", {"name": "no-such"}).get("error")))
        rec("bad name refused", bool(api("/api/open", {"name": "../x"}).get("error")))
        rec("create empty refused", bool(api("/api/create", {"command": ""}).get("error")))
    finally:
        srv.terminate()
        try:
            srv.wait(5)
        except Exception:  # noqa: BLE001
            srv.kill()
    print(f"TOTAL {sum(res)}/{len(res)} PASS")


if __name__ == "__main__":
    main()
