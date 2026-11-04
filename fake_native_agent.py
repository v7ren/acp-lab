"""fake_native_agent.py: a small real ACP server for the lab (JSON-RPC 2.0, one object per line on stdio).
Lab only. It is not a model: it answers by keyword, like toy_agent.py.

Usage: python fake_native_agent.py acp      (serve; with no 'acp' argument it only prints help)
Covers initialize, session/new, session/prompt (chunks), session/set_config_option,
session/request_permission (agent asks the client), session/cancel.
"""
import json
import os
import sys
import threading
import time
import uuid

HELP = """usage: fake_native_agent.py acp
  acp   serve the Agent Client Protocol (ACP) over stdio, one JSON object per line. Lab only.
"""

CONFIG = [
    {"id": "brain", "name": "Brain", "category": "model", "values": ["fast", "smart"], "default": "fast"},
    {"id": "depth", "name": "Depth", "category": "thought_level", "values": ["1", "2", "3"], "default": "1"},
]

out_lock = threading.Lock()
state_lock = threading.Lock()
sessions = {}  # session id -> {"config", "last", "cancel" (Event)}
pending = {}   # our request id -> [Event, client result]


def send(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def update(sid, body):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": body}})


def say(sid, text):
    update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})


def config_options(s):
    return [{"id": o["id"], "name": o["name"], "category": o["category"], "type": "select",
             "currentValue": s["config"][o["id"]],
             "options": [{"value": v, "name": v} for v in o["values"]]} for o in CONFIG]


def ask_permission(sid, tool_id, question):
    """Ask the client (session/request_permission). True only for allow_once."""
    rid = "perm-" + uuid.uuid4().hex[:8]
    entry = [threading.Event(), None]
    with state_lock:
        pending[rid] = entry
    send({"jsonrpc": "2.0", "id": rid, "method": "session/request_permission", "params": {
        "sessionId": sid,
        "toolCall": {"toolCallId": tool_id, "title": question, "status": "pending"},
        "options": [{"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"}]}})
    entry[0].wait(60)
    with state_lock:
        pending.pop(rid, None)
    outcome = (entry[1] or {}).get("outcome") or {}
    return outcome.get("outcome") == "selected" and outcome.get("optionId") == "allow_once"


def run_prompt(sid, rid, text):
    s = sessions[sid]
    low = text.lower()
    if "401 test" in low:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "fake native: refused (lab)"}})
        return
    if "count from 1" in low:
        for n in range(1, 301):
            if s["cancel"].is_set():
                break
            say(sid, f"{n}\n")
            time.sleep(0.05)
    elif "pineapple" in low:
        s["last"] = "pineapple"
        say(sid, "pineapple")
    elif "what word" in low:
        say(sid, s["last"] or "I do not know")
    elif "hello.txt" in low and "create" in low:
        tid = "t-" + uuid.uuid4().hex[:6]
        update(sid, {"sessionUpdate": "tool_call", "toolCallId": tid, "title": "write hello.txt",
                     "kind": "edit", "status": "in_progress", "rawInput": {"path": "hello.txt", "content": "hi"}})
        if ask_permission(sid, tid, "Write hello.txt?") and not s["cancel"].is_set():
            with open("hello.txt", "w", encoding="utf-8") as f:
                f.write("hi")
            update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tid, "status": "completed",
                         "content": [{"type": "content", "content": {"type": "text", "text": "wrote hello.txt"}}]})
            say(sid, "done")
        else:
            update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": tid, "status": "failed"})
            say(sid, "not written")
    else:
        say(sid, "ok")
    stop = "cancelled" if s["cancel"].is_set() else "end_turn"
    send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": stop}})


def handle(msg):
    method, rid, p = msg["method"], msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1, "agentCapabilities": {"loadSession": False},
            "_meta": {"permission": "ask"}}})
    elif method == "session/new":
        sid = "fake-" + uuid.uuid4().hex[:10]
        s = {"config": {o["id"]: o["default"] for o in CONFIG}, "last": None, "cancel": threading.Event()}
        sessions[sid] = s
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": sid, "configOptions": config_options(s)}})
    elif method == "session/set_config_option":
        s = sessions.get(p.get("sessionId"))
        opt = next((o for o in CONFIG if o["id"] == p.get("configId")), None)
        if s is None or opt is None or p.get("value") not in opt["values"]:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "bad config option"}})
            return
        s["config"][opt["id"]] = p["value"]
        send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": config_options(s)}})
    elif method == "session/prompt":
        sid = p.get("sessionId")
        if sid not in sessions:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown session"}})
            return
        sessions[sid]["cancel"].clear()
        text = "\n".join(b.get("text", "") for b in p.get("prompt", []) if b.get("type") == "text")
        threading.Thread(target=run_prompt, args=(sid, rid, text), daemon=True).start()
    elif method == "session/cancel":
        s = sessions.get(p.get("sessionId"))
        if s is not None:
            s["cancel"].set()
        with state_lock:
            for entry in pending.values():
                entry[0].set()  # a waiting permission counts as cancelled
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}})


def main():
    if len(sys.argv) < 2 or sys.argv[1] != "acp":
        sys.stdout.write(HELP)
        return 0
    for raw in sys.stdin:
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if "method" not in msg:  # the client's answer to one of our requests
            with state_lock:
                entry = pending.get(msg.get("id"))
            if entry is not None:
                entry[1] = msg.get("result")
                entry[0].set()
            continue
        handle(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
