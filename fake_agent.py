"""Fake agent CLI for the ACP lab. Prints NDJSON. Not a real agent."""
import json, sys, time, uuid


def emit(**ev):
    print(json.dumps(ev), flush=True)


def main():
    args = sys.argv[1:]
    resume = None
    if args[:1] == ["--resume"]:
        resume = args[1]
        args = args[2:]
    prompt = args[-1] if args else ""
    sid = resume or "ag-" + uuid.uuid4().hex[:8]
    emit(type="session", id=sid)
    if resume:
        emit(type="delta", text=f"resumed {resume}")
    if "slow" in prompt:
        for i in range(20):
            emit(type="delta", text=f"s{i} ")
            time.sleep(0.5)
    else:
        emit(type="delta", text="alpha ")
        emit(type="delta", text="beta ")
        emit(type="tool_start", id="t1", name="read_file", input={"path": "a.txt"})
        emit(type="tool_end", id="t1", output="ok")
        emit(type="delta", text="gamma")
    if "ask" in prompt:
        emit(type="ask", id="p1", question="Delete a.txt?")
        allow = json.loads(sys.stdin.readline()).get("allow")
        emit(type="delta", text="allowed a.txt" if allow else "denied a.txt")
    emit(type="done")


main()
