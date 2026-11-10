#!/usr/bin/env python3
"""acp_studio.py: type any agent command, get an ACP adapter and a chat window for it. Lab only.

    python acp_studio.py [--port 8765] [--no-browser]

Serves studio/index.html on 127.0.0.1 and these JSON endpoints:
  POST /api/create   {command, name?, probe?}   runs acp_any.py, returns the spec (level, ACP command, limits, notes)
  GET  /api/agents                              the specs in gen/*.acp.json
  POST /api/open     {name, cwd?}               starts that ACP command, initialize + session/new, returns the state
  GET  /api/events?chat=ID&from=N               server-sent events: updates, permission asks, turn ends (replays from N)
  POST /api/prompt   {chat, text, files?}       POST /api/cancel {chat}     POST /api/config {chat, id, value}
  POST /api/permission {chat, id, option}       POST /api/close {chat}      POST /api/potato {name}  (agent definition TOML)
Everything runs locally; the chat window talks to the adapter exactly as Potato Workspace would.
"""
import argparse
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
GEN = HERE / "gen"
sys.path.insert(0, str(HERE))
from acp_client import AcpClient  # noqa: E402

CHATS = {}
NAME_OK = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


class Chat:
    def __init__(self, name, spec, cwd):
        self.id = uuid.uuid4().hex[:10]
        self.name, self.spec, self.cwd = name, spec, cwd
        self.events = []
        self.cv = threading.Condition()
        self.client = None
        self.state = None

    def push(self, kind, data):
        with self.cv:
            self.events.append({"i": len(self.events), "kind": kind, "data": data})
            self.cv.notify_all()


def read_spec(name):
    p = GEN / f"{name}.acp.json"
    if not NAME_OK.match(name) or not p.is_file():
        raise ValueError(f"no adapter named {name!r}")
    return json.loads(p.read_text(encoding="utf-8"))


def create(body):
    cmd = (body.get("command") or "").strip()
    if not cmd:
        raise ValueError("type the agent's command")
    name = body.get("name") or re.sub(r"[^\w.-]", "_", Path(cmd.split()[0].strip('"')).stem)[:40] or "agent"
    if not NAME_OK.match(name):
        raise ValueError("the name may use letters, digits, . _ - only")
    args = [sys.executable, str(HERE / "acp_any.py"), cmd, "--name", name]
    if body.get("probe"):
        args.append("--probe")
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=HERE,
                       timeout=900, env=dict(os.environ, PYTHONUTF8="1"))
    log = (p.stdout or "") + (p.stderr or "")
    if not (GEN / f"{name}.acp.json").is_file() or p.returncode not in (0,):
        # refused or failed: tell the person why, in the tool's own words
        raise ValueError("no adapter was made:\n" + "\n".join(l for l in log.splitlines() if l.strip())[-1500:])
    spec = read_spec(name)
    spec["log"] = log[-3000:]
    try:
        spec["potato"] = potato_definition(name, spec)
    except Exception as e:  # noqa: BLE001
        spec["potato_error"] = str(e)
    return spec


def potato_definition(name, spec):
    import acp_pack
    return acp_pack.definition(name, spec)


def list_agents():
    out = []
    for p in sorted(GEN.glob("*.acp.json")):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
            out.append({"name": s["name"], "level": s["level"], "limits": s.get("limits")})
        except (OSError, ValueError, KeyError):
            pass
    return out


def open_chat(body):
    name = body.get("name") or ""
    spec = read_spec(name)
    if not spec.get("command"):
        raise ValueError(f"{name} is level {spec['level']}: {spec.get('limits')}")
    cwd = body.get("cwd") or tempfile.mkdtemp(prefix=f"studio-{name}-")
    if not os.path.isdir(cwd):
        raise ValueError(f"folder not found: {cwd}")
    chat = Chat(name, spec, cwd)
    chat.client = AcpClient(spec["command"], cwd, chat.push, env=dict(os.environ, **(spec.get("env") or {})))
    try:
        chat.state = chat.client.start()
    except Exception as e:  # noqa: BLE001
        tail = "\n".join(chat.client.stderr_tail[-6:])
        chat.client.close()
        raise ValueError(f"could not start a chat: {e}" + (f"\nagent said: {tail}" if tail else ""))
    CHATS[chat.id] = chat
    return {"pid": chat.client.proc.pid, "chat": chat.id, "cwd": cwd, "level": spec["level"], "limits": spec.get("limits"), "state": chat.state}


def chat_of(body):
    c = CHATS.get(body.get("chat"))
    if c is None:
        raise ValueError("this chat is closed")
    return c


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 20_000_000:
            raise ValueError("too large")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def _local_only(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        origin = self.headers.get("Origin")
        if host not in ("127.0.0.1", "localhost"):
            return False
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
            return False
        return True

    def do_GET(self):
        if not self._local_only():
            return self._json({"error": "local only"}, 403)
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            data = (HERE / "studio" / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif u.path == "/api/agents":
            self._json({"agents": list_agents()})
        elif u.path == "/api/events":
            q = parse_qs(u.query)
            chat = CHATS.get((q.get("chat") or [""])[0])
            if chat is None:
                return self._json({"error": "this chat is closed"}, 404)
            i = int((q.get("from") or ["0"])[0])
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    with chat.cv:
                        while i >= len(chat.events):
                            if not chat.cv.wait(15):
                                break
                        batch = chat.events[i:]
                    if not batch:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    for ev in batch:
                        self.wfile.write(b"data: " + json.dumps(ev).encode("utf-8") + b"\n\n")
                        i = ev["i"] + 1
                    self.wfile.flush()
                    if CHATS.get(chat.id) is None:
                        return
            except (OSError, ValueError):
                return
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._local_only():
            return self._json({"error": "local only"}, 403)
        try:
            body = self._body()
            p = urlparse(self.path).path
            if p == "/api/create":
                return self._json(create(body))
            if p == "/api/open":
                return self._json(open_chat(body))
            if p == "/api/potato":
                spec = read_spec(body.get("name") or "")
                return self._json({"toml": potato_definition(body["name"], spec)})
            chat = chat_of(body)
            c = chat.client
            if p == "/api/prompt":
                blocks = []
                if body.get("text"):
                    blocks.append({"type": "text", "text": body["text"]})
                for f in body.get("files") or []:
                    blocks.append({"type": "resource_link", "uri": Path(f).as_uri() if os.path.isabs(f) else f,
                                   "name": os.path.basename(f)})
                if not blocks:
                    raise ValueError("nothing to send")
                chat.push("user", {"text": body.get("text") or "", "files": body.get("files") or []})
                c.prompt(blocks)
                return self._json({"ok": True})
            if p == "/api/cancel":
                c.cancel()
                return self._json({"ok": True})
            if p == "/api/config":
                opts = c.set_config(body["id"], body["value"])
                chat.push("config", {"configOptions": opts})
                return self._json({"configOptions": opts})
            if p == "/api/permission":
                return self._json({"ok": c.answer(body.get("id"), body.get("option"))})
            if p == "/api/close":
                c.close()
                CHATS.pop(chat.id, None)
                with chat.cv:
                    chat.cv.notify_all()
                return self._json({"ok": True})
            self._json({"error": "not found"}, 404)
        except (ValueError, KeyError, TimeoutError, RuntimeError) as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    GEN.mkdir(exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.daemon_threads = True
    url = f"http://127.0.0.1:{a.port}/"
    print("ACP Studio:", url, flush=True)
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for c in list(CHATS.values()):
            try:
                c.client.close()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    main()
