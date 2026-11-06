"""check_cancel_ask.py: cancel while a permission ask is waiting. Lab only, fake model only.

Usage: python check_cancel_ask.py --cmd "<adapter command>" [--prompt TEXT] [--file NAME] [--next TEXT]

Control run: the client holds the ask, then allows it. Something must happen (the turn ends, and
the file exists if --file is given), so the test cannot pass just because the ask does nothing.
Test run: the client holds the ask, sends session/cancel, and the prompt must end 'cancelled' within
1 second. Then the client answers the ask late with allow. The adapter must stay silent (no stdout
line after the prompt's reply), the file must not appear, and the next prompt must work.
Every process is stopped by PID. Exit 1 on FAIL.
"""
import argparse
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from check_adapter_client import descendants, kill_pid, process_table  # noqa: E402
from check_adapter_mock import Mock  # noqa: E402
from stress_adapter import StressClient, wait_until  # noqa: E402

LIMIT = 1.0


def stop_adapter(ad):
    """Close stdin, give the adapter a moment, then stop what is left by PID."""
    ad.hold = False
    pids = [ad.p.pid] + descendants(ad.p.pid, process_table())
    try:
        ad.p.stdin.close()
    except OSError:
        pass
    end = time.monotonic() + 8
    while ad.p.poll() is None and time.monotonic() < end:
        time.sleep(0.2)
    for pid in pids:
        kill_pid(pid)


def run_one(cmd, env, args, cancel):
    work = tempfile.mkdtemp(prefix="cancel_ask_")
    ad = None
    try:
        ad = StressClient(cmd, work, env)
        ad.wait(ad.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}), 120)
        sid = ad.wait(ad.request("session/new", {"cwd": work, "mcpServers": []}), 120)["result"]["sessionId"]
        ad.hold = True
        rid = ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": args.prompt}]})
        if not wait_until(lambda: len(ad.perms) >= 1, 60):
            return False, "no permission request arrived"
        target = os.path.join(work, args.file) if args.file else None
        if not cancel:
            ad.hold = False
            ad.release("allow")
            resp = ad.wait(rid, 60)
            stop = (resp.get("result") or {}).get("stopReason")
            made = bool(target and os.path.isfile(target))
            return stop == "end_turn" and (made or not target), \
                f"allowed ask -> stop={stop}{', ' + args.file + ' exists' if made else ''}"
        t0 = time.monotonic()
        ad.notify("session/cancel", {"sessionId": sid})
        try:
            resp = ad.wait(rid, 5)
        except TimeoutError:
            return False, "turn did not end within 5 s of the cancel"
        took = ad.resp_time[rid] - t0
        stop = (resp.get("result") or {}).get("stopReason")
        lines = len(ad.raw_lines())
        ad.hold = False
        ad.release("allow")                      # the late answer
        time.sleep(1.5)
        late = ad.raw_lines()[lines:]
        problems = []
        if stop != "cancelled":
            problems.append(f"stopReason={stop!r}")
        if took > LIMIT:
            problems.append(f"ended {took:.2f} s after the cancel, limit {LIMIT} s")
        if late:
            problems.append(f"{len(late)} stdout line(s) after the reply, first {late[0][:100]!r}")
        if target and os.path.exists(target):
            problems.append(f"{args.file} was created after the cancel")
        if ad.p.poll() is not None:
            problems.append("adapter exited")
        else:
            nrid = ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": args.next}]})
            try:
                nxt = ad.wait(nrid, 60)
                if (nxt.get("result") or {}).get("stopReason") != "end_turn":
                    problems.append(f"next prompt: {str(nxt)[:100]}")
            except TimeoutError:
                problems.append("next prompt hung")
        detail = f"stop={stop} in {took:.2f} s, stdout lines after the reply={len(late)}"
        return not problems, detail + ("; " + "; ".join(problems) if problems else "; late answer ignored, next prompt ok")
    finally:
        if ad is not None:
            stop_adapter(ad)
        shutil.rmtree(work, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cmd", required=True)
    ap.add_argument("--prompt", default="PROBE-CREATE: create new.txt")
    ap.add_argument("--file", default="new.txt", help="file the allowed ask would create ('' for none)")
    ap.add_argument("--next", default="PROBE-TEXT: say the word")
    args = ap.parse_args()
    mock = Mock("aider")
    env = {k: v for k, v in os.environ.items() if "API_KEY" not in k and "AUTH_TOKEN" not in k}
    env.pop("TERM", None)
    env.update(OPENAI_API_BASE=mock.base, OPENAI_BASE_URL=mock.base, OPENAI_API_KEY="sk-checker-fake",
               AIDER_MODEL="openai/mock", AIDER_MODEL_2="openai/mock-b",
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    failed = False
    try:
        for name, cancel in (("control", False), ("cancel_in_ask", True)):
            ok, detail = run_one(args.cmd, env, args, cancel)
            print(f"{'PASS' if ok else 'FAIL'} {name:<14} {detail}", flush=True)
            failed |= not ok
    finally:
        mock.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
