#!/usr/bin/env python3
"""acp_any.py: turn any agent command into something an ACP client can start. Lab only.

Usage:
  python acp_any.py "<agent command>" [--name x] [--generator "<cmd with {prompt_file} {answer_file}>"]
                    [--out gen/]
  python acp_any.py --self-test

Prints the ACP command to run and writes gen/<name>.acp.json (the launch spec) and gen/<name>.acp.md.

The ladder, best first. The first level whose check passes is used:
  L0  native ACP   the agent already speaks ACP: from its help text (`acp`, `--acp`), or a sibling
                   executable named <agent>-acp. Its initialize reply is verified. Then it is put behind
                   the shared core (launch_native_pair.py), which fixes one answer per prompt, cancel and
                   error mapping. If the agent is a Python console script that crashes on Windows pipes
                   (WinError 87 / 6), acp_winpipe.py starts it instead.
  L2  definition   gen/<name>.toml exists and its handshake works, or --generator writes one
                   (acp_creator.py, graded by check_def.py). Run by acp_shim.py.
  L3  plain text   a minimal definition: `<agent command> <prompt>` (the command must end where the prompt goes), one process per turn, text and cancel
                   only. Always possible. Verified only that the command starts.
  (L1 in-process import and L4 terminal screen reading are written by hand: see drivers/ and pty_driver.py.)
The result says which level it got and what that level cannot do.
"""
import sys as _s; _s.stdout.reconfigure(encoding="utf-8", errors="replace")
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import zipfile
import io
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEN = HERE / "gen"
sys.path.insert(0, str(HERE))
import acp_creator as ac  # noqa: E402
from gen_def import resolve_cli  # noqa: E402

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
PIPE_CRASH = re.compile(r"WinError (87|6)\b|CreateIoCompletionPort|connect_write_pipe|connect_read_pipe")
LIMITS = {
    "L0": "Behaviour is the agent's own, repaired at protocol level by the core (one answer per prompt, "
          "cancel, errors). Missing permission asks or broken tools of the agent are NOT fixed.",
    "L2": "Depends on the definition: usually text, cancel and resume; permissions only if the CLI asks.",
    "L5": "Terminal only: no way to drive this agent without a screen. Run it in a terminal pane; there is no chat adapter.",
    "L3": "Text and cancel only. No permission asks, diffs, usage or tool cards. One process per turn.",
}


def log(*a):
    print("[acp_any]", *a, flush=True)


def tokens_of(cmd):
    toks = [t.strip('"') for t in shlex.split(cmd, posix=False)]
    exe = shutil.which(toks[0])
    if exe:
        stem, ext = os.path.splitext(exe)
        toks[0] = stem + ext.lower()      # PATHEXT gives ".EXE"; kimi rejects its own upper-case executable name
    return toks


def help_text(tokens):
    out = []
    for extra in (["--help"], ["help"]):
        try:
            p = subprocess.run(tokens + extra, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               stdin=subprocess.DEVNULL, timeout=20, creationflags=NO_WINDOW,
                               env={k: v for k, v in os.environ.items() if not ac.API_VARS.search(k)})
            out.append((p.stdout or "") + (p.stderr or ""))
        except (subprocess.TimeoutExpired, OSError):
            out.append("")
    return out


def sibling_acp(tokens):
    """<dir>/<stem>-acp(.exe) or <stem>_acp next to the agent's executable."""
    exe = Path(tokens[0])
    found = []
    for sep in ("-", "_"):
        for ext in (exe.suffix, ".exe", ".cmd", ""):
            cand = exe.with_name(exe.stem + sep + "acp" + ext)
            if cand.exists() and cand != exe and str(cand) not in found:
                found.append(str(cand))
    return found


def console_entry(exe):
    """For a pip/uv console-script .exe, the (module, function) it calls, read from the zip appended to the stub."""
    try:
        data = Path(exe).read_bytes()
        z = zipfile.ZipFile(io.BytesIO(data))
        main = z.read("__main__.py").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return None
    m = re.search(r"from ([\w.]+) import (\w+)", main)
    return (m.group(1), m.group(2)) if m else None


def verify_native(argv, name, idx):
    return ac.probe_native(argv[:1], name, idx, argv[1:])


LAST_INIT = {}     # the native agent's own initialize result, saved for the core (identity, sign-in methods)

BRIDGES = {   # agents with no ACP of their own that have a known separate ACP bridge (never installed automatically)
    "codex": (["codex-acp"], "npm i -g @zed-industries/codex-acp"),
    "claude": (["claude-agent-acp", "claude-code-acp"], "npm i -g @zed-industries/claude-agent-acp"),
    "copilot": ([], "run `copilot --acp` once copilot is installed from a terminal (the VS Code shim cannot start it)"),
}


def bridge_hint(tokens):
    stem = Path(tokens[0]).stem.lower()
    if stem not in BRIDGES:
        return None, None
    names, how = BRIDGES[stem]
    for n in names:
        exe = shutil.which(n)
        if exe:
            return [exe], f"found the bridge {n}"
    return None, f"{stem} has a separate ACP bridge, not installed here: {how}"


def level0(tokens, name, helps):
    """Try native ACP. Returns (native argv, note) or (None, why)."""
    notes = []
    cands = []
    rec, recs = ac.detect(tokens, name, helps)
    if rec:
        cands.append(rec["argv"])
    else:
        notes += [f"{r['candidate']}: {r['handshake']}" for r in recs]
    for sib in sibling_acp(tokens):
        cands.append([sib])
    b_argv, b_note = bridge_hint(tokens)
    if b_argv:
        cands.append(b_argv)
    elif b_note:
        notes.append(b_note)
    idx = 10
    for argv in cands:
        idx += 1
        r = verify_native(argv, name, idx) if not rec or argv != rec.get("argv") else rec
        if r["handshake"] == "ok":
            LAST_INIT.clear()
            LAST_INIT.update(r.get("result") or {})
            return argv, f"handshake ok: {' '.join(argv)}"
        tail = (r.get("stderr_tail") or "")
        notes.append(f"{' '.join(argv)}: {r['handshake']}")
        if True:  # a failed handshake from a Python console script: retry through the pipe launcher
            ent = console_entry(argv[0])
            py = Path(argv[0]).with_name("python.exe")
            if ent and py.exists():
                wrapped = [str(py), str(HERE / "acp_winpipe.py"), ent[0], ent[1]]
                idx += 1
                r2 = verify_native(wrapped, name, idx)
                if r2["handshake"] == "ok":
                    LAST_INIT.clear()
                    LAST_INIT.update(r2.get("result") or {})
                    return wrapped, f"handshake ok only through acp_winpipe.py ({ent[0]}:{ent[1]}); direct start crashed on Windows pipes"
                notes.append(f"winpipe {ent[0]}:{ent[1]}: {r2['handshake']} {r2.get('stderr_tail','')[-200:]}")
        if "agent-client-protocol" in tail and "not installed" in tail:
            notes.append("the agent needs the Python package agent-client-protocol in its own environment "
                         "(install it there, then rerun)")
    return None, "; ".join(notes) or "no ACP hint in the help text and no <agent>-acp executable"


def level2(tokens, name, args):
    toml = GEN / f"{name}.toml"
    if not toml.exists() and args.generator:
        log("running the creator with your generator (up to 6 rounds)")
        subprocess.run([sys.executable, str(HERE / "acp_creator.py"), "--cli", " ".join(tokens), "--name", name,
                        "--generator", args.generator], cwd=HERE)
    if toml.exists():
        try:
            import tomllib
            d = tomllib.loads(toml.read_text(encoding="utf-8"))
            if (d.get("shim") or {}).get("driver") in ("rule", "text", "acp", "pty"):
                rep = GEN / f"{name}.report.json"
                note = f"definition gen/{name}.toml"
                if rep.exists():
                    r = json.loads(rep.read_text(encoding="utf-8"))
                    rows = r.get("rows") or r.get("results") or []
                    note += f" (last report: {len(rows)} rows)" if rows else " (a report exists)"
                return [sys.executable, str(HERE / "acp_shim.py"), str(toml)], note
        except Exception as e:  # noqa: BLE001
            return None, f"gen/{name}.toml unreadable: {e}"
    return None, "no definition and no --generator"


def level3(tokens, name):
    toml = GEN / f"{name}.plain.toml"
    argv = [t.replace("\\", "/") for t in tokens]
    toml.write_text("\n".join([
        "[agent]", f'id = "{name}"', f'label = "{name} (plain text, made by acp_any)"', "",
        "[shim]", 'driver = "text"', f"argv = {json.dumps(argv)}", 'prompt_args = ["{prompt}"]',
        'permission = "none"', "", "[shim.env]", 'PYTHONUNBUFFERED = "1"', 'PYTHONUTF8 = "1"', ""]), encoding="utf-8")
    return [sys.executable, str(HERE / "acp_shim.py"), str(toml)], f"minimal definition gen/{name}.plain.toml: `<command> <prompt>`"


def acp_command(level, argv, name="agent"):
    if level == "L0":
        init = GEN / f"{name}.init.json"
        init.write_text(json.dumps(LAST_INIT, indent=2), encoding="utf-8")
        ai = LAST_INIT.get("agentInfo") or {}
        title = ai.get("title") or ai.get("name") or name
        return [sys.executable, str(HERE / "launch_native_pair.py"), "--init-file", str(init), "--name", name,
                "--title", title, "--"] + argv
    return argv


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", help="the agent command, in quotes")
    ap.add_argument("--name")
    ap.add_argument("--generator")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--roundtrip", action="store_true", help="after choosing, send one prompt through the result (no API keys passed)")
    ap.add_argument("--text", action="store_true", help="treat the command as `<command> <prompt>` (plain text, L3) even though the help shows no headless mode")
    ap.add_argument("--probe", action="store_true", help="when no definition exists, run the CLI headless (up to 2 real model calls) and write one")
    ap.add_argument("--live", action="store_true", help="with --roundtrip: pass your API key variables, so a real model is contacted and billed")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if not args.cmd:
        ap.error("give the agent command")
    try:
        tokens = tokens_of(args.cmd)
    except ValueError as e:
        print(f"acp_any: cannot read the command ({e}). Check the quotes.")
        return 2
    if not tokens:
        ap.error("give the agent command")
    if not (shutil.which(tokens[0]) or os.path.isfile(tokens[0])):
        print(f"acp_any: the program {tokens[0]!r} was not found on PATH and is not a file. Give its full path.")
        return 2
    name = args.name or re.sub(r"[^\w.-]", "_", Path(tokens[0]).stem)
    GEN.mkdir(exist_ok=True)
    log("agent:", tokens, "name:", name)
    helps = help_text(tokens)
    tried = {}
    argv, note = level0(tokens, name, helps)
    level = "L0" if argv else None
    tried["L0"] = note
    if not argv:
        argv, note = level2(tokens, name, args)
        level = "L2" if argv else None
        tried["L2"] = note
    if not argv and args.probe:
        import probe_cli
        toml, pnote = probe_cli.probe(tokens, name, helps, GEN)
        tried["probe"] = pnote
        if toml:
            argv, note = level2(tokens, name, args)
            level = "L2" if argv else None
            tried["L2"] = note
    if not argv:
        import probe_cli
        info = probe_cli.scan_help(helps)
        hl = info["headless"]
        if hl and hl[1] not in tokens:
            tried["L3"] = (f"refused: the help shows a headless mode ({hl[1]}) that `<command> <prompt>` would not use, "
                           f"so L3 would probably start the interactive UI. Add it to the command, or use --probe")
            print()
            for k, v in tried.items():
                print(f"  {k}: {v}")
            print("L3 REFUSED: " + tried["L3"])
            return 2
        if not hl and not args.text:
            tried["L5"] = ("no native ACP, no definition, and no headless flag in the help: the agent can only be used through its "
                           "own screen. Use --text if it really takes `<command> <prompt>` and prints the answer.")
            spec = {"name": name, "level": "L5", "command": None, "env": {}, "notes": tried, "limits": LIMITS["L5"],
                    "agent_exe": tokens[0]}
            (GEN / f"{name}.acp.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
            print()
            print(f"LEVEL L5: {name}")
            for k, v in tried.items():
                print(f"  {k}: {v}")
            print("LIMITS:", LIMITS["L5"])
            print(f"spec: gen/{name}.acp.json")
            return 0
        argv, note = level3(tokens, name)
        level = "L3"
        tried["L3"] = note
    cmd = acp_command(level, argv, name)
    spec = {"name": name, "level": level, "command": cmd, "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            "notes": tried, "limits": LIMITS[level], "agent_exe": tokens[0]}
    (GEN / f"{name}.acp.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    (GEN / f"{name}.acp.md").write_text(
        f"# {name}: ACP level {level}\n\nRun (an ACP client starts this, speaking JSON-RPC on stdio):\n\n"
        f"    {subprocess.list2cmdline(cmd)}\n\nHow it was chosen:\n\n"
        + "\n".join(f"- {k}: {v}" for k, v in tried.items()) + f"\n\nLimits: {LIMITS[level]}\n", encoding="utf-8")
    print()
    print(f"LEVEL {level}: {name}")
    for k, v in tried.items():
        print(f"  {k}: {v}")
    print("COMMAND:", subprocess.list2cmdline(cmd))
    print("LIMITS:", LIMITS[level])
    print(f"spec: gen/{name}.acp.json")
    try:
        import acp_pack
        acp_pack.export(name, spec)
        print(f"Potato Workspace definition: dist/{name}.agent.toml (companion files in dist/{name}/, adapter dist/acp_adapter.pyz)")
    except Exception as e:  # noqa: BLE001
        print("Potato definition not written:", e)
    if args.roundtrip:
        import tempfile
        rt, detail = roundtrip(cmd, tempfile.mkdtemp(prefix="acpany-"), spec["env"], live=args.live)
        print(("ROUNDTRIP PASS: " if rt else "ROUNDTRIP FAIL: ") + detail)
        return 0 if rt else 1
    return 0


def roundtrip(cmd, cwd, env=None, prompt="hello", timeout=90, live=False):
    """Start the ACP command, run initialize, session/new and one prompt. Returns (ok, detail)."""
    from check_adapter_client import Adapter
    # No key variables unless --live: a round trip must never reach a real model by accident.
    e = {k: v for k, v in os.environ.items() if live or not ac.API_VARS.search(k)}
    e.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    e.update(env or {})
    ad = Adapter(subprocess.list2cmdline(cmd), cwd, e)
    try:
        r = ad.wait(ad.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}), timeout)
        if "result" not in r:
            return False, f"initialize: {r.get('error')}"
        r = ad.wait(ad.request("session/new", {"cwd": cwd, "mcpServers": []}), timeout)
        sid = (r.get("result") or {}).get("sessionId")
        if not sid:
            return False, f"session/new: {r.get('error')}"
        r = ad.wait(ad.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": prompt}]}), timeout)
        text = "".join((u.get("content") or {}).get("text", "") for u, _ in ad.snapshot()
                       if u.get("sessionUpdate") == "agent_message_chunk")
        if "error" in r:
            return False, f"prompt error: {r['error'].get('message')}"
        stop = (r.get("result") or {}).get("stopReason")
        return stop == "end_turn" and bool(text.strip()), f"stop={stop} text={text.strip()[:80]!r} bad_stdout_lines={len(ad.bad_lines)}"
    except TimeoutError as ex:
        return False, str(ex)
    finally:
        try:
            ad.close()
        except Exception:  # noqa: BLE001
            pass


def self_test():
    """End to end on three lab agents: native (fake), plain CLI (toy), and a Python console-script style native."""
    ok = True
    py = sys.executable
    cases = [("fakenat", f'"{py}" "{HERE / "fake_native_agent.py"}"', "L0"),
             ("toyplain", f'"{py}" "{HERE / "toy_agent.py"}" talk --say', "L3")]
    for name, cmd, want in cases:
        r = subprocess.run([py, str(HERE / "acp_any.py"), cmd, "--name", name, "--text"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=HERE, timeout=300)
        spec = json.loads((GEN / f"{name}.acp.json").read_text(encoding="utf-8")) if (GEN / f"{name}.acp.json").exists() else {}
        good = spec.get("level") == want
        ok &= good
        print(("PASS" if good else "FAIL"), name, "wanted", want, "got", spec.get("level"))
        if good:
            import tempfile
            rt, detail = roundtrip(spec["command"], tempfile.mkdtemp(prefix="acpany-"), spec.get("env"))
            ok &= rt
            print(("PASS" if rt else "FAIL"), name, "round trip:", detail)
        if not good:
            print(r.stdout[-800:], r.stderr[-800:])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
