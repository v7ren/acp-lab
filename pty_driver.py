"""pty_driver.py: one agent in a ConPTY (pywinpty), for acp_shim.py driver "pty". Lab only.

Run by acp_shim.py with the pty-env python, never with the shim's own python. The shim stays stdlib only.
JSON lines on stdin and stdout:
  shim -> driver: {"cmd":"spawn","argv":[...],"cwd":"...","env":{...},"rows":40,"cols":120}
                  {"cmd":"write","data":"..."}   text typed into the terminal (submit and interrupt are sent as text)
                  {"cmd":"quit"}
  driver -> shim: {"ev":"spawned","pid":N} | {"ev":"out","data":"..."} | {"ev":"exit","code":N} | {"ev":"error","msg":"..."}
The grid is fixed at spawn (rows x cols, default 40 x 120) and is never resized. The driver does no
screen handling: raw terminal output goes up as it arrives. Nothing here knows any agent name.
"""
import json
import sys
import threading

LOCK = threading.Lock()


def emit(obj):
    with LOCK:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def pump(proc):
    """Read the terminal until the child closes it, then report the exit code."""
    try:
        while True:
            data = proc.read(4096)
            if not data:
                break
            emit({"ev": "out", "data": data})
    except EOFError:
        pass
    except Exception as e:  # reported, then the shim decides what to do
        emit({"ev": "error", "msg": repr(e)})
    try:
        code = proc.wait()
    except Exception:
        code = None
    emit({"ev": "exit", "code": code})


def main():
    import winpty  # only the pty-env python has it

    proc = None
    for raw in sys.stdin:
        try:
            msg = json.loads(raw)
        except ValueError:
            emit({"ev": "error", "msg": "bad json line"})
            continue
        if not isinstance(msg, dict):
            continue
        cmd = msg.get("cmd")
        if cmd == "spawn":
            if proc is not None:
                emit({"ev": "error", "msg": "already spawned"})
                continue
            try:
                proc = winpty.PtyProcess.spawn(msg["argv"], cwd=msg["cwd"], env=msg["env"],
                                               dimensions=(int(msg.get("rows", 40)), int(msg.get("cols", 120))))
            except Exception as e:
                emit({"ev": "error", "msg": repr(e)})
                continue
            emit({"ev": "spawned", "pid": proc.pid})
            threading.Thread(target=pump, args=(proc,), daemon=True).start()
        elif cmd == "write":
            if proc is None:
                emit({"ev": "error", "msg": "write before spawn"})
                continue
            try:
                proc.write(msg["data"])
            except Exception as e:  # child gone: the pump reports the exit
                emit({"ev": "error", "msg": "write failed: " + repr(e)})
        elif cmd == "quit":
            break
    if proc is not None:
        try:
            proc.terminate(force=True)
        except Exception:
            pass


if __name__ == "__main__":
    main()
