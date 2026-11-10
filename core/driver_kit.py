"""driver_kit: the agent-independent half of a Python driver (see DRIVER-PROTOCOL.md).

A driver imports this first (it takes over stdout), subclasses Turn, and calls serve(factory).
factory(cwd) returns an object with: capabilities() -> dict, prompt(n, text) (start the turn on
its own thread and return), set_option(id, value). The kit owns the message loop, the turn
registry, cancel (flag, child process trees, open asks), permission asks, and stop.
psutil is used for process trees when it is installed, else the platform tool, by PID.
"""
import json
import os
import subprocess
import sys
import threading
import uuid

_OUT = sys.stdout.buffer
sys.stdout = sys.stderr          # the protocol owns the real stdout; stray prints go to stderr
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_lock = threading.Lock()
TURNS = {}                       # turn number -> Turn, until it finishes


def send(obj):
    data = (json.dumps(obj) + "\n").encode("ascii")
    with _lock:
        _OUT.write(data)
        _OUT.flush()


def kill_tree(pid):
    """Kill a process and every descendant, found by PID. Never by image name."""
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           creationflags=NO_WINDOW, timeout=15)
        return
    try:
        root = psutil.Process(pid)
    except psutil.Error:
        return
    victims = {}
    for _ in range(10):
        try:
            fresh = [p for p in root.children(recursive=True) if p.pid not in victims]
        except psutil.Error:
            break
        if not fresh:
            break
        for p in fresh:
            victims[p.pid] = p
            _kill(p)
    _kill(root)
    psutil.wait_procs(list(victims.values()) + [root], timeout=5)


def _kill(proc):
    try:
        proc.kill()
    except Exception:
        pass


class Turn:
    """One prompt. cancel() makes it stale: its child processes die and its open asks end as denied."""

    def __init__(self, n):
        for k in [k for k, t in TURNS.items() if t.finished.is_set()]:
            TURNS.pop(k, None)
        self.n = n
        self.finished = threading.Event()   # the worker set this when it was done
        self.asks = {}                      # ask id -> {"ev": Event, "allow": bool}
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._procs = []
        TURNS[n] = self

    def cancelled(self):
        return self._cancel.is_set()

    def cancel(self, wait=False):
        with self._lock:
            self._cancel.set()
            procs, self._procs = self._procs, []
            boxes = list(self.asks.values())
        for box in boxes:
            box["ev"].set()
        threads = [threading.Thread(target=kill_tree, args=(p.pid,), daemon=True) for p in procs]
        for th in threads:
            th.start()
        if wait:
            for th in threads:
                th.join(10)

    def track(self, proc):
        """Register a child process. False if the turn was already cancelled (the caller must kill it)."""
        with self._lock:
            if self.cancelled():
                return False
            self._procs.append(proc)
            return True

    def untrack(self, proc):
        with self._lock:
            if proc in self._procs:
                self._procs.remove(proc)

    def ask(self, title, kind):
        """Ask the client and wait. A cancel ends the wait with a denial."""
        if self.cancelled():
            return False
        aid = "ask-" + uuid.uuid4().hex[:12]
        box = self.asks[aid] = {"ev": threading.Event(), "allow": False}
        if self.cancelled():                 # a cancel that raced with the registration above
            self.asks.pop(aid, None)
            return False
        send({"t": "ask", "turn": self.n, "ask": aid, "title": title, "kind": kind})
        box["ev"].wait()
        self.asks.pop(aid, None)
        return box["allow"] and not self.cancelled()


START = {}


def serve(factory):
    agent, why = None, "end of stdin"
    for raw in sys.stdin.buffer:
        try:
            msg = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        t = msg.get("t")
        if t == "start":
            START.update(msg)
            agent = factory(msg.get("cwd") or os.getcwd())
            send(agent.capabilities())
        elif t == "stop":
            why = "stop message"
            break
        elif agent is not None:
            if t == "prompt":
                agent.prompt(msg["turn"], msg.get("text", ""))
            elif t == "answer":
                for turn in list(TURNS.values()):
                    box = turn.asks.get(msg.get("ask"))
                    if box:
                        box["allow"] = bool(msg.get("allow"))
                        box["ev"].set()
            elif t == "cancel":
                turn = TURNS.get(msg.get("turn"))
                if turn:
                    turn.cancel()
            elif t == "set_option":
                agent.set_option(msg.get("id"), msg.get("value"))
    sys.stderr.write(f"driver: main loop ended: {why}\n")
    sys.stderr.flush()
    for turn in list(TURNS.values()):
        turn.cancel(wait=True)               # stops every command this driver started
    os._exit(0)
