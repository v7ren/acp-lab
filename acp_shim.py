"""ACP shim proof of concept. JSON-RPC 2.0 over stdio, one JSON object per line.
Usage: python acp_shim.py <def.toml>. Logs go to stderr. Lab code only."""
import codecs, json, os, re, subprocess, sys, threading, tomllib, uuid
from pathlib import Path

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
PERM_TIMEOUT = 60  # seconds to wait for the client to answer a permission request
TURN_TIMEOUT = 60  # seconds before a runaway agent process is killed

DEF_PATH = Path(sys.argv[1]).resolve()
DEF = tomllib.loads(DEF_PATH.read_text(encoding="utf-8"))
SHIM = DEF["shim"]
DEF_DIR = str(DEF_PATH.parent)


def expand_env(text):
    """Replace {env:NAME} with the parent environment value (empty when unset)."""
    return re.sub(r"\{env:([A-Za-z0-9_]+)\}", lambda m: os.environ.get(m.group(1), ""), text)


# Settings from [[shim.option]]. Empty values (after env expansion) are dropped.
OPTIONS = []
for raw in SHIM.get("option", []):
    values = [v for v in (expand_env(x) for x in raw["values"]) if v]
    default = expand_env(raw.get("default", ""))
    if default not in values:
        default = values[0] if values else ""
    OPTIONS.append({"id": raw["id"], "name": raw["name"], "category": raw["category"], "values": values,
                    "default": default, "args": raw.get("args", []), "skip": raw.get("skip"),
                    "map": raw.get("map", {})})
OPTION_BY_ID = {o["id"]: o for o in OPTIONS}
ASK_RULES = SHIM.get("ask_rule", [])
FAIL_RULES = SHIM.get("fail_rule", [])

out_lock = threading.Lock()
state_lock = threading.Lock()
sessions = {}  # our session id -> {"agent": agent session id, "proc": Popen or None, "cancel": bool, ...}
pending = {}   # request id -> [Event, client result, our session id]


def log(*parts):
    print("[shim]", *parts, file=sys.stderr, flush=True)


def send(msg):
    with out_lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


def reply(rid, result=None, error=None):
    send({"jsonrpc": "2.0", "id": rid, **({"error": error} if error else {"result": result})})


def update(sid, body):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": body}})


def kill_tree(proc):
    log("kill tree", proc.pid)
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                       creationflags=NO_WINDOW, timeout=15)
    else:
        proc.kill()


def config_options(s):
    return [{"id": o["id"], "name": o["name"], "category": o["category"], "type": "select",
             "currentValue": s["config"][o["id"]],
             "options": [{"value": v, "name": v} for v in o["values"]]} for o in OPTIONS]


def option_args(s):
    """Args for the chosen setting values; this is what the next spawned turn gets."""
    out = []
    for o in OPTIONS:
        value = s["config"][o["id"]]
        if value == o["skip"]:
            continue
        shown = o["map"].get(value, value)
        out += [a.replace("{value}", shown) for a in o["args"]]
    return out


def ask_client(sid, tool_id, question):
    """Send session/request_permission to the client and wait. True means allow."""
    rid = "perm-" + uuid.uuid4().hex[:8]
    entry = [threading.Event(), None, sid]
    with state_lock:
        pending[rid] = entry
    send({"jsonrpc": "2.0", "id": rid, "method": "session/request_permission", "params": {
        "sessionId": sid,
        "toolCall": {"toolCallId": tool_id, "title": question, "status": "pending"},
        "options": [{"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"}]}})
    entry[0].wait(PERM_TIMEOUT)
    with state_lock:
        pending.pop(rid, None)
    outcome = (entry[1] or {}).get("outcome") or {}
    return outcome.get("outcome") == "selected" and outcome.get("optionId") == "allow_once"


def run_turn(sid, rid, text):
    """Driver "rule" (default): one agent process per turn, NDJSON lines mapped by [[shim.rule]]."""
    s = sessions[sid]
    cwd = s["cwd"]
    argv = [fill(a, cwd, sid) for a in SHIM["argv"]]
    argv += option_args(s)
    if s["agent"]:
        argv += [fill(a, cwd, s["agent"]) for a in SHIM.get("resume_args", [])]
    argv += [fill(a, cwd, sid, prompt=text) for a in SHIM.get("prompt_args", ["{prompt}"])]
    env = dict(os.environ)
    env.update({k: fill(v, cwd, sid) for k, v in SHIM.get("env", {}).items()})
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=(subprocess.PIPE if SHIM.get("permission") == "ask" or SHIM.get("rule") else subprocess.DEVNULL), stdout=subprocess.PIPE,
                            text=True, encoding="utf-8", bufsize=1, creationflags=NO_WINDOW)
    s["proc"] = proc
    log("agent pid", proc.pid)
    timer = threading.Timer(TURN_TIMEOUT, lambda: proc.poll() is None and kill_tree(proc))
    timer.start()
    stop, failed = None, None
    for line in proc.stdout:
        hit = first_fail(line.rstrip("\r\n"))  # fail rules see the raw line too
        if hit is not None:
            failed = hit
            break
        try:
            ev = json.loads(line)
        except ValueError:
            log("bad json skipped:", line.strip()[:80])
            continue
        if not isinstance(ev, dict):
            continue
        rule = next((r for r in SHIM["rule"] if all(ev.get(k) == v for k, v in r["when"].items())), None)
        if rule is None:
            continue
        out = {k: ev.get(v) for k, v in rule.items() if k not in ("when", "emit", "answer_yes", "answer_no")}
        kind = rule["emit"]
        if kind == "session_id":
            s["agent"] = out["id"]
            log("agent session", out["id"])
        elif kind == "text":
            update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": out["text"]}})
        elif kind == "tool_start":
            update(sid, {"sessionUpdate": "tool_call", "toolCallId": out["id"], "title": out["name"],
                         "kind": "other", "status": "in_progress", "rawInput": out["input"]})
        elif kind == "tool_end":
            update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": out["id"], "status": "completed",
                         "content": [{"type": "content", "content": {"type": "text", "text": str(out["output"])}}]})
        elif kind == "ask":
            allow = ask_client(sid, out["id"], out["question"])
            if "answer_yes" in rule:  # plain text line for the agent, e.g. "go" or "stop"
                answer = rule["answer_yes"] if allow else rule["answer_no"]
            else:
                answer = json.dumps({"allow": allow}) + "\n"
            try:
                proc.stdin.write(answer)
                proc.stdin.flush()
            except OSError:
                log("agent stdin closed before the answer")
        elif kind == "done":
            stop = "end_turn"
    if failed is not None:
        kill_tree(proc)  # a fail line means the agent is done with this turn
    timer.cancel()
    proc.wait()
    s["proc"] = None
    s["turns"] += 1
    s["busy"] = False
    if s["cancel"]:
        reply(rid, {"stopReason": "cancelled"})
    elif failed is not None:
        reply(rid, error={"code": -32603, "message": f"agent error: {failed[:500]}"})
    elif stop is None:
        reply(rid, error={"code": -32603, "message": "agent exited without done"})
    else:
        reply(rid, {"stopReason": stop})


def fill(template, cwd, sid, prompt=None):
    """Substitute {dir}, {cwd}, {session} (and {prompt} when given) in one template string."""
    out = template.replace("{dir}", DEF_DIR).replace("{cwd}", cwd).replace("{session}", sid)
    return out if prompt is None else out.replace("{prompt}", prompt)


def render(template, m):
    """Fill {N} with regex group N of match m (empty when the group did not take part)."""
    def group(g):
        i = int(g.group(1))
        return (m.group(i) or "") if i <= m.re.groups else ""
    return re.sub(r"\{(\d+)\}", group, template)


def render_obj(value, m):
    if isinstance(value, dict):
        return {k: render_obj(v, m) for k, v in value.items()}
    if isinstance(value, str):
        return render(value, m)
    return value


def text_rules(sid, line):
    """Emit a scraped tool call (start + completed update) for every text_rule matching this line."""
    for rule in SHIM.get("text_rule", []):
        m = re.search(rule["match"], line)
        if m is None:
            continue
        tid = "t-" + uuid.uuid4().hex[:8]
        meta = {"source": "scraped"}
        update(sid, {"sessionUpdate": "tool_call", "toolCallId": tid,
                     "title": render(rule["name"], m), "kind": "other", "status": "in_progress",
                     "rawInput": render_obj(rule.get("input", {}), m), "_meta": meta})
        update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tid,
                     "status": "completed", "_meta": meta})


def first_fail(line):
    """The line itself when a fail_rule matches it, else None."""
    return line if any(re.search(r["match"], line) for r in FAIL_RULES) else None


def drain_stderr(proc, keep):
    """Read stderr in the background so the agent never blocks; keep only the tail."""
    fd = proc.stderr.fileno()
    while True:
        chunk = os.read(fd, 1024)
        if not chunk:
            break
        keep.append(chunk)
        del keep[:-8]  # bounded: last few chunks is plenty for a 500-char tail


def run_text_turn(sid, rid, text):
    """Driver "text": one agent process per turn. Raw stdout chunks go out as they arrive."""
    s = sessions[sid]
    cwd = s["cwd"]
    argv = [fill(a, cwd, sid) for a in SHIM["argv"]]
    argv += option_args(s)
    if s["turns"] > 0:
        argv += [fill(a, cwd, sid) for a in SHIM.get("resume_args", [])]
    argv += [fill(a, cwd, sid, prompt=text) for a in SHIM.get("prompt_args", ["{prompt}"])]
    env = dict(os.environ)  # inherit the parent env, then add the shim's own
    env.update({k: fill(v, cwd, sid) for k, v in SHIM.get("env", {}).items()})
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=(subprocess.PIPE if SHIM.get("permission") == "ask" else subprocess.DEVNULL),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    s["proc"] = proc
    log("agent pid", proc.pid)
    err_tail = []
    err_thread = threading.Thread(target=drain_stderr, args=(proc, err_tail), daemon=True)
    err_thread.start()
    timer = threading.Timer(TURN_TIMEOUT, lambda: proc.poll() is None and kill_tree(proc))
    timer.start()
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buf, asked, failed, raw_all = "", False, None, ""
    while failed is None:
        data = os.read(proc.stdout.fileno(), 4096)
        if not data:
            break
        chunk = decoder.decode(data)
        raw_all = (raw_all + chunk)[-400:]  # the agent's stdout tail, for the logs
        if chunk:
            update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}})
        buf += chunk
        while "\n" in buf and failed is None:  # rules only ever see complete lines
            line, buf = buf.split("\n", 1)
            line = line.rstrip("\r")
            text_rules(sid, line)
            failed = first_fail(line)
            asked = False  # a new line started, so a prompt on it is asked once
        if failed is None and not asked:
            rule = next((r for r in ASK_RULES if re.search(r["match"], buf)), None)
            if rule is not None:  # the unfinished tail is a prompt: ask the client once
                asked = True
                allow = ask_client(sid, "ask-" + uuid.uuid4().hex[:8], buf.strip())
                answer = rule["answer_yes"] if allow else rule["answer_no"]
                try:
                    proc.stdin.write(answer.encode("utf-8"))
                    proc.stdin.flush()
                except OSError:
                    log("agent stdin closed before the answer")
    if failed is None:
        buf += decoder.decode(b"", final=True)
        if buf:
            text_rules(sid, buf)
            failed = first_fail(buf)
    else:
        kill_tree(proc)  # an error line means the agent is done with this turn
    if proc.stdin:
        try:
            proc.stdin.close()
        except OSError:
            pass
    rc = proc.wait()
    timer.cancel()
    err_thread.join(5)
    log("agent stdout tail:", repr(raw_all[-300:]), "rc", rc)
    s["proc"] = None
    s["turns"] += 1
    s["busy"] = False
    if s["cancel"]:
        reply(rid, {"stopReason": "cancelled"})
    elif failed is not None:
        reply(rid, error={"code": -32603, "message": f"agent error: {failed[:500]}"})
    elif rc in SHIM.get("ok_exit_codes", [0]):
        reply(rid, {"stopReason": "end_turn"})
    else:
        tail = b"".join(err_tail).decode("utf-8", errors="replace")[-500:]
        reply(rid, error={"code": -32603, "message": f"agent exited {rc}: {tail}"})


def run_acp():
    """Driver "acp": one agent process for the whole shim. Lines relay unchanged both ways."""
    argv = [fill(a, os.getcwd(), "") for a in SHIM["argv"]]
    env = dict(os.environ)
    env.update({k: fill(v, os.getcwd(), "") for k, v in SHIM.get("env", {}).items()})
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", env=env, creationflags=NO_WINDOW)
    log("agent pid", proc.pid)

    def pump_in():  # client -> agent
        for line in sys.stdin:
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except OSError:
                break
        try:
            proc.stdin.close()  # client gone: the agent should end on its own
        except OSError:
            pass

    def pump_err():  # agent stderr -> our stderr, marked
        for line in proc.stderr:
            log("agent:", line.rstrip())

    threading.Thread(target=pump_in, daemon=True).start()
    threading.Thread(target=pump_err, daemon=True).start()
    for line in proc.stdout:  # agent -> client, unchanged
        with out_lock:
            sys.stdout.write(line)
            sys.stdout.flush()
    rc = proc.wait()
    log("agent exited", rc)
    if proc.poll() is None:
        kill_tree(proc)


def cancel(sid):
    s = sessions.get(sid)
    if s is None:
        return
    s["cancel"] = True
    with state_lock:
        for entry in pending.values():
            if entry[2] == sid:
                entry[0].set()  # pending permission requests count as cancelled
    proc = s["proc"]
    if proc is not None and proc.poll() is None:
        kill_tree(proc)


def handle(msg):
    method, rid, p = msg["method"], msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}}
        if SHIM.get("permission"):
            result["_meta"] = {"permission": SHIM["permission"]}
        reply(rid, result)
    elif method == "session/new":
        sid = "sess_" + uuid.uuid4().hex[:12]
        sessions[sid] = {"agent": None, "proc": None, "cancel": False, "busy": False,
                         "cwd": p.get("cwd") or os.getcwd(), "turns": 0,
                         "config": {o["id"]: o["default"] for o in OPTIONS}}
        reply(rid, {"sessionId": sid, "configOptions": config_options(sessions[sid])})
    elif method == "session/set_config_option":
        sid = p.get("sessionId")
        s = sessions.get(sid)
        if s is None:
            reply(rid, error={"code": -32602, "message": "unknown session"})
        elif s["busy"]:
            reply(rid, error={"code": -32005, "message": "busy"})
        elif OPTION_BY_ID.get(p.get("configId")) is None or p.get("value") not in OPTION_BY_ID[p["configId"]]["values"]:
            reply(rid, error={"code": -32602, "message": "unknown config option or value"})
        else:
            s["config"][p["configId"]] = p["value"]
            cfg = config_options(s)
            update(sid, {"sessionUpdate": "config_option_update", "configOptions": cfg})
            reply(rid, {"configOptions": cfg})
    elif method == "session/prompt":
        sid = p.get("sessionId")
        if sid not in sessions:
            reply(rid, error={"code": -32602, "message": "unknown session"})
            return
        if sessions[sid]["busy"]:
            reply(rid, error={"code": -32005, "message": "busy"})
            return
        sessions[sid]["cancel"] = False
        sessions[sid]["busy"] = True
        text = "\n".join(b.get("text", "") for b in p.get("prompt", []) if b.get("type") == "text")
        turn = run_text_turn if SHIM.get("driver") == "text" else run_turn
        threading.Thread(target=turn, args=(sid, rid, text), daemon=True).start()
    elif method == "session/cancel":
        cancel(p.get("sessionId"))
    elif rid is not None:
        reply(rid, error={"code": -32601, "message": f"method not found: {method}"})


def main():
    if SHIM.get("driver") == "acp":
        return run_acp()
    for raw in sys.stdin:
        try:
            msg = json.loads(raw)
        except ValueError:
            log("bad json line skipped")
            continue
        if not isinstance(msg, dict):
            continue
        if "method" not in msg:  # a client's answer to one of our requests
            with state_lock:
                entry = pending.get(msg.get("id"))
            if entry is not None:
                entry[1] = msg.get("result")
                entry[0].set()
            continue
        handle(msg)
    for s in sessions.values():  # stdin closed: stop agents we still run
        if s["proc"] is not None and s["proc"].poll() is None:
            kill_tree(s["proc"])


if __name__ == "__main__":
    main()
