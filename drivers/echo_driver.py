#!/usr/bin/env python3
"""Fake driver: echoes the prompt. Calls no model. Proves the core works with any driver.
"ask ..." asks permission first; "tool ..." runs a fake tool; anything else is echoed."""
import json, sys, threading, time

out = threading.Lock()
asks, cancelled, mode = {}, set(), ["plain"]


def send(**m):
    with out:
        sys.stdout.write(json.dumps(m) + "\n")
        sys.stdout.flush()


def turn(n, text):
    def say(s, delay=0.1):
        for i in range(0, len(s), 3):
            if n in cancelled:
                return False
            send(t="text", turn=n, text=s[i:i + 3].upper() if mode[0] == "loud" else s[i:i + 3])
            time.sleep(delay)
        return True
    if text.startswith("ask"):
        ev = asks[n] = [threading.Event(), False]
        send(t="ask", turn=n, ask=f"a{n}", title=text, kind="edit")
        ev[0].wait()
        say("allowed" if ev[1] and n not in cancelled else "denied", 0.01)
    elif text.startswith("tool"):
        send(t="tool_start", turn=n, id=f"t{n}", title=text, kind="execute")
        send(t="tool_output", turn=n, id=f"t{n}", text="working\n")
        send(t="tool_end", turn=n, id=f"t{n}", status="completed", text="working\ndone\n", exit=0)
    else:
        say("echo: " + text)
    send(t="done", turn=n, stop="cancelled" if n in cancelled else "end_turn")


send_caps = lambda: send(t="capabilities", streaming=True, permissions=True, diffs=False, cancel=True,
                         usage=False, thoughts=False,
                         options=[{"id": "mode", "name": "Mode", "current": "plain", "values": ["plain", "loud"]}])
for line in sys.stdin:
    m = json.loads(line)
    t = m.get("t")
    if t == "start":
        send_caps()
    elif t == "prompt":
        threading.Thread(target=turn, args=(m["turn"], m["text"]), daemon=True).start()
    elif t == "answer":
        ev = asks.get(int(m["ask"][1:]))
        ev[1] = m["allow"]; ev[0].set()
    elif t == "cancel":
        cancelled.add(m["turn"])
        if m["turn"] in asks:
            asks[m["turn"]][0].set()
    elif t == "set_option":
        mode[0] = m["value"]
    elif t == "stop":
        break
