"""probe_cli.py: write an L2 definition for an unknown CLI by reading its help and running it headless once. Lab only.

    from probe_cli import probe;  probe(tokens, name, helps, gen_dir)  ->  (toml_path or None, note)

Static part (no model call): find a headless flag and an output-format flag in the help text.
Live part (at most MAX_CALLS real model calls): run `<cmd> <headless> <format> "Reply with exactly: <nonce>"`,
classify the output (JSON lines or text) and infer the shim rules from the sample.
Safety: stdin is closed, the first output is checked for terminal-UI escape codes, every run has timeouts and is
killed by PID tree. Samples are masked before they are saved. No login, logout or config flag is ever used.
The permission flags found in the help are only recorded as comments; nothing is bypassed.
"""
import json
import os
import re
import subprocess
import sys
import time
import uuid

MAX_CALLS = 2
FIRST_BYTE = 30
IDLE = 20
TOTAL = 120
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TUI_ESC = re.compile(rb"\x1b\[\?1049h|\x1b\[\?25l|\x1b\[\d+;\d+H")
HEADLESS = [  # (regex on a help line, how the flag is passed, score)
    (r"^\s*(?:-\w,\s*)?(--print|-p)\b", "flag", 5),
    (r"^\s*(?:-\w,\s*)?--(non-interactive|headless|batch)\b", "flag", 5),
    (r"^\s*(?:-\w,\s*)?(--prompt|-q|--query|--message|-m)\s*[<\[=]", "value", 3),
    (r"^\s*(exec|run|ask)\b", "sub", 3),
]
SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|[A-Za-z0-9+/=_-]{40,}|\"(?:token|api_?key|authorization|cookie)\"\s*:\s*\"[^\"]*\")", re.I)
FAIL_HINT = re.compile(r"not logged in|unauthori[sz]ed|api key|please (?:log|sign) ?in|login required", re.I)


def mask(s):
    return SECRET.sub("<masked>", s)


def kill_tree(proc):
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=NO_WINDOW, timeout=15)
        else:
            proc.kill()
    except Exception:  # noqa: BLE001
        pass


def run_guarded(argv, env=None, cwd=None):
    """Run argv with stdin closed. Returns (output text, reason) where reason is None, 'tui', 'no-output',
    'idle', 'total' or 'exit-nonzero'. The process tree is killed when a guard fires."""
    e = dict(os.environ if env is None else env)
    e.update(TERM="dumb", NO_COLOR="1", CI="1", PYTHONUTF8="1", PAGER="cat")
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=e,
                         cwd=cwd, creationflags=NO_WINDOW)
    chunks, last = [], [time.monotonic()]
    import threading

    def pump():
        while True:
            b = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(4096)
            if not b:
                return
            chunks.append(b)
            last[0] = time.monotonic()
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    t0, reason = time.monotonic(), None
    while p.poll() is None:
        time.sleep(0.1)
        now = time.monotonic()
        head = b"".join(chunks[:3])
        if TUI_ESC.search(head):
            reason = "tui"
        elif not chunks and now - t0 > FIRST_BYTE:
            reason = "no-output"
        elif chunks and now - last[0] > IDLE:
            reason = "idle"
        elif now - t0 > TOTAL:
            reason = "total"
        if reason:
            kill_tree(p)
            break
    t.join(5)
    out = b"".join(chunks).decode("utf-8", "replace")
    if reason is None and p.returncode not in (0, None):
        reason = "exit-nonzero"
    return out, reason


def scan_help(texts):
    """Return {'headless': (kind, flag) or None, 'format': flag-args or None, 'resume': flag or None,
    'permission_flags': [...]} from the help text."""
    text = "\n".join(texts)
    lines = text.splitlines()
    best = None
    for ln in lines:
        if re.search(r"profile|prompt-interactive", ln, re.I) and not re.search(r"--print", ln):
            continue          # codex's "-p, --profile" is not a print flag
        for rx, kind, score in HEADLESS:
            m = re.search(rx, ln)
            if m and re.search(r"non-?interactive|print|pipe|script|exit|headless|prompt|query", ln, re.I):
                score += 1
            if m and (best is None or score > best[0]):
                best = (score, kind, m.group(1))
    fmt, fmt_flag = None, None
    m = re.search(r"(-o|--output-format|--output|--format)\b[^\n]*", text)
    if m:
        fmt_flag = m.group(1)
        vals = re.findall(r"stream-json|jsonl|ndjson|json|text", m.group(0) + " " + text[m.end():m.end() + 200])
        for pref in ("stream-json", "jsonl", "ndjson", "json"):
            if pref in vals:
                fmt = [m.group(1), pref]
                break
    elif re.search(r"^\s*--json\b", text, re.M):
        fmt = ["--json"]
    resume = None
    m = re.search(r"(?:^|\s)(-r|--resume|--session-id|--session)\b[^\n]*", text, re.M)
    if m:
        resume = m.group(1)
    perms = sorted(set(re.findall(r"--(?:permission-mode|allowed-?tools|yolo|dangerously-[\w-]+|approval[\w-]*|sandbox|auto-approve)", text)))
    return {"headless": (best[1], best[2]) if best else None, "format": fmt, "format_flag": fmt_flag, "resume": resume, "permission_flags": perms}


def paths(obj, prefix=""):
    """Every leaf of a JSON value as (dotted path, value)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from paths(v, f"{prefix}{k}.")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from paths(v, f"{prefix}{i}.")
    else:
        yield prefix[:-1], obj


def infer_rules(lines, nonce):
    """From parsed JSON lines, build shim rules. Returns (rules, evidence)."""
    rules, ev = [], {}
    # text: the leaf holding the nonce, on a line whose type is not a result
    text_rule = None
    for o in lines:
        for p, v in paths(o):
            if isinstance(v, str) and nonce in v and text_rule is None and o.get("type") != "result":
                disc = {k: o[k] for k in ("type", "subtype", "event", "kind") if isinstance(o.get(k), str)}
                for q, w in paths(o):
                    if q.endswith(".type") and isinstance(w, str) and q.rsplit(".", 1)[0] == p.rsplit(".", 1)[0]:
                        disc[q] = w
                text_rule = (disc, p)
    # session id: a uuid-like value on a session_id style key, first line having it
    sess = None
    for o in lines:
        for p, v in paths(o):
            if re.fullmatch(r"(?:.*\.)?(session_id|sessionId|conversation_id|thread_id)", p) and isinstance(v, str) and len(v) >= 8:
                disc = {k: o[k] for k in ("type", "subtype") if isinstance(o.get(k), str)}
                sess = (disc, p)
                break
        if sess:
            break
    last = lines[-1] if lines else {}
    done = {k: last[k] for k in ("type",) if isinstance(last.get(k), str)}
    if sess:
        rules.append({"when": sess[0], "emit": "session_id", "id": sess[1]})
    if text_rule:
        rules.append({"when": text_rule[0], "emit": "text", "text": text_rule[1]})
    if done and (not text_rule or done != text_rule[0]):
        rules.append({"when": done, "emit": "done"})
    if text_rule and text_rule[1] == "message.content.0.text":      # Claude-style blocks: add tool rules, unverified
        c = "message.content.0"
        rules.insert(-1 if done else len(rules), {"when": {"type": "assistant", f"{c}.type": "tool_use"}, "emit": "tool_start",
                                                   "id": f"{c}.id", "name": f"{c}.name", "input": f"{c}.input"})
        rules.insert(-1 if done else len(rules), {"when": {"type": "user", f"{c}.type": "tool_result"}, "emit": "tool_end",
                                                   "id": f"{c}.tool_use_id", "output": f"{c}.content"})
    ev.update(text_path=text_rule[1] if text_rule else None, session_path=sess[1] if sess else None,
              done_when=done, tools="unverified")
    return rules, ev


def toml_value(v):
    return json.dumps(v)


def write_toml(path, name, argv, prompt_args, driver, rules, resume_args, notes, fail_pattern, options=()):
    out = ["[agent]", f'id = "{name}"', f'label = "{name} (written by probe_cli)"', "", "[shim]",
           f'driver = "{driver}"', f"argv = {toml_value(argv)}", f"prompt_args = {toml_value(prompt_args)}"]
    if resume_args:
        out.append(f"resume_args = {toml_value(resume_args)}")
    out += ['permission = "none"'] + [f"# {n}" for n in notes] + ["", "[shim.env]", 'PYTHONUTF8 = "1"', ""]
    for r in rules:
        out.append("[[shim.rule]]")
        when = ", ".join(f"{toml_value(k)} = {toml_value(v)}" for k, v in r["when"].items())
        out.append(f"when = {{{when}}}")
        for k, v in r.items():
            if k != "when":
                out.append(f"{k} = {toml_value(v)}")
        out.append("")
    for o in options:
        out += ["[[shim.option]]", f'id = {toml_value(o["id"])}', f'name = {toml_value(o["name"])}',
                f'category = {toml_value(o["category"])}', f'values = {toml_value(o["values"])}',
                f'default = {toml_value(o["default"])}', f'skip = {toml_value(o["skip"])}',
                f'args = {toml_value(o["args"])}', ""]
    if fail_pattern:
        out += ["[[shim.fail_rule]]", f"match = '{fail_pattern}'", ""]
    path.write_text("\n".join(out), encoding="utf-8")


def probe(tokens, name, helps, gen_dir, live=True):
    """Returns (toml path or None, note). live=False stops after the static scan."""
    info = scan_help(helps)
    if not info["headless"]:
        return None, "probe: no headless flag found in the help text (needs L4 or a hand-written definition)"
    kind, flag = info["headless"]
    if kind == "sub":
        base, prompt_args = tokens + [flag], ["{prompt}"]
    else:
        base, prompt_args = tokens + [flag], ["{prompt}"]
    if info["format"]:
        base = base + info["format"]
    import probe_options
    options = probe_options.scan_options(tokens, helps, run_guarded) if live else []
    notes = [f"options: {', '.join(o['id'] + ' (' + str(len(o['values']) - 1) + ')' for o in options) or 'none found'}",
             f"headless: {flag}", f"format: {info['format']}", f"resume flag seen: {info['resume']} (untested)",
             "permission flags in help (none enabled): " + ", ".join(info["permission_flags"] or ["none"])]
    if not live:
        return None, "probe: static scan only: " + "; ".join(notes)
    nonce = "PONG-" + uuid.uuid4().hex[:6].upper()
    attempts = [base]
    if not info["format"] and info["format_flag"]:     # the help names a format flag but not its values: try stream-json
        attempts.insert(0, base + [info["format_flag"], "stream-json"])
    toml, samples, fallback = gen_dir / f"{name}.toml", [], None
    for n, argv in enumerate(attempts[:MAX_CALLS]):
        out, reason = run_guarded(argv + [f"Reply with exactly: {nonce}"])
        samples.append({"argv": argv, "reason": reason, "sample": mask(out)[:4000]})
        (gen_dir / f"{name}.probe.json").write_text(json.dumps({"notes": notes, "tries": samples}, indent=2), encoding="utf-8")
        if reason in ("tui", "no-output", "idle", "total"):
            return None, f"probe: run stopped ({reason}); see gen/{name}.probe.json"
        if FAIL_HINT.search(out) and nonce not in out:
            return None, "probe: the CLI looks signed out; log in yourself and retry"
        if nonce not in out:
            continue
        lines = []
        for ln in out.splitlines():
            try:
                o = json.loads(ln)
                if isinstance(o, dict):
                    lines.append(o)
            except ValueError:
                pass
        nonblank = [l for l in out.splitlines() if l.strip()]
        if nonblank and len(lines) / len(nonblank) >= 0.8:
            rules, ev = infer_rules(lines, nonce)
            if any(r["emit"] == "text" for r in rules) and any(r["emit"] == "done" for r in rules):
                resume_args = ["-r", "{session}"] if info["resume"] in ("-r", "--resume") and ev["session_path"] else []
                write_toml(toml, name, argv, prompt_args, "rule", rules, resume_args, notes,
                           r'^\{"type":"result".*"is_error":true', options)
                return toml, f"probe: wrote gen/{name}.toml (rule driver, text at {ev['text_path']}, tools unverified)"
        elif fallback is None:
            fallback = argv
    if fallback is None and attempts and len(attempts) > 1:
        fallback = base            # the stream-json try failed to show the nonce; plain output already did not either
    if fallback is not None:
        write_toml(toml, name, fallback, prompt_args, "text", [], [], notes, None, options)
        return toml, f"probe: wrote gen/{name}.toml (text driver; no streaming, no tool cards)"
    return None, f"probe: the model's answer never contained the nonce; see gen/{name}.probe.json"
