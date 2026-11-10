"""check_live.py <adapter> "<prompt>" [--allow]: one real turn through the studio API; prints what the chat window would show. Uses the agent's own login/model (a few tokens)."""
import sys, json, time, subprocess, collections
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import check_studio as cs
cs.PORT = 8767; cs.BASE = "http://127.0.0.1:8767"
name, prompt = sys.argv[1], sys.argv[2]; allow = "--allow" in sys.argv
srv = subprocess.Popen([sys.executable, str(cs.HERE / "acp_studio.py"), "--no-browser", "--port", "8767"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=cs.HERE)
try:
    for _ in range(50):
        try: cs.api("/api/agents"); break
        except Exception: time.sleep(0.2)
    r = cs.api("/api/open", {"name": name}); 
    if "error" in r: print("OPEN FAILED:", r["error"]); sys.exit(1)
    st = r["state"]; print("agent:", st["agentInfo"], "auth:", [a.get("name") for a in st["authMethods"]])
    for o in st["configOptions"]: print(" chip", o["id"], o.get("category"), "=", o.get("currentValue"), f"({len(o['options'])} choices)")
    ev = cs.Events(r["chat"]); cs.api("/api/prompt", {"chat": r["chat"], "text": prompt})
    t0 = time.time(); seen = 0; kinds = collections.Counter(); text = ""
    while time.time() - t0 < 180:
        for e in ev.since(seen):
            seen = e["i"] + 1; d = e["data"]
            if e["kind"] == "update":
                k = d.get("sessionUpdate"); kinds[k] += 1
                if k == "agent_message_chunk": text += (d.get("content") or {}).get("text", "")
                if k in ("tool_call", "tool_call_update") and d.get("status"): print(" tool", d.get("toolCallId","")[:8], d.get("kind"), d.get("status"), (d.get("title") or "")[:60])
                if k == "available_commands_update": print(" commands:", len(d.get("availableCommands", [])))
                if k == "usage_update": print(" usage:", d.get("used"), "/", d.get("size"))
                if k == "plan": print(" plan:", len(d.get("entries", [])))
            elif e["kind"] == "permission":
                print(" PERMISSION:", d["title"], [o["name"] for o in d["options"]])
                want = "allow" if allow else "reject"
                opt = next((o["optionId"] for o in d["options"] if o.get("kind","").startswith(want)), None)
                cs.api("/api/permission", {"chat": r["chat"], "id": d["id"], "option": opt}); print("  answered", want)
            elif e["kind"] == "turn_end":
                print("TURN END:", d); print("TEXT:", text[:500]); print("KINDS:", dict(kinds)); raise SystemExit
        time.sleep(0.1)
    print("TIMEOUT")
finally:
    srv.terminate()
