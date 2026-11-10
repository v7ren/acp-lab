"""check_qodercli.py: text, tool card, resume and cancel for gen/qodercli.toml through acp_shim. Uses real Qoder credits (few small calls)."""
import sys as _s; _s.stdout.reconfigure(encoding="utf-8", errors="replace")
import os, sys, tempfile, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check_adapter_client import Adapter
work = tempfile.mkdtemp(prefix="qoder-work-")
env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
ad = Adapter(f'"{sys.executable}" "{HERE/"acp_shim.py"}" "{HERE/"gen"/"qodercli.toml"}"', work, env)
res = []
def rec(n, ok, d=""): res.append(ok); print(("PASS " if ok else "FAIL ")+n+(f"  [{d}]" if d else ""), flush=True)
try:
    ad.wait(ad.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}), 30)
    sid = ad.wait(ad.request("session/new", {"cwd": work, "mcpServers": []}), 30)["result"]["sessionId"]
    def prompt(t, to=150):
        ad.reset(); r = ad.wait(ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type":"text","text":t}]}), to)
        return r, "".join((u.get("content") or {}).get("text","") for u,_ in ad.snapshot() if u.get("sessionUpdate")=="agent_message_chunk")
    r, t = prompt("Remember the word BANANA42. Reply only: ok")
    rec("text", (r.get("result") or {}).get("stopReason")=="end_turn" and t.strip()!="", repr(t[:60]))
    r, t = prompt("What word did I ask you to remember? Reply with just the word.")
    rec("resume/memory", "BANANA42" in t.upper(), repr(t[:60]))
    r, t = prompt("Run the shell command: echo hi > tool.txt")
    tools = [u for u,_ in ad.snapshot() if u.get("sessionUpdate") in ("tool_call","tool_call_update")]
    rec("tool card", len(tools) >= 1 and (r.get("result") or {}).get("stopReason")=="end_turn", f"events={len(tools)} file={(Path(work)/'tool.txt').exists()} stop={(r.get('result') or {}).get('stopReason')} err={r.get('error')}")
    ad.reset()
    rid = ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type":"text","text":"Write a 2000 word essay about the ocean."}]})
    time.sleep(3); t0 = time.monotonic(); ad.notify("session/cancel", {"sessionId": sid})
    try:
        r = ad.wait(rid, 30); lat = time.monotonic()-t0
        rec("cancel", (r.get("result") or {}).get("stopReason")=="cancelled" and lat<5, f"{lat:.2f}s {r.get('result') or r.get('error')}")
    except TimeoutError: rec("cancel", False, "no reply")
    rec("stdout clean", not ad.bad_lines, str(ad.bad_lines[:2]))
finally:
    ad.close()
print(f"TOTAL {sum(res)}/{len(res)} PASS")
