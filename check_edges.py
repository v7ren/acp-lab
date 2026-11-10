"""check_edges.py: edge cases of the studio against the fake native agent and real error paths. No model cost."""
import sys, time, subprocess
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import check_studio as cs
cs.PORT = 8768; cs.BASE = "http://127.0.0.1:8768"
srv = subprocess.Popen([sys.executable, str(cs.HERE / "acp_studio.py"), "--no-browser", "--port", "8768"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=cs.HERE)
try:
    for _ in range(50):
        try: cs.api("/api/agents"); break
        except Exception: time.sleep(0.2)
    rec = cs.rec
    r = cs.api("/api/open", {"name": "fakenat"}); chat = r["chat"]; ev = cs.Events(chat)
    # CJK + emoji round trip through the core and the agent (fake agent answers "ok" but must not crash on the text)
    n = ev.mark(); cs.api("/api/prompt", {"chat": chat, "text": "你好，請建立一個檔案 😀 pineapple"})
    end = ev.wait(n, lambda e: e["kind"] == "turn_end")
    rec("CJK and emoji prompt", bool(end) and not end["data"]["error"] and "pineapple" in ev.text(n), repr(ev.text(n)))
    # 300 KB prompt
    n = ev.mark(); cs.api("/api/prompt", {"chat": chat, "text": "pineapple " + "x" * 300000}, timeout=120)
    end = ev.wait(n, lambda e: e["kind"] == "turn_end", 60)
    rec("300 KB prompt", bool(end) and not end["data"]["error"], str(end and end["data"])[:100])
    # adapter killed mid-turn
    n = ev.mark(); cs.api("/api/prompt", {"chat": chat, "text": "count from 1"}); time.sleep(0.6)
    subprocess.run(["taskkill", "/PID", str(r["pid"]), "/T", "/F"], capture_output=True)
    gone = ev.wait(n, lambda e: e["kind"] in ("agent_exit",), 15); end = ev.wait(n, lambda e: e["kind"] == "turn_end", 15)
    rec("adapter killed mid-turn is reported", bool(gone) and bool(end and end["data"]["error"]), str(end and end["data"])[:90])
    again = cs.api("/api/prompt", {"chat": chat, "text": "hi"})
    n2 = ev.mark(); end2 = ev.wait(n2, lambda e: e["kind"] == "turn_end", 15)
    rec("prompt after adapter death errors, no hang", bool(again.get("error")) or bool(end2 and end2["data"]["error"]), str(again)[:80])
    # a native agent whose session/new fails (gemini on this account): message reaches the person
    g = cs.api("/api/open", {"name": "gemini"})
    rec("session/new failure explained", bool(g.get("error")) and len(g["error"]) > 20, g.get("error", "")[:160].replace("\n", " "))
    # open the same adapter twice at once
    a = cs.api("/api/open", {"name": "fakenat"}); b = cs.api("/api/open", {"name": "fakenat"})
    rec("two chats side by side", a.get("chat") and b.get("chat") and a["chat"] != b["chat"])
    for c in (a, b):
        cs.api("/api/close", {"chat": c["chat"]})
    # cross-origin and foreign host requests are refused
    import urllib.request
    q = urllib.request.Request(cs.BASE + "/api/agents", headers={"Host": "evil.example"})
    try: urllib.request.urlopen(q, timeout=10); ok = False
    except Exception as e: ok = "403" in str(e)
    rec("foreign Host refused", ok)
    q = urllib.request.Request(cs.BASE + "/api/open", data=b'{"name":"fakenat"}', headers={"Origin": "http://evil.example", "Content-Type": "application/json"}, method="POST")
    try: urllib.request.urlopen(q, timeout=10); ok = False
    except Exception as e: ok = "403" in str(e)
    rec("foreign Origin refused", ok)
finally:
    srv.terminate()
print(f"TOTAL {sum(cs.res)}/{len(cs.res)}")
