"""Aider lab runner. Drives acp_shim.py + aider.toml as an ACP client over pipes.
Lab only. Usage:
  python run_aider_lab.py --mock           local mock OpenAI server, no key, no real model
  python run_aider_lab.py [--model M]      asks for an OpenRouter key (getpass), real model
Writes the same output to aider-results.txt. The key value is printed and written as ***.
"""
import argparse, getpass, http.server, json, os, shutil, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
SHIM = os.path.join(HERE, "acp_shim.py")
TOML = os.path.join(HERE, "aider.toml")
WORK = os.path.join(HERE, "aider-work")
RESULTS = os.path.join(HERE, "aider-results.txt")
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
DEFAULT_MODEL = "openrouter/deepseek/deepseek-v4.1-flash-1017"
TURN_WAIT = 60  # seconds per turn

out_lines, results = [], []
SECRET = [None]  # the real key, masked in everything we print or write
REQUESTS = []    # mock only: model and reasoning_effort of each request the mock got


def emit(text):
    if SECRET[0]:
        text = text.replace(SECRET[0], "***")
    print(text, flush=True)
    out_lines.append(text)


def check(name, ok, detail=""):
    emit(f"{'PASS' if ok else 'FAIL'} {name}" + (f"  [{detail}]" if detail else ""))
    results.append(bool(ok))


def skip(name, why):
    emit(f"SKIP {name}  [{why}]")  # not counted: the real model cannot show this


# ---- mock OpenAI chat completions server (streams SSE in small pieces) ----
EDIT_BLOCK = "hello.txt\n<<<<<<< SEARCH\n=======\nhi\n>>>>>>> REPLACE\n"
SHELL_BLOCK = "Here is the command:\n\n```bash\necho marked > marker.txt\n```\n"
FILE_REPLY = [EDIT_BLOCK]  # file probe reply; check_def sets it from gen/<name>.mock.toml


def last_user_text(msgs):
    for m in reversed(msgs):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = "".join(p.get("text", "") for p in c if isinstance(p, dict))
            return c or ""
    return ""


def assistant_text(msgs):
    return " ".join(m["content"] for m in msgs
                    if m.get("role") == "assistant" and isinstance(m.get("content"), str))


def mock_pieces(msgs):
    """Return (pieces, seconds between pieces) chosen from the last user message."""
    low = last_user_text(msgs).lower()
    if "count from 1" in low:
        return [f"{n}\n" for n in range(1, 301)], 0.05
    if "hello.txt" in low and "create" in low:
        return [FILE_REPLY[0][i:i + 10] for i in range(0, len(FILE_REPLY[0]), 10)], 0.05
    if "run marker" in low:
        return [SHELL_BLOCK[i:i + 10] for i in range(0, len(SHELL_BLOCK), 10)], 0.05
    if "what word" in low:  # must find the word in the earlier turns, so history was really sent
        word = "pineapple" if "pineapple" in assistant_text(msgs).lower() else "I do not know"
    elif "pineapple" in low:
        word = "pineapple"
    else:
        word = "ok"
    return [word[i:i + 3] for i in range(0, len(word), 3)], 0.1


class MockHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _sse(self, delta, finish=None):
        obj = {"id": "chatcmpl-lab", "object": "chat.completion.chunk", "created": 0, "model": "mock",
               "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode("utf-8"))
        self.wfile.flush()

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(size) or b"{}")
        REQUESTS.append({"model": body.get("model"), "reasoning_effort": body.get("reasoning_effort")})
        msgs = body.get("messages", [])
        if "401 test" in last_user_text(msgs).lower():
            err = json.dumps({"error": {"message": "Incorrect API key provided: lab-dummy-key",
                                        "type": "invalid_request_error", "code": "invalid_api_key"}}).encode()
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return
        pieces, pause = mock_pieces(msgs)
        try:
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                for i, piece in enumerate(pieces):
                    self._sse({"role": "assistant", "content": piece} if i == 0 else {"content": piece})
                    time.sleep(pause)
                self._sse({}, "stop")
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            else:
                data = json.dumps({"id": "chatcmpl-lab", "object": "chat.completion", "created": 0,
                                   "model": "mock", "choices": [{"index": 0, "finish_reason": "stop",
                                   "message": {"role": "assistant", "content": "".join(pieces)}}]})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data.encode("utf-8"))
        except OSError:
            pass  # client went away (cancel test)


def start_mock(file_reply=None):
    if file_reply is not None:
        FILE_REPLY[0] = file_reply
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"


# ---- ACP client over the shim's pipes ----
class Client:
    def __init__(self, env):
        self.p = subprocess.Popen([sys.executable, SHIM, TOML], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  encoding="utf-8", bufsize=1, cwd=HERE, env=env, creationflags=NO_WINDOW)
        self.cv = threading.Condition()
        self.wlock = threading.Lock()
        self.responses, self.err, self.updates, self.times, self.perms = {}, [], [], [], []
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
            msg = json.loads(line)
            with self.cv:
                if msg.get("method") == "session/update":
                    self.updates.append(msg["params"]["update"])
                    self.times.append(time.monotonic())
                elif msg.get("method") == "session/request_permission":
                    self.perms.append(msg["params"])
                    answer = {"outcome": "cancelled"} if self.answer is None else \
                        {"outcome": "selected", "optionId": self.answer}
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": answer}})
                elif "id" in msg and "method" not in msg:
                    self.responses[msg["id"]] = msg
                self.cv.notify_all()

    def _read_err(self):
        for line in self.p.stderr:
            with self.cv:
                self.err.append(line.strip())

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

    def wait_first_chunk(self, timeout):
        with self.cv:
            return self.cv.wait_for(lambda: any(u.get("sessionUpdate") == "agent_message_chunk"
                                                for u in self.updates), timeout)

    def reset(self):
        with self.cv:
            self.updates, self.times = [], []

    def clear_perms(self):
        with self.cv:
            self.perms = []

    def snapshot(self):
        with self.cv:
            return list(self.updates), list(self.times)

    def agent_pid(self, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            with self.cv:
                hits = [l for l in self.err if l.startswith("[shim] agent pid ")]
            if hits:
                return int(hits[-1].rsplit(" ", 1)[1])
            time.sleep(0.05)
        raise TimeoutError("shim never logged an agent pid")

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(5)
        except Exception:
            self.p.kill()


def run_turn(cl, sid, text):
    cl.reset()
    t0 = time.monotonic()
    rid = cl.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})
    resp = cl.wait(rid, TURN_WAIT)
    ups, times = cl.snapshot()
    chunk_t = [t for u, t in zip(ups, times) if u.get("sessionUpdate") == "agent_message_chunk"]
    return {"stop": (resp.get("result") or {}).get("stopReason"), "error": resp.get("error"),
            "text": "".join(u["content"]["text"] for u in ups if u.get("sessionUpdate") == "agent_message_chunk"),
            "chunks": len(chunk_t), "span": (chunk_t[-1] - chunk_t[0]) if len(chunk_t) > 1 else 0.0,
            "total": time.monotonic() - t0, "updates": ups}


def safe_turn(cl, sid, text):
    try:
        return run_turn(cl, sid, text)
    except Exception as e:  # a timeout or closed pipe is a FAIL for that turn, not a crash
        return {"stop": None, "error": repr(e), "text": "", "chunks": 0, "span": 0.0, "total": 0.0, "updates": []}


def set_option(cl, sid, config_id, value):
    return cl.wait(cl.request("session/set_config_option",
                              {"sessionId": sid, "configId": config_id, "value": value}), 15)


def err_code(resp):
    return (resp.get("error") or {}).get("code")


def child_pids(pid):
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
    """Stop one PID this run started (the agent or its child), tree-wise, by PID only."""
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                   creationflags=NO_WINDOW, timeout=15)


def remove(path):
    if os.path.exists(path):
        os.remove(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--model", default=None)
    args = ap.parse_args()

    env = dict(os.environ)
    env.pop("OPENROUTER_API_KEY", None)
    env.pop("TERM", None)  # Git Bash TERM makes aider print a prompt_toolkit warning into the reply
    server = None
    if args.mock:
        server, base = start_mock()
        env.update(OPENAI_API_BASE=base, OPENAI_API_KEY="lab-dummy-key", AIDER_MODEL="openai/mock",
                   AIDER_MODEL_2="openai/mock-b")
        emit(f"mode: mock ({base})")
    else:
        key = getpass.getpass("OpenRouter key: ").strip()
        SECRET[0] = key or None
        print(f"Key read: {len(key)} characters, starts with sk-or-: {key.startswith('sk-or-')}")
        if not key.startswith("sk-or-"):
            sys.exit("This is not an OpenRouter key. They start with sk-or-. Nothing was sent.")
        import urllib.request, urllib.error
        try:
            urllib.request.urlopen(urllib.request.Request(
                "https://openrouter.ai/api/v1/auth/key",
                headers={"Authorization": "Bearer " + key}), timeout=20).close()
            print("OpenRouter accepts this key.")
        except urllib.error.HTTPError as e:
            sys.exit(f"OpenRouter refused this key (HTTP {e.code}). Make a new key and try again.")
        model = args.model or DEFAULT_MODEL
        env.update(OPENROUTER_API_KEY=key, AIDER_MODEL=model, AIDER_MODEL_2=model)
        emit(f"mode: real, model {model}")

    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK)
    hello, marker = os.path.join(WORK, "hello.txt"), os.path.join(WORK, "marker.txt")
    cl = Client(env)
    tracked = []
    try:
        init = cl.wait(cl.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}), 15)
        perm = ((init.get("result") or {}).get("_meta") or {}).get("permission")
        check("initialize reports permission ask", perm == "ask", f"{init}")
        sres = cl.wait(cl.request("session/new", {"cwd": WORK, "mcpServers": []}), 15)["result"]
        sid = sres["sessionId"]
        opts = {o["id"]: o for o in sres.get("configOptions", [])}
        check("session/new lists model, effort and mode", sorted(opts) == ["effort", "mode", "model"],
              f"ids={sorted(opts)}")
        model_vals = [o["value"] for o in opts["model"]["options"]]

        t = safe_turn(cl, sid, "Reply with exactly one word: pineapple")
        check("a reply has pineapple", "pineapple" in t["text"].lower() and t["stop"] == "end_turn",
              f"stop={t['stop']} err={t['error']} chunks={t['chunks']} "
              f"first-to-last={t['span']:.2f}s turn={t['total']:.2f}s")

        t = safe_turn(cl, sid, "What word did you just reply with? One word.")
        check("b history: reply has pineapple again", "pineapple" in t["text"].lower() and t["stop"] == "end_turn",
              f"stop={t['stop']} err={t['error']} text={t['text'][:60]!r} turn={t['total']:.2f}s")

        cl.clear_perms()
        t = safe_turn(cl, sid, "Create hello.txt containing the single word hi")
        body = open(hello, encoding="utf-8").read().strip() if os.path.isfile(hello) else None
        check("c hello.txt exists with hi", body == "hi", f"content={body!r} stop={t['stop']} err={t['error']} text={t['text'][-300:]!r}")
        tool_calls = [u for u in t["updates"] if u.get("sessionUpdate") == "tool_call"]
        check("c a tool_call arrived", bool(tool_calls) and tool_calls[0].get("_meta") == {"source": "scraped"},
              f"tool_calls={[u.get('title') for u in tool_calls]}")

        # settings: the chosen model and effort reach the next request
        r1 = set_option(cl, sid, "model", model_vals[1])
        r2 = set_option(cl, sid, "effort", "high")
        cfg = {o["id"]: o["currentValue"] for o in (r2.get("result") or {}).get("configOptions", [])}
        check("set model and effort: answers with new values",
              "result" in r1 and cfg.get("model") == model_vals[1] and cfg.get("effort") == "high", f"{r1} {r2}")
        del REQUESTS[:]
        t = safe_turn(cl, sid, "Reply with exactly one word: pineapple")
        if args.mock:
            req = REQUESTS[-1] if REQUESTS else {}
            check("next request has the new model and effort",
                  "mock-b" in str(req.get("model")) and req.get("reasoning_effort") == "high", f"request={req}")
        else:
            skip("next request has the new model and effort", "real mode: both models are the same")
        set_option(cl, sid, "model", model_vals[0])
        set_option(cl, sid, "effort", "default")

        # settings: mode ask does not edit the file
        set_option(cl, sid, "mode", "ask")
        remove(hello)
        t = safe_turn(cl, sid, "Create hello.txt containing the single word hi")
        check("mode ask: the turn does not edit the file", not os.path.exists(hello),
              f"stop={t['stop']} err={t['error']}")
        set_option(cl, sid, "mode", "code")

        # a setting or a second prompt during a running turn is busy
        cl.reset()
        rid = cl.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text":
                         "Count from 1 to 300, one number per line"}]})
        if not cl.wait_first_chunk(TURN_WAIT):
            raise TimeoutError("no text chunk before busy test")
        busy_set = set_option(cl, sid, "effort", "low")
        busy_prompt = cl.wait(cl.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text",
                              "text": "hello"}]}), 15)
        check("setting during a running turn gives -32005", err_code(busy_set) == -32005, f"{busy_set}")
        check("second prompt during a turn gives -32005", err_code(busy_prompt) == -32005, f"{busy_prompt}")
        cl.notify("session/cancel", {"sessionId": sid})
        cl.wait(rid, 30)

        # bad settings
        bad_value = set_option(cl, sid, "mode", "turbo")
        bad_id = set_option(cl, sid, "nope", "x")
        check("bad value and unknown setting id give -32602", err_code(bad_value) == -32602
              and err_code(bad_id) == -32602, f"value={bad_value} id={bad_id}")

        # permission: a new-file edit, allowed or refused by the client
        if args.mock:
            remove(hello)
            cl.clear_perms()
            cl.answer = "allow_once"
            safe_turn(cl, sid, "Create hello.txt containing the single word hi")
            body = open(hello, encoding="utf-8").read().strip() if os.path.isfile(hello) else None
            check("permission allow: file exists, asked once", body == "hi" and len(cl.perms) == 1,
                  f"content={body!r} asked={len(cl.perms)}")
            remove(hello)
            cl.clear_perms()
            cl.answer = "reject_once"
            safe_turn(cl, sid, "Create hello.txt containing the single word hi")
            check("permission deny: file does not exist, asked once",
                  not os.path.exists(hello) and len(cl.perms) == 1, f"asked={len(cl.perms)}")
            cl.answer = "allow_once"
            # shell command suggested by the model
            remove(marker)
            cl.clear_perms()
            safe_turn(cl, sid, "run marker")
            check("shell permission allow: marker created", os.path.isfile(marker) and len(cl.perms) == 1,
                  f"asked={len(cl.perms)}")
            remove(marker)
            cl.answer = "reject_once"
            cl.clear_perms()
            safe_turn(cl, sid, "run marker")
            check("shell permission deny: marker not created", not os.path.exists(marker) and len(cl.perms) == 1,
                  f"asked={len(cl.perms)}")
            cl.answer = "allow_once"
            # the provider refuses the key: the prompt must end with an error
            t = safe_turn(cl, sid, "401 test")
            check("401 ends the prompt with an error, not end_turn",
                  t["stop"] is None and bool(t["error"]), f"stop={t['stop']} err={t['error']}")
        else:
            for name in ("permission allow", "permission deny", "shell permission allow",
                         "shell permission deny", "401 ends the prompt with an error"):
                skip(name, "real mode: depends on the mock's replies")

        # d: cancel after the first text chunk
        cl.reset()
        rid = cl.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text":
                         "Count from 1 to 300, one number per line"}]})
        if not cl.wait_first_chunk(TURN_WAIT):
            raise TimeoutError("no text chunk before cancel")
        pid = cl.agent_pid()
        tracked = [pid] + child_pids(pid)
        cl.notify("session/cancel", {"sessionId": sid})
        stop = (cl.wait(rid, 30).get("result") or {}).get("stopReason")
        check("d cancel returns cancelled", stop == "cancelled", f"stop={stop}")
        start = time.time()
        while time.time() - start < 5 and any(pid_alive(p) for p in tracked):
            time.sleep(0.2)
        left = [p for p in tracked if pid_alive(p)]
        check("d agent pid and children gone within 5s", not left,
              f"pids={tracked} still alive={left} after {time.time() - start:.1f}s")
    except Exception as e:
        check("lab error", False, repr(e))
    finally:
        for p in tracked:  # only PIDs this run started
            if pid_alive(p):
                kill_ours(p)
        cl.close()
        if server:
            server.shutdown()
        shutil.rmtree(WORK, ignore_errors=True)
        with open(RESULTS, "w", encoding="utf-8") as f:
            f.write("\n".join(out_lines) + "\n")
    sys.exit(0 if results and all(results) else 1)


if __name__ == "__main__":
    main()
