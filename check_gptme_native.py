"""check_gptme_native.py: drive gptme's own ACP agent (through gptme_acp_winpipe.py) against the local mock.

Usage: python check_gptme_native.py
No real model is contacted: gptme gets OPENAI_BASE_URL pointing at the lab mock and a dummy key, in an
isolated home folder. The mock answers gptme's markdown tool format (```shell, ```save). Lab only.
"""
import sys as _s; _s.stdout.reconfigure(encoding="utf-8", errors="replace")
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_adapter_mock as M  # noqa: E402
from check_adapter_client import Adapter, descendants, process_table, kill_tree, pid_alive  # noqa: E402

PY = HERE / "gptme-env" / "venv" / "Scripts" / "python.exe"
LAUNCH = HERE / "gptme_acp_winpipe.py"

_orig_reply_for = M.reply_for


def gptme_reply_for(msgs, marker=None, pack=None):
    """gptme reads fenced tool blocks. After the model has already answered once since the last user
    message (so a tool ran), reply with plain text, or the same block would loop."""
    last_user = max((i for i, m in enumerate(msgs) if m.get("role") == "user"), default=-1)
    if any(m.get("role") == "assistant" for m in msgs[last_user + 1:]):
        return ["done"], 0.0, 200
    text = M._last_user(msgs)
    if "PROBE-SHELL" in text:
        return M._pieces("Running it.\n\n```shell\necho marked > marker.txt\n```\n", 12), 0.02, 200
    if "PROBE-CREATE" in text:
        return M._pieces("Creating it.\n\n```save new.txt\nhi\n```\n", 12), 0.02, 200
    return _orig_reply_for(msgs, marker, pack)


M.reply_for = gptme_reply_for

results = []


def record(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def main():
    mock = M.Mock("aider")
    home = tempfile.mkdtemp(prefix="gptme-home-")
    work = tempfile.mkdtemp(prefix="gptme-work-")
    env = {k: v for k, v in os.environ.items()
           if not any(w in k.upper() for w in ("KEY", "TOKEN", "SECRET", "PASSWORD"))}
    env.update(HOME=home, USERPROFILE=home, APPDATA=home, LOCALAPPDATA=home, XDG_CONFIG_HOME=home,
               OPENAI_BASE_URL=mock.base, OPENAI_API_BASE=mock.base, OPENAI_API_KEY="lab-dummy-key",
               MODEL="local/mock", GPTME_TELEMETRY_ENABLED="false", GPTME_CHECK_UPDATES="false",
               PYTHONUNBUFFERED="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    if os.environ.get("VIA_CORE"):
        cmd = f'"{sys.executable}" "{HERE / "launch_native_pair.py"}" -- "{PY}" "{LAUNCH}"'
    else:
        cmd = f'"{PY}" "{LAUNCH}"'
    print("command:", cmd)
    ad = Adapter(cmd, work, env)
    try:
        r = ad.wait(ad.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}), 60)
        record("initialize", (r.get("result") or {}).get("protocolVersion") == 1,
               json.dumps((r.get("result") or {}).get("agentCapabilities"))[:160])
        r = ad.wait(ad.request("session/new", {"cwd": work, "mcpServers": []}), 90)
        res = r.get("result") or {}
        sid = res.get("sessionId")
        record("session/new", bool(sid), (json.dumps(r.get("error")) if r.get("error") else
                                          "models=%s modes=%s" % (bool(res.get("models")), bool(res.get("modes")))))
        if not sid:
            print("stderr:", ad.stderr_tail())
            return

        def prompt(text, timeout=90):
            ad.reset()
            rid = ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})
            return ad.wait(rid, timeout)

        def msg_text():
            return "".join((u.get("content") or {}).get("text", "") for u, _ in ad.snapshot()
                           if u.get("sessionUpdate") == "agent_message_chunk")

        # text + streaming
        t0 = time.monotonic()
        r = prompt("PROBE-TEXT reply")
        chunks = [t for u, t in ad.snapshot() if u.get("sessionUpdate") == "agent_message_chunk"]
        record("text end_turn", (r.get("result") or {}).get("stopReason") == "end_turn",
               f"text={msg_text()!r} chunks={len(chunks)} {time.monotonic()-t0:.1f}s err={r.get('error')}")
        record("clean text", msg_text().strip() == "pineapple", f"got {msg_text()!r}")

        # memory
        r = prompt("What word did you just reply with?")
        record("memory", "pineapple" in msg_text().lower(), f"text={msg_text()!r}")

        # streaming over time
        r = prompt("PROBE-STREAM go")
        ts = [t for u, t in ad.snapshot() if u.get("sessionUpdate") == "agent_message_chunk"]
        record("streams over time", len(ts) > 2 and ts[-1] - ts[0] > 0.5,
               f"chunks={len(ts)} span={(ts[-1]-ts[0]) if ts else 0:.2f}s")

        # shell permission: reject then allow
        marker = Path(work) / "marker.txt"
        for answer, name in (("reject", "shell reject"), ("allow", "shell allow")):
            ad.answer = answer
            before = len(ad.perms)
            r = prompt("PROBE-SHELL run it")
            asked = len(ad.perms) - before
            ran = marker.exists()
            if answer == "reject":
                record(name, asked >= 1 and not ran and "result" in r,
                       f"asks={asked} ran={ran} stop={(r.get('result') or {}).get('stopReason')} err={r.get('error')}")
            else:
                record(name, asked >= 1 and ran, f"asks={asked} ran={ran} err={r.get('error')}")

        # file create permission: reject then allow
        newf = Path(work) / "new.txt"
        for answer, name in (("reject", "create reject"), ("allow", "create allow")):
            ad.answer = answer
            before = len(ad.perms)
            r = prompt("PROBE-CREATE it")
            asked = len(ad.perms) - before
            upd = [u for u, _ in ad.snapshot() if u.get("sessionUpdate") in ("tool_call", "tool_call_update")]
            has_diff = any(c.get("type") == "diff" for u in upd for c in (u.get("content") or []) if isinstance(c, dict))
            if answer == "reject":
                record(name, asked >= 1 and not newf.exists(), f"asks={asked} exists={newf.exists()} err={r.get('error')}")
            else:
                record(name, asked >= 1 and newf.exists(), f"asks={asked} exists={newf.exists()} diff={has_diff} tool_updates={len(upd)}")

        # model error
        r = prompt("PROBE-FAIL now")
        is_err = "error" in r
        record("model error is an error", is_err, f"stop={(r.get('result') or {}).get('stopReason')} err={str(r.get('error'))[:120]}")

        # cancel mid-turn (last: gptme's cancel may leave the turn running and taint what follows)
        ad.reset()
        rid = ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "PROBE-COUNT go"}]})
        ad.wait_chunk(30)
        t_c = time.monotonic()
        ad.notify("session/cancel", {"sessionId": sid})
        try:
            r = ad.wait(rid, 40)
            lat = ad.resp_time[rid] - t_c
            record("cancel within 5 s", (r.get("result") or {}).get("stopReason") == "cancelled" and lat < 5,
                   f"stop={(r.get('result') or {}).get('stopReason')} after {lat:.2f}s err={r.get('error')}")
        except TimeoutError:
            record("cancel within 5 s", False, "no reply within 40 s")
        r = prompt("PROBE-TEXT again", 60)
        record("prompt after cancel", (r.get("result") or {}).get("stopReason") == "end_turn",
               f"text={msg_text()!r} err={r.get('error')}")

        if os.environ.get("DUMP"):
            print("---- stderr tail")
            print(chr(10).join(list(ad.err)[-60:]))
            print("---- last raw")
            print(chr(10).join(l[:300] for l in ad.raw_lines()[-25:]))
        # stdout clean
        record("stdout clean", not ad.bad_lines, f"lines={len(ad.raw_lines())} bad={ad.bad_lines[:2]}")

        # shutdown: close stdin, tree must go
        pid = ad.p.pid
        tree = [pid] + descendants(pid, process_table())
        ad.p.stdin.close()
        time.sleep(5)
        alive = [p for p in tree if pid_alive(p)]
        record("exit on stdin close, no orphans", not alive, f"alive={alive}")
        if alive:
            kill_tree(alive)
    finally:
        try:
            ad.close()
        except Exception:
            pass
        mock.close()
    n_ok = sum(1 for _, ok, _ in results if ok)
    print(f"\nTOTAL {n_ok} PASS, {len(results) - n_ok} FAIL")


if __name__ == "__main__":
    main()
