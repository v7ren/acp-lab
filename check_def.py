"""check_def.py: run a shim definition through conformance probes, as an ACP client. Lab only.

Usage: python check_def.py <def.toml> --cli "<command>" [--mock]

  --cli    the CLI command. The definition's shim.argv must start with it, or the run is refused.
  --mock   start the local OpenAI mock (run_aider_lab.start_mock) and set its env. Needed for aider.
           gen/<name>.mock.toml, if present, may set file_reply: the fake model's reply for the file probe.
           Without --mock only toy_agent.py and driver "acp" definitions run. No real model is ever contacted.

driver "acp" with a real agent: only the handshake runs (initialize), the rest is NOT TESTED (needs login).
driver "acp" with fake_native_agent.py and --mock: every probe runs through the shim.

Each probe prints PASS, FAIL, NOT CLAIMED or NOT TESTED. Writes gen/<def name>.report.json.
Exit 0 only if no FAIL. The turns run in a fresh work folder gen/work-<name>, removed afterwards.
"""
import sys as _s; _s.stdout.reconfigure(encoding="utf-8", errors="replace")
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from collections import deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHIM = HERE / "acp_shim.py"
GEN = HERE / "gen"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
TURN_WAIT = 60
TEXT_PROMPT = "Reply with exactly one word: pineapple"
RESUME_PROMPT = "What word did you just reply with? One word."
TOOL_PROMPT = "Create hello.txt containing the single word hi"
COUNT_PROMPT = "Count from 1 to 300, one number per line"
FAIL_PROMPT = "401 test"  # the mock answers 401; toy_agent answers with an oops line; the fake native errors
LOGIN_PROBES = ["text", "resume", "tool_call", "option", "permission allow", "permission deny", "cancel", "failure"]


# ---- safety: refuse before anything runs ----
def norm(tok):
    if "/" in tok or "\\" in tok or os.path.exists(tok):
        tok = os.path.abspath(tok)  # a path, relative to the cwd or not
    return os.path.normcase(os.path.normpath(tok))


def argv_refusal(defn, def_path, cli):
    """Refuse unless the definition's argv starts with the given CLI command."""
    cli_toks = cli.split()
    if not cli_toks:
        return "no --cli command given"
    argv = [a.replace("{dir}", str(def_path.parent)) for a in defn.get("shim", {}).get("argv", [])]
    if not argv:
        return "the definition has no shim.argv"
    if len(argv) < len(cli_toks) or any(norm(a) != norm(c) for a, c in zip(argv, cli_toks)):
        return f"argv starts with {argv[:len(cli_toks)]}, not with the --cli command {cli_toks}"
    return None


def real_refusal(defn, mock):
    shim = defn.get("shim", {})
    joined = " ".join(shim.get("argv", []))
    if mock or shim.get("driver") == "acp" or "toy_agent.py" in joined or "tui_agent.py" in joined:
        return None
    return "without --mock only toy_agent.py and driver acp definitions run here; real models are never used"


# ---- ACP client over the shim's pipes ----
class Client:
    def __init__(self, def_path, cwd, env):
        self.p = subprocess.Popen([sys.executable, str(SHIM), str(def_path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  encoding="utf-8", bufsize=1, cwd=cwd, env=env, creationflags=NO_WINDOW)
        self.cv = threading.Condition()
        self.wlock = threading.Lock()
        self.responses, self.updates, self.perms, self.err = {}, [], [], []
        self.raw = deque(maxlen=60)  # every line the shim sent us, JSON or not
        self.answer = "allow_once"  # optionId for permission requests; None answers "cancelled"
        self.next_id = 0
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _send(self, obj):
        with self.wlock:
            self.p.stdin.write(json.dumps(obj) + "\n")
            self.p.stdin.flush()

    def _read_out(self):
        for line in self.p.stdout:
            with self.cv:
                self.raw.append(line.rstrip("\r\n"))
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            with self.cv:
                if msg.get("method") == "session/update":
                    self.updates.append(msg["params"]["update"])
                elif msg.get("method") == "session/request_permission":
                    self.perms.append(msg["params"])
                    outcome = {"outcome": "cancelled"} if self.answer is None else \
                        {"outcome": "selected", "optionId": self.answer}
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})
                elif "id" in msg and "method" not in msg:
                    self.responses[msg["id"]] = msg
                self.cv.notify_all()

    def _read_err(self):
        for line in self.p.stderr:
            with self.cv:
                self.err.append(line.rstrip())

    def request(self, method, params):
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        return self.next_id

    def notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def wait(self, rid, timeout):
        with self.cv:
            if not self.cv.wait_for(lambda: rid in self.responses, timeout):
                raise TimeoutError(f"no reply to request {rid} within {timeout}s")
            return self.responses.pop(rid)

    def wait_chunk(self, timeout):
        with self.cv:
            return self.cv.wait_for(lambda: any(u.get("sessionUpdate") == "agent_message_chunk"
                                                for u in self.updates), timeout)

    def reset(self):
        with self.cv:
            self.updates = []

    def snapshot(self):
        with self.cv:
            return list(self.updates)

    def raw_lines(self):
        with self.cv:
            return list(self.raw)

    def agent_pid(self, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            with self.cv:
                hits = [ln for ln in self.err if ln.startswith("[shim] agent pid ")]
            if hits:
                return int(hits[-1].rsplit(" ", 1)[1])
            time.sleep(0.05)
        raise TimeoutError("shim never logged an agent pid")

    def pid_logs(self):
        """Every 'agent pid' line the shim logged: one line per agent process started."""
        with self.cv:
            return [ln for ln in self.err if ln.startswith("[shim] agent pid ")]

    def stdout_tail(self):
        return "\n".join(self.raw_lines()[-8:])

    def stderr_tail(self):
        with self.cv:
            return "\n".join(self.err[-8:])

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(5)
        except Exception:
            self.p.kill()


def turn(cl, sid, text):
    """One prompt. Returns stop reason, JSON-RPC error, the agent text and the updates."""
    cl.reset()
    rid = cl.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})
    try:
        resp = cl.wait(rid, TURN_WAIT)
    except TimeoutError as e:
        hint = timeout_hint(cl)
        cl.notify("session/cancel", {"sessionId": sid})  # stuck turn: stop it so later probes can run
        text_out = "".join(u["content"]["text"] for u in cl.snapshot()
                           if u.get("sessionUpdate") == "agent_message_chunk")
        try:
            cl.wait(rid, 15)
        except TimeoutError:
            pass
        return {"stop": None, "error": {"message": f"{e}. HINT: {hint}"}, "text": text_out, "updates": []}
    ups = cl.snapshot()
    text_out = "".join(u["content"]["text"] for u in ups if u.get("sessionUpdate") == "agent_message_chunk")
    return {"stop": (resp.get("result") or {}).get("stopReason"), "error": resp.get("error"),
            "text": text_out, "updates": ups}


def timeout_hint(cl):
    """Say what a silent or stuck agent most likely does, from its output so far."""
    ups = cl.snapshot()
    raw = cl.raw_lines()
    if not ups and not raw:
        return ("no output at all: the agent may buffer its output (PYTHONUNBUFFERED, a pipe), "
                "or wait for stdin (a question, a login, a prompt nobody answers)")
    chunks = "".join(u.get("content", {}).get("text", "") for u in ups if u.get("sessionUpdate") == "agent_message_chunk")
    source = chunks if chunks.strip() else "\n".join(raw)
    last = next((ln for ln in reversed(source.splitlines()) if ln.strip()), "").strip()
    if last.endswith("?") or re.search(r"\(y/n\)|\[y/n\]|\(Y\)es/\(N\)o", last, re.I):
        return f"the last line looks like a question, so the agent may wait for an answer: {last[-120:]!r}"
    return f"output stopped after {last[-120:]!r}"


def child_pids(pid):
    if sys.platform != "win32":
        return []
    ps = subprocess.run(["powershell", "-NoProfile", "-Command",
                         "Get-CimInstance Win32_Process | ForEach-Object { $_.ProcessId.ToString() + ',' + $_.ParentProcessId.ToString() }"],
                        capture_output=True, text=True, creationflags=NO_WINDOW, timeout=60).stdout
    kids = {}
    for ln in ps.splitlines():
        a, _, b = ln.strip().partition(",")
        if a.isdigit() and b.isdigit():
            kids.setdefault(int(b), []).append(int(a))
    found, stack = [], [pid]
    while stack:
        for c in kids.get(stack.pop(), []):
            found.append(c)
            stack.append(c)
    return found


def pid_alive(pid):
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                             creationflags=NO_WINDOW, timeout=15).stdout
        return str(pid) in out.split()
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill_ours(pid):
    """Stop one PID this run started, with its tree. By PID only, never by image name."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=NO_WINDOW, timeout=15)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


class Report:
    """Rows for the scorecard. FAIL rows carry the agent's stdout tail and the stderr tail."""

    def __init__(self):
        self.rows, self.cl = [], None

    def add(self, probe, status, detail, tail=""):
        if status == "FAIL" and self.cl is not None:
            tail = (tail or "")[-600:] + "\n--- agent stdout (last lines as received) ---\n" \
                + self.cl.stdout_tail() + "\n--- shim and agent stderr ---\n" + self.cl.stderr_tail()
        self.rows.append({"name": probe, "status": status, "detail": detail, "output_tail": tail[-1500:]})
        print(f"{status:<12} {probe}  [{detail}]")

    def check(self, probe, ok, detail, t=None):
        self.add(probe, "PASS" if ok else "FAIL", detail, (t or {}).get("text", ""))

    def not_claimed(self, probe, why):
        self.add(probe, "NOT CLAIMED", why)

    def not_tested(self, probe, why):
        self.add(probe, "NOT TESTED", why)


def run_full(cl, rep, shim, work, meta_perm, is_acp):
    """Every probe, against a live session."""
    sres = cl.wait(cl.request("session/new", {"cwd": str(work), "mcpServers": []}), 30)
    sid = sres["result"]["sessionId"]
    cfg = {o["id"]: o for o in sres["result"].get("configOptions", [])}
    hello = work / "hello.txt"

    t = turn(cl, sid, TEXT_PROMPT)
    rep.check("text", "pineapple" in t["text"].lower() and t["stop"] == "end_turn",
              f"stop={t['stop']} err={t['error']}", t)

    is_pty = shim.get("driver") == "pty"
    if "resume_args" not in shim and not is_acp and not is_pty:
        rep.not_claimed("resume", "no resume_args in the definition")
    else:
        pids_before = cl.pid_logs()
        t = turn(cl, sid, RESUME_PROMPT)
        same = cl.pid_logs() == pids_before  # pty: the same process must answer, no new agent pid
        ok = "pineapple" in t["text"].lower() and t["stop"] == "end_turn" and (same or not is_pty)
        rep.check("resume", ok, f"stop={t['stop']} err={t['error']} same_process={same} text={t['text'][:60]!r}", t)

    claims_tool = is_acp or bool(shim.get("text_rule")) or any(r.get("emit") == "tool_start" for r in shim.get("rule", []))
    if not claims_tool:
        rep.not_claimed("tool_call", "no tool rule or text_rule in the definition")
    else:
        cl.answer = "allow_once"
        cl.perms = []
        t = turn(cl, sid, TOOL_PROMPT)
        body = hello.read_text(encoding="utf-8").strip() if hello.is_file() else None
        calls = [u for u in t["updates"] if u.get("sessionUpdate") == "tool_call"]
        rep.check("tool_call", body == "hi" and bool(calls),
                  f"content={body!r} tool_calls={len(calls)} stop={t['stop']}", t)
        hello.unlink(missing_ok=True)

    option_ids = list(cfg) if is_acp else [o["id"] for o in shim.get("option", [])]
    if not option_ids:
        rep.not_claimed("option", "no [[shim.option]] in the definition")
    for oid in option_ids:
        values = [x["value"] for x in cfg.get(oid, {}).get("options", [])]
        if not values:
            rep.not_claimed(f"option {oid}", "no values after env expansion")
            continue
        failed = []
        for v in values:
            r = cl.wait(cl.request("session/set_config_option",
                                   {"sessionId": sid, "configId": oid, "value": v}), 30)
            t = turn(cl, sid, TEXT_PROMPT) if "result" in r else {"stop": None, "error": r.get("error")}
            if "result" not in r or t["stop"] != "end_turn":
                failed.append(f"{v}: set={r.get('error') or 'ok'} stop={t['stop']} err={t['error']}")
        cur = cfg.get(oid, {}).get("currentValue")
        if cur is not None:
            cl.wait(cl.request("session/set_config_option",
                               {"sessionId": sid, "configId": oid, "value": cur}), 30)
        rep.check(f"option {oid}", not failed, f"values={values} " + ("; ".join(failed) or "every turn ended"))

    if meta_perm != "ask":
        rep.not_claimed("permission allow", f"permission is {meta_perm!r}, not 'ask'")
        rep.not_claimed("permission deny", f"permission is {meta_perm!r}, not 'ask'")
    else:
        hello.unlink(missing_ok=True)
        cl.perms, cl.answer = [], "allow_once"
        t = turn(cl, sid, TOOL_PROMPT)
        body = hello.read_text(encoding="utf-8").strip() if hello.is_file() else None
        rep.check("permission allow", body == "hi" and len(cl.perms) == 1,
                  f"content={body!r} asked={len(cl.perms)}", t)
        hello.unlink(missing_ok=True)
        cl.perms, cl.answer = [], "reject_once"
        t = turn(cl, sid, TOOL_PROMPT)
        rep.check("permission deny", not hello.exists() and len(cl.perms) == 1,
                  f"file exists={hello.exists()} asked={len(cl.perms)}", t)
        cl.answer = "allow_once"

    cancel_probe(cl, rep, sid, is_acp, is_pty)

    if not shim.get("fail_rule") and not is_acp:
        rep.not_claimed("failure", "no fail_rule in the definition")
    else:
        t = turn(cl, sid, FAIL_PROMPT)
        # a dead pty session also returns an error: that is not the fail rule firing, so it does not count
        gone = "agent gone" in str((t["error"] or {}).get("message", ""))
        rep.check("failure", t["stop"] is None and bool(t["error"]) and not gone,
                  f"stop={t['stop']} error={(t['error'] or {}).get('message', '')[:120]!r}", t)


def cancel_probe(cl, rep, sid, is_acp, is_pty=False):
    cl.reset()
    rid = cl.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": COUNT_PROMPT}]})
    cl.wait_chunk(10)  # cancel after the first output, or after 10 s if there is none
    if is_acp:  # one ACP server per shim: it must stop the turn, the process stays up
        cl.notify("session/cancel", {"sessionId": sid})
        resp = cl.wait(rid, 30)
        stop = (resp.get("result") or {}).get("stopReason")
        rep.check("cancel", stop == "cancelled", f"stop={stop} err={resp.get('error')} (agent kept, one per shim)")
        return
    tracked = []
    try:
        pid = cl.agent_pid()
        tracked = [pid] + child_pids(pid)
    except TimeoutError as e:
        rep.add("cancel", "FAIL", repr(e))
    cl.notify("session/cancel", {"sessionId": sid})
    resp = cl.wait(rid, 30)
    stop = (resp.get("result") or {}).get("stopReason")
    try:
        if tracked or stop is not None:
            start = time.time()
            while time.time() - start < 5 and any(pid_alive(p) for p in tracked):
                time.sleep(0.2)
            left = [p for p in tracked if pid_alive(p)]
            if is_pty and stop == "cancelled":  # interrupt: prompt back (agent kept) or tree killed in 5 s
                how = "prompt back, agent kept" if left else "no prompt in 5 s: tree killed, session dead"
                rep.check("cancel", True, f"stop=cancelled pids={tracked} alive={left} ({how})")
                tracked = []  # the pty agent stays for the next probes; the shim stops it at the end
            elif stop == "cancelled" and not left:
                rep.check("cancel", True, f"stop=cancelled pids={tracked} all gone")
            else:
                rep.check("cancel", False, f"stop={stop} err={resp.get('error')} pids={tracked} alive={left}")
    finally:
        for p in tracked:
            if pid_alive(p):
                kill_ours(p)


def load_mock_file_reply(name):
    path = GEN / f"{name}.mock.toml"
    if not path.is_file():
        return None
    return tomllib.loads(path.read_text(encoding="utf-8")).get("file_reply")


def main():
    ap = argparse.ArgumentParser(description="conformance probes for a shim definition (lab only)")
    ap.add_argument("def_path")
    ap.add_argument("--cli", required=True, help="the CLI command the definition must start with")
    ap.add_argument("--mock", action="store_true", help="start the OpenAI mock and set its env")
    args = ap.parse_args()

    def_path = Path(args.def_path).resolve()
    with open(def_path, "rb") as f:
        defn = tomllib.load(f)
    shim = defn.get("shim", {})
    name = def_path.stem
    why = argv_refusal(defn, def_path, args.cli) or real_refusal(defn, args.mock)
    if why:
        print(f"REFUSED: {why}")
        return 2

    is_acp = shim.get("driver") == "acp"
    full = not is_acp or (args.mock and "fake_native_agent.py" in " ".join(shim.get("argv", [])))
    work = GEN / f"work-{name}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    env = dict(os.environ)
    env.pop("OPENROUTER_API_KEY", None)
    env.pop("TERM", None)
    server = None
    if args.mock:
        from run_aider_lab import start_mock  # the same mock the aider lab uses
        file_reply = load_mock_file_reply(name)
        server, base = start_mock(file_reply)
        env.update(OPENAI_API_BASE=base, OPENAI_BASE_URL=base, OPENAI_API_KEY="lab-dummy-key",
                   AIDER_MODEL="openai/mock", AIDER_MODEL_2="openai/mock-b")
        print(f"mode: mock ({base})" + (" file_reply from gen/%s.mock.toml" % name if file_reply else ""))
    else:
        print("mode: no mock (toy_agent and acp handshake only)")
    if is_acp and not full:
        print("mode: real ACP agent, handshake only; the rest needs login")

    rep = Report()
    meta_perm, init_result, cl = None, {}, None
    try:
        cl = Client(def_path, str(work), env)
        rep.cl = cl
        init = cl.wait(cl.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}), 30)
        init_result = init.get("result") or {}
        meta_perm = (init_result.get("_meta") or {}).get("permission")
        if is_acp:  # native agents: the handshake is a probe of its own (shim runs keep the 10 probes)
            rep.check("handshake", init_result.get("protocolVersion") == 1 and "error" not in init,
                      f"result={str(init_result)[:160]}")
        if full:
            run_full(cl, rep, shim, work, meta_perm, is_acp)
        else:
            for probe in LOGIN_PROBES:
                rep.not_tested(probe, "real agent: only the handshake ran (needs login)")
    except Exception as e:
        rep.add("lab error", "FAIL", repr(e))
    finally:
        if cl is not None:
            cl.close()
        if server:
            server.shutdown()
        shutil.rmtree(work, ignore_errors=True)

    rows = rep.rows
    counts = {s: sum(1 for r in rows if r["status"] == s)
              for s in ("PASS", "FAIL", "NOT CLAIMED", "NOT TESTED")}
    report = {"definition": str(def_path), "cli": args.cli, "mock": args.mock, "driver": shim.get("driver", "rule"),
              "full_run": full, "permission": meta_perm, "init": init_result, "counts": counts,
              "probes": rows}
    GEN.mkdir(exist_ok=True)
    report_path = GEN / f"{name}.report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n== scorecard: {name} ({args.cli}) ==")
    for r in rows:
        print(f"  {r['status']:<12} {r['name']}")
    print(f"  PASS {counts['PASS']}  FAIL {counts['FAIL']}  NOT CLAIMED {counts['NOT CLAIMED']}  NOT TESTED {counts['NOT TESTED']}")
    print(f"report: {report_path}")
    return 0 if counts["FAIL"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
