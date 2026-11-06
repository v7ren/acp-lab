"""check_echo.py: the protocol checks that apply to the echo driver, run through the shared core.
Lab only. The echo driver calls no model, so the checks that need model replies, file edits or
shell commands are listed as N/A with the reason. The probes that do run are the same functions
check_adapter.py uses, unchanged. Then checks of the core against the driver's declared
capabilities: options, cancel, permission asks, tool lifecycle.

Usage: python check_echo.py [--python PATH]
"""
import argparse
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_adapter as ca  # noqa: E402
from check_adapter_mock import Mock  # noqa: E402

# probe -> why it cannot apply to a driver that declares what echo declares
NOT_APPLICABLE = {
    "no_noise": "needs model words ('quick brown fox'); echo calls no model",
    "edit_tool": "needs a model that edits files; diffs=false",
    "mention_deny": "needs a model and file context; echo has no file access",
    "no_escape": "needs file context; echo has no file access",
    "perm_allow": "needs a model that creates a file",
    "perm_deny": "needs a model that creates a file",
    "shell_deny": "needs a model that runs a command",
    "shell_allow": "needs a model that runs a command",
    "cancel": "its follow-up needs a model reply ('pineapple'); cancel is checked below",
    "memory": "needs the model request to carry earlier replies",
    "error": "needs a model error; echo has none",
    "thought_split": "thoughts=false",
    "thought_inline": "thoughts=false",
    "edit_hidden": "needs a model that edits files; diffs=false",
    "shell_output": "needs a model that runs a command",
}


def own_checks(ctx):
    ad, sid, res = ca.open_session(ctx)
    out = []
    caps = (res.get("_meta") or {}).get("driver") or {}
    flags = {k: caps.get(k) for k in ("streaming", "permissions", "diffs", "cancel", "usage", "thoughts")}
    out.append(("capabilities", f"core reports the driver's declaration {flags}",
                all(isinstance(v, bool) for v in flags.values())))
    opts = ca.options(res)
    out.append(("options", f"session/new lists {list(opts)}", "mode" in opts))
    r = ca.call(ad, "session/set_config_option", {"sessionId": sid, "configId": "mode", "value": "loud"}, 15, "set")
    t = ca.prompt(ad, sid, "abc")
    out.append(("option_applied", f"after mode=loud the echo is {t['text']!r}",
                t["text"] == "ECHO: ABC" and "error" not in r))
    r = ca.call(ad, "session/set_config_option", {"sessionId": sid, "configId": "mode", "value": "nope"}, 15, "set")
    out.append(("option_bad", "unknown value refused", "error" in r))
    ad.reset()
    rid = ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "x" * 200}]})
    ad.wait_chunk(10)
    t0 = time.monotonic()
    ad.notify("session/cancel", {"sessionId": sid})
    resp = ad.wait(rid, 5)
    took = time.monotonic() - t0
    nxt = ca.prompt(ad, sid, "again")
    out.append(("cancel", f"cancelled in {took:.2f} s; next prompt text {nxt['text']!r}",
                (resp.get("result") or {}).get("stopReason") == "cancelled" and nxt["text"] == "ECHO: AGAIN"
                and nxt["stop"] == "end_turn"))
    for answer, word in (("allow", "ALLOWED"), ("reject", "DENIED")):
        ad.answer = answer
        t = ca.prompt(ad, sid, "ask may I")
        out.append((f"ask_{answer}", f"{len(ad.perms)} ask(s) so far; text {t['text']!r}", word in t["text"]))
    t = ca.prompt(ad, sid, "tool go")
    tc = [u for u in t["updates"] if u.get("sessionUpdate") in ("tool_call", "tool_call_update")]
    st = [u.get("status") for u in tc]
    done = [u for u in tc if u.get("status") == "completed" and "done" in ca.tool_text([u])]
    out.append(("tool_lifecycle", f"statuses {st}",
                st[:1] == ["in_progress"] and bool(done) and tc[0].get("kind") == "execute"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args()
    core, drv = os.path.join(HERE, "core", "acp_core.py"), os.path.join(HERE, "drivers", "echo_driver.py")
    cmd = f'"{args.python}" "{core}" --name echo -- "{args.python}" "{drv}"'
    env = {k: v for k, v in os.environ.items() if "API_KEY" not in k and "AUTH_TOKEN" not in k}
    mock = Mock("aider")
    env.update(OPENAI_API_BASE=mock.base, OPENAI_API_KEY="sk-checker-fake", NO_PROXY="127.0.0.1,localhost")
    print(f"adapter: {cmd}")
    fails = 0
    try:
        for name, fn in ca.PROBES:
            if name in NOT_APPLICABLE:
                print(f"N/A   {name:<13} {NOT_APPLICABLE[name]}")
                continue
            ctx = ca.Ctx(cmd, env, mock)
            try:
                status, detail = ca.run_probe(name, fn, ctx)
            finally:
                for ad in ctx.adapters:
                    ad.close()
                shutil.rmtree(ctx.work, ignore_errors=True)
            fails += status == "FAIL"
            print(f"{status:<5} {name:<13} {' '.join(str(detail).split())[:200]}", flush=True)
        ctx = ca.Ctx(cmd, env, mock)
        try:
            for name, detail, ok in own_checks(ctx):
                fails += not ok
                print(f"{'PASS' if ok else 'FAIL':<5} {name:<13} {detail}", flush=True)
        except Exception as err:
            fails += 1
            print(f"FAIL  own_checks    {err!r}")
        finally:
            for ad in ctx.adapters:
                ad.close()
            shutil.rmtree(ctx.work, ignore_errors=True)
    finally:
        mock.close()
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
