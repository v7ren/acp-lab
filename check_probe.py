"""check_probe.py: the probe against fake CLIs. No model, no cost. Lab only."""
import sys, json, tempfile, subprocess, time, tomllib
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import probe_cli, acp_any
probe_cli.FIRST_BYTE, probe_cli.IDLE, probe_cli.TOTAL = 4, 4, 20
FAKE = str(HERE / "fakes" / "fake_cli.py")
res = []
def rec(n, ok, d=""): res.append(ok); print(("PASS " if ok else "FAIL ") + n + (f"  [{d}]" if d else ""), flush=True)
def run(mode, name, extra=()):
    gen = Path(tempfile.mkdtemp(prefix="probe-")); tokens = [sys.executable, FAKE, mode]
    helps = acp_any.help_text(tokens)
    t0 = time.time(); toml, note = probe_cli.probe(tokens, name, helps, gen); return toml, note, gen, time.time() - t0
# json CLI
toml, note, gen, _ = run("json", "fj")
d = tomllib.loads(toml.read_text(encoding="utf-8")) if toml else {}
sh = d.get("shim", {})
rec("json: rule driver written", sh.get("driver") == "rule", note[:90])
rec("json: print + stream-json flags", "--print" in sh.get("argv", []) and "-o" in sh.get("argv", []) or "--output-format" in sh.get("argv", []), str(sh.get("argv"))[-80:])
rules = sh.get("rule", [])
rec("json: text, done and session rules inferred", {"text", "done", "session_id"} <= {r["emit"] for r in rules}, str([r["emit"] for r in rules]))
opt = (sh.get("option") or [{}])[0]
rec("json: model option from --list-models", opt.get("id") == "model" and opt.get("values", [])[:2] == ["default", "alpha-1"], str(opt.get("values")))
rec("json: no bypass flag enabled", "dangerously" not in json.dumps(sh.get("argv")))
rec("json: resume flag mapped", sh.get("resume_args") == ["-r", "{session}"], str(sh.get("resume_args")))
# the written definition really works through the shim
if toml:
    from check_adapter_client import Adapter
    ad = Adapter(f'"{sys.executable}" "{HERE/"acp_shim.py"}" "{toml}"', str(gen), {**__import__("os").environ, "PYTHONUTF8": "1"})
    try:
        ad.wait(ad.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}), 30)
        sid = ad.wait(ad.request("session/new", {"cwd": str(gen), "mcpServers": []}), 30)["result"]["sessionId"]
        r = ad.wait(ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "Reply with exactly: hello-xyz"}]}), 30)
        txt = "".join((u.get("content") or {}).get("text", "") for u, _ in ad.snapshot() if u.get("sessionUpdate") == "agent_message_chunk")
        rec("json: shim round trip", (r.get("result") or {}).get("stopReason") == "end_turn" and "hello-xyz" in txt, repr(txt))
    finally: ad.close()
# plain CLI
toml, note, gen, _ = run("plain", "fp")
d = tomllib.loads(toml.read_text(encoding="utf-8")) if toml else {}
rec("plain: text driver written", d.get("shim", {}).get("driver") == "text", note[:90])
# TUI is stopped fast and leaves no orphan
toml, note, gen, secs = run("tui", "ft")
rec("tui: refused quickly", toml is None and "tui" in note and secs < 12, f"{secs:.1f}s {note[:80]}")
# silent CLI
toml, note, gen, secs = run("silent", "fs")
rec("silent: first-byte timeout", toml is None and "no-output" in note and secs < 15, f"{secs:.1f}s {note[:80]}")
# signed out
toml, note, gen, _ = run("signedout", "fo")
rec("signed out: told to log in", toml is None and "signed out" in note, note[:90])
# secret masked in the saved sample
toml, note, gen, _ = run("secret", "fx")
sample = (gen / "fx.probe.json").read_text(encoding="utf-8")
rec("secret masked in probe.json", "abcdefghijklmnopqrstuvwxyz0123456789" not in sample and "<masked>" in sample)
# no headless flag at all
tokens = [sys.executable, FAKE, "nohelp"]
rec("no headless: static scan says so", probe_cli.probe(tokens, "fn", acp_any.help_text(tokens), Path(tempfile.mkdtemp()))[0] is None)
# budget: never more than MAX_CALLS model runs
calls = []
orig = probe_cli.run_guarded
probe_cli.run_guarded = lambda argv, *a, **k: (calls.append(argv), orig(argv, *a, **k))[1]
run("silent", "fb")
rec("budget: at most 2 model calls", sum(1 for c in calls if any("Reply with exactly" in x for x in c)) <= probe_cli.MAX_CALLS, str(len(calls)))
print(f"TOTAL {sum(res)}/{len(res)} PASS")
