"""acp_creator.py: one command that makes an ACP front for any CLI agent. Lab only.

Usage:
  python acp_creator.py --cli "<command>" --name x [--help-arg "sub --help"]...
                        [--generator "<cmd using {prompt_file} {answer_file}>"] [--step] [--rounds 6] [--mock]

1. Detect native ACP: help text that mentions ACP -> try `<cli> acp`, `<cli> --acp`,
   `<cli> --experimental-acp` (only the ones the help hints at). Each runs in an isolated home folder
   with API key variables removed. Only `initialize` is sent, then the process tree is killed by PID.
   Native -> gen/x.toml with driver "acp".
2. Not native: up to --rounds rounds. gen_def.py writes the prompt (with the last failures), the
   generator command writes gen/x.toml, check_def.py grades it. Stop when nothing FAILs. The round with
   the most PASS rows is kept as gen/x.toml. --step does one round per call (the caller is the generator).
3. gen/x.card.md: the report card and the command an ACP client runs.

Every definition must start with the given CLI command; check_def refuses anything else.
"""
import sys as _s; _s.stdout.reconfigure(encoding="utf-8", errors="replace")
import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEN = HERE / "gen"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
NATIVE_WAIT = 15  # seconds for the initialize reply
ACP_WORD = re.compile(r"(?<![\w-])acp(?![\w-])|agent client protocol", re.I)
API_VARS = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.I)
ISO_VARS = ["HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"]
EXTRAS = [
    ("loadSession", "resume a session after a restart"),
    ("promptCapabilities.image", "image prompt blocks"),
    ("sessionCapabilities", "list and fork sessions"),
    ("mcpCapabilities", "MCP servers passed in by the client"),
]

sys.path.insert(0, str(HERE))
import check_def  # noqa: E402  (refusal rules live there, one copy)
from gen_def import resolve_cli, run_help  # noqa: E402


def log(*parts):
    print("[creator]", *parts, flush=True)


def kill_tree(pid):
    """Stop one process tree this run started, by PID only."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=NO_WINDOW, timeout=15)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def abs_tokens(tokens):
    return [os.path.abspath(t) if os.path.exists(t) else t for t in tokens]


def isolated_env(name, idx):
    """A fresh empty home folder for one probe, and the parent env without key variables."""
    folder = GEN / f"work-{name}" / f"iso-{idx}"
    folder.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not API_VARS.search(k)}
    for var in ISO_VARS:
        env[var] = str(folder)
    return env, folder


def _pump(stream, sink):
    for line in stream:
        sink(line.rstrip("\r\n"))
    sink(None)


def probe_native(cli_tokens, name, idx, sub):
    """Start `<cli> <sub>`, send only initialize, read the reply (15 s), kill the tree."""
    argv = abs_tokens(cli_tokens) + sub
    env, folder = isolated_env(name, idx)
    rec = {"candidate": " ".join(cli_tokens + sub), "argv": argv, "handshake": None,
           "result": None, "error": None, "stdout_tail": "", "stderr_tail": ""}
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace", bufsize=1, cwd=str(folder),
                             env=env, creationflags=NO_WINDOW)
    except OSError as e:
        rec["handshake"] = f"could not start: {e}"
        return rec
    q, err, lines = queue.Queue(), [], []
    threading.Thread(target=_pump, args=(p.stdout, q.put), daemon=True).start()
    threading.Thread(target=_pump, args=(p.stderr, err.append), daemon=True).start()
    rec["handshake"] = "timeout"
    try:
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": 1, "clientCapabilities": {}}}) + "\n")
        p.stdin.flush()
        deadline = time.time() + NATIVE_WAIT
        while True:
            left = deadline - time.time()
            if left <= 0:
                break
            try:
                line = q.get(timeout=left)
            except queue.Empty:
                break
            if line is None:
                rec["handshake"] = "exited before replying"
                break
            lines.append(line)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == 1 and ("result" in msg or "error" in msg):
                rec["result"], rec["error"] = msg.get("result"), msg.get("error")
                rec["handshake"] = "ok" if "result" in msg else "error"
                break
    except OSError as e:
        rec["handshake"] = f"stdin closed: {e}"
    finally:
        kill_tree(p.pid)
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            pass
    rec["stdout_tail"] = "\n".join(lines[-12:])
    rec["stderr_tail"] = "\n".join(x for x in err if x)[-800:]
    return rec


def detect(cli_tokens, name, help_texts):
    """Try only the ACP forms the help text hints at. Returns (native record or None, all records)."""
    text = "\n".join(help_texts)
    subs = [["acp"]] if ACP_WORD.search(text) else []
    for flag in ("--acp", "--experimental-acp"):
        if flag in text:
            subs.append([flag])
    records = []
    for i, sub in enumerate(subs, 1):
        rec = probe_native(cli_tokens, name, i, sub)
        records.append(rec)
        if rec["handshake"] == "ok":
            return rec, records
    return None, records


def write_native_toml(name, cli_tokens, native_rec, path):
    argv = native_rec["argv"]
    body = ["[agent]", f'id = "{name}"', f'label = "{name} (native ACP, found by acp_creator)"', "",
            "[shim]", 'driver = "acp"', f"argv = {json.dumps(argv)}", ""]
    path.write_text("\n".join(body), encoding="utf-8")


def grade(name, def_path, cli, mock):
    """Run check_def on the answer and return its report. Unreadable or refused answers get a FAIL row."""
    report_path = GEN / f"{name}.report.json"
    report_path.unlink(missing_ok=True)

    def synth(detail):
        rep = {"definition": str(def_path), "cli": cli, "mock": mock, "driver": "", "init": {},
               "counts": {"PASS": 0, "FAIL": 1, "NOT CLAIMED": 0, "NOT TESTED": 0},
               "probes": [{"name": "definition", "status": "FAIL", "detail": detail, "output_tail": ""}]}
        report_path.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        return rep

    if not def_path.is_file():
        return synth("no answer: the generator did not write the definition file")
    try:
        with open(def_path, "rb") as f:
            defn = tomllib.load(f)
    except (tomllib.TOMLDecodeError, OSError) as e:
        return synth(f"not valid TOML: {e}")
    why = check_def.argv_refusal(defn, def_path, cli) or check_def.real_refusal(defn, mock)
    if why:
        return synth(f"refused: {why}")
    cmd = [sys.executable, str(HERE / "check_def.py"), str(def_path), "--cli", cli] + (["--mock"] if mock else [])
    subprocess.run(cmd, cwd=str(HERE), creationflags=NO_WINDOW)  # prints its own scorecard
    if not report_path.is_file():
        return synth("check_def wrote no report")
    return json.loads(report_path.read_text(encoding="utf-8"))


def counts_of(rep):
    c = rep.get("counts", {})
    return c.get("PASS", 0), c.get("FAIL", 0)


# ---- rounds ----
def state_path(name):
    return GEN / f"{name}.state.json"


def load_state(name):
    p = state_path(name)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def save_state(st):
    state_path(st["name"]).write_text(json.dumps(st, indent=2), encoding="utf-8")


def fresh_state(args):
    """Forget older rounds of this name (the answer file gen/x.toml itself is never deleted here)."""
    for p in list(GEN.glob(f"{args.name}.round*")) + [GEN / f"{args.name}.report.json"]:
        p.unlink(missing_ok=True)
    return {"name": args.name, "cli": args.cli, "mock": args.mock, "rounds": args.rounds, "mode": "",
            "phase": "fresh", "round": 0, "best_round": None, "best_pass": None, "history": []}


def next_command(args):
    parts = [f'python acp_creator.py --cli "{args.cli}" --name {args.name} --step --rounds {args.rounds}']
    if args.mock:
        parts.append("--mock")
    for h in args.help_args or []:
        parts.append(f'--help-arg "{h}"')
    return " ".join(parts)


def make_prompt(args, st):
    st["round"] += 1
    cmd = [sys.executable, str(HERE / "gen_def.py"), "--cli", args.cli, "--name", args.name]
    for h in args.help_args or []:
        cmd += ["--help-arg", h]
    report = GEN / f"{args.name}.report.json"
    if st["round"] > 1 and report.is_file():
        cmd += ["--feedback", str(report)]
    subprocess.run(cmd, cwd=str(HERE), creationflags=NO_WINDOW, check=True)
    st["phase"] = "need_toml"
    save_state(st)
    log(f"round {st['round']}: prompt at {GEN / (args.name + '.prompt.md')}")


def run_generator(args, st):
    prompt = GEN / f"{args.name}.prompt.md"
    answer = GEN / f"{args.name}.toml"
    cmd = args.generator.replace("{prompt_file}", f'"{prompt}"').replace("{answer_file}", f'"{answer}"')
    log(f"round {st['round']}: generator: {cmd}")
    rc = subprocess.run(cmd, shell=True, cwd=str(HERE), creationflags=NO_WINDOW).returncode
    log(f"round {st['round']}: generator exit code {rc}")


def grade_round(args, st):
    n = st["round"]
    answer = GEN / f"{args.name}.toml"
    rep = grade(args.name, answer, args.cli, args.mock)
    p, f = counts_of(rep)
    if answer.is_file():
        shutil.move(str(answer), str(GEN / f"{args.name}.round{n}.toml"))
    (GEN / f"{args.name}.round{n}.report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    st["history"].append({"round": n, "pass": p, "fail": f})
    if st["best_pass"] is None or p > st["best_pass"]:
        st["best_round"], st["best_pass"] = n, p
    if f == 0:
        log(f"round {n}: PASS {p}, FAIL 0. Done.")
        st["phase"] = "done"
    elif n >= args.rounds:
        log(f"round {n}: PASS {p}, FAIL {f}. No rounds left, keeping the best round ({st['best_round']}).")
        st["phase"] = "done"
    else:
        log(f"round {n}: PASS {p}, FAIL {f}. Next round needs a new answer.")
        st["phase"] = "between"
    save_state(st)
    if st["phase"] == "done":
        finalize(args, st)


def finalize(args, st):
    name = args.name
    best = st["best_round"]
    if best is not None and st["mode"] == "shim" and (GEN / f"{name}.round{best}.toml").is_file():
        shutil.copyfile(GEN / f"{name}.round{best}.toml", GEN / f"{name}.toml")
        shutil.copyfile(GEN / f"{name}.round{best}.report.json", GEN / f"{name}.report.json")
    report = json.loads((GEN / f"{name}.report.json").read_text(encoding="utf-8"))
    write_card(args, st, report)
    save_state(st)
    log(f"card: {GEN / (name + '.card.md')}")


# ---- card ----
def cap_status(row, scraped_tool, scraped_perm):
    s = row["status"]
    if s == "PASS":
        if scraped_tool and row["name"] == "tool_call":
            return "SCRAPED"
        if scraped_perm and row["name"].startswith("permission"):
            return "SCRAPED"
        return "REAL"
    return s


def missing_extras(init):
    caps = (init or {}).get("agentCapabilities") or {}
    checks = {"loadSession": caps.get("loadSession"),
              "promptCapabilities.image": (caps.get("promptCapabilities") or {}).get("image"),
              "sessionCapabilities": caps.get("sessionCapabilities"),
              "mcpCapabilities": caps.get("mcpCapabilities")}
    return [(name, what) for name, what in EXTRAS if not checks[name]]


def write_card(args, st, report):
    name = args.name
    toml_path = GEN / f"{name}.toml"
    defn = tomllib.loads(toml_path.read_text(encoding="utf-8")) if toml_path.is_file() else {}
    shim = defn.get("shim", {})
    native = st["mode"] == "native"
    scraped_tool = bool(shim.get("text_rule")) and not any(r.get("emit") == "tool_start" for r in shim.get("rule", []))
    scraped_perm = bool(shim.get("ask_rule"))
    counts = report.get("counts", {})
    rows = report.get("probes", [])
    lines = [f"# {name}: ACP card", "",
             f"- Source CLI: `{args.cli}`",
             f"- Mode: " + ("**native ACP**. The CLI speaks ACP itself; the shim only relays it."
                          if native else f"**shim**, driver `{shim.get('driver', 'rule')}`. The shim translates the CLI's output."),
             f"- Rounds used: {st['round']} of {st['rounds']}" + ("" if native else f" (kept round {st['best_round']})"),
             f"- Definition: `gen/{name}.toml`",
             f"- Checked: {'with the mock' if report.get('mock') else 'no mock'}"
             + ("" if report.get("full_run", True) else ", handshake only (real agent, needs login)"),
             f"- Totals: PASS {counts.get('PASS', 0)}, FAIL {counts.get('FAIL', 0)}, "
             f"NOT CLAIMED {counts.get('NOT CLAIMED', 0)}, NOT TESTED {counts.get('NOT TESTED', 0)}", "",
             "## Capabilities", "", "| Capability | Status | Note |", "|---|---|---|"]
    for row in rows:
        note = (row.get("detail") or "").replace("|", "/")[:150]
        lines.append(f"| {row['name']} | {cap_status(row, scraped_tool, scraped_perm)} | {note} |")
    extras = missing_extras(report.get("init"))
    lines += ["", "## Adapter-style extras missing", ""]
    lines += [f"- `{n}`: {what}" for n, what in extras] or ["- none"]
    shim_path = HERE / "acp_shim.py"
    lines += ["", "## How to use", "",
              "ACP client command (one agent process per shim, the shim relays lines unchanged for native agents):",
              "", "    python \"" + str(shim_path) + "\" \"" + str(toml_path) + "\"", ""]
    if native:
        lines += [f"The CLI's own ACP server: `{args.cli} acp` (or the flag the native record names).", ""]
    if st.get("history"):
        lines += ["## Rounds", ""] + [f"- round {h['round']}: PASS {h['pass']}, FAIL {h['fail']}" for h in st["history"]] + [""]
    (GEN / f"{name}.card.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="make an ACP front for any CLI agent (lab only)")
    ap.add_argument("--cli", required=True, help="the CLI command, for example 'python toy_agent.py'")
    ap.add_argument("--name", required=True, help="letters, digits, - or _")
    ap.add_argument("--help-arg", action="append", dest="help_args", default=None,
                    help="help command arguments, repeatable; default --help")
    ap.add_argument("--generator", help="command for one round; {prompt_file} and {answer_file} are replaced")
    ap.add_argument("--step", action="store_true", help="one round per call, then print the next action")
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--mock", action="store_true", help="grade with the local mock (see check_def.py)")
    args = ap.parse_args()
    args.cli = resolve_cli(args.cli)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.name):
        sys.exit("--name must be letters, digits, - or _")
    cli_tokens = args.cli.split()
    if not cli_tokens:
        sys.exit("--cli is empty")
    os.chdir(HERE)
    GEN.mkdir(exist_ok=True)
    try:
        st = load_state(args.name)
        if st is not None and st.get("phase") == "done":
            log(f"{args.name} is already done: {GEN / (args.name + '.card.md')}. Delete {state_path(args.name)} to start over.")
            return 0
        if st is None:  # first call: detect native ACP
            st = fresh_state(args)
            help_texts = [run_help(args.cli, h) for h in (args.help_args or ["--help"])]
            help_texts.append(run_help(args.cli, "acp --help"))  # some agents hide the subcommand
            native, records = detect(cli_tokens, args.name, help_texts)
            (GEN / f"{args.name}.native.json").write_text(json.dumps(
                {"cli": args.cli, "native": native and native["candidate"], "candidates": records}, indent=2),
                encoding="utf-8")
            if native:
                log(f"native ACP found: {native['candidate']}")
                toml_path = GEN / f"{args.name}.toml"
                write_native_toml(args.name, cli_tokens, native, toml_path)
                st["mode"], st["phase"] = "native", "done"
                report = grade(args.name, toml_path, args.cli, args.mock)
                write_card(args, st, report)
                save_state(st)
                log(f"card: {GEN / (args.name + '.card.md')}")
                return 0 if counts_of(report)[1] == 0 else 1
            log("no native ACP found; using the shim path")
            st["mode"] = "shim"
            save_state(st)

        toml_path = GEN / f"{args.name}.toml"
        if args.step:
            if st["phase"] == "need_toml" and toml_path.is_file() or (st["round"] == 0 and toml_path.is_file()):
                if st["round"] == 0:
                    st["round"] = 1  # a definition is already there: grade it as round 1
                grade_round(args, st)
                if st["phase"] == "between":
                    make_prompt(args, st)
                    log(f"next action: write {toml_path} from {GEN / (args.name + '.prompt.md')}, "
                        f"then run: {next_command(args)}")
                return 0
            if st["phase"] == "need_toml":
                log(f"waiting for round {st['round']}: write {toml_path} from "
                    f"{GEN / (args.name + '.prompt.md')}, then run: {next_command(args)}")
                return 0
            make_prompt(args, st)
            log(f"next action: write {toml_path} from {GEN / (args.name + '.prompt.md')}, "
                f"then run: {next_command(args)}")
            return 0

        if not args.generator:
            log("no --generator given: use --generator, or --step to act as the generator yourself")
            return 2
        while st["phase"] != "done":
            make_prompt(args, st)
            run_generator(args, st)
            grade_round(args, st)
        report = json.loads((GEN / f"{args.name}.report.json").read_text(encoding="utf-8"))
        return 0 if counts_of(report)[1] == 0 else 1
    finally:
        shutil.rmtree(GEN / f"work-{args.name}", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
