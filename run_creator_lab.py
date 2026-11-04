"""run_creator_lab.py: proofs for acp_creator.py, check_def.py and driver "acp". Lab only.

Prints PASS/FAIL lines and exits 0 only if all pass. Never contacts a model: the toy agent and the
fake native agent are scripted, and the aider definition runs against the local mock.
"""
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEN = HERE / "gen"
PY = sys.executable
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
AIDER_EXE = "D:/pm-research/acp-lab/aider-env/venv/Scripts/aider.exe"
results = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f"  [{detail}]"), flush=True)
    results.append(bool(ok))


def run(args, timeout=900):
    return subprocess.run(args, cwd=str(HERE), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, creationflags=NO_WINDOW)


def forget_state(name):
    """Drop our own state file so the run starts fresh (a finished state makes the creator stop)."""
    (GEN / f"{name}.state.json").unlink(missing_ok=True)


def report(name):
    return json.loads((GEN / f"{name}.report.json").read_text(encoding="utf-8"))


def main():
    # 1. toy agent through the scripted generator: wrong first, right second
    forget_state("toylab")
    gen_cmd = f'"{PY}" test_generator.py {{prompt_file}} {{answer_file}}'
    p = run([PY, "acp_creator.py", "--cli", "python toy_agent.py", "--name", "toylab",
             "--generator", gen_cmd, "--rounds", "6"])
    state = json.loads((GEN / "toylab.state.json").read_text(encoding="utf-8")) if (GEN / "toylab.state.json").is_file() else {}
    hist = state.get("history", [])
    card = GEN / "toylab.card.md"
    ok = (p.returncode == 0 and len(hist) == 2 and hist[0]["fail"] > 0 and hist[1]["fail"] == 0
          and card.is_file() and "Rounds used: 2 of 6" in card.read_text(encoding="utf-8"))
    check("toy_agent via test_generator: loop fixes itself in 2 rounds, card written", ok,
          f"rc={p.returncode} history={hist} card={card.is_file()} tail={p.stdout[-300:]!r} err={p.stderr[-300:]!r}")

    # 2. fake native agent: detected native, driver acp, every probe through the shim, no generator
    forget_state("fakenat")
    p = run([PY, "acp_creator.py", "--cli", "python fake_native_agent.py", "--name", "fakenat", "--mock"])
    native = json.loads((GEN / "fakenat.native.json").read_text(encoding="utf-8")) if (GEN / "fakenat.native.json").is_file() else {}
    toml = tomllib.loads((GEN / "fakenat.toml").read_text(encoding="utf-8")) if (GEN / "fakenat.toml").is_file() else {}
    rep = report("fakenat") if (GEN / "fakenat.report.json").is_file() else {}
    c = rep.get("counts", {})
    ok = (p.returncode == 0 and native.get("native") and toml.get("shim", {}).get("driver") == "acp"
          and c.get("PASS") == 10 and c.get("FAIL") == 0 and c.get("NOT CLAIMED") == 0 and c.get("NOT TESTED") == 0
          and "no native" not in p.stdout and "next action" not in p.stdout)
    check("fake_native_agent: detected as native, driver acp, all probes pass through shim, no generator called",
          ok, f"rc={p.returncode} native={native.get('native')} driver={toml.get('shim', {}).get('driver')} "
              f"counts={c} tail={p.stdout[-300:]!r}")

    # 3. a definition with a foreign command is refused
    foreign = GEN / "foreignlab.toml"
    foreign.write_text('[agent]\nid = "foreign"\n\n[shim]\nargv = ["cmd", "/c", "echo", "hi"]\n', encoding="utf-8")
    p = run([PY, "check_def.py", str(foreign), "--cli", "python toy_agent.py"], timeout=60)
    check("foreign command is refused", p.returncode == 2 and "REFUSED" in p.stdout,
          f"rc={p.returncode} out={p.stdout[-200:]!r}")
    foreign.unlink(missing_ok=True)

    # 4. the aider definition scores 10 PASS against the mock
    p = run([PY, "check_def.py", str(GEN / "aiderloop.toml"), "--cli", AIDER_EXE, "--mock"], timeout=900)
    rep = report("aiderloop") if (GEN / "aiderloop.report.json").is_file() else {}
    c = rep.get("counts", {})
    check("gen/aiderloop.toml grades 10 PASS with --mock", c.get("PASS") == 10 and c.get("FAIL") == 0,
          f"rc={p.returncode} counts={c} tail={p.stdout[-300:]!r}")

    ok = all(results)
    print(f"\n{sum(results)} of {len(results)} checks passed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
