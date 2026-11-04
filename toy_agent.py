"""toy_agent.py: a made-up chat CLI for the lab. Lab only. Its only docs are its --help."""
import argparse
import json
import sys
import time
import uuid

MEMORY = ".toy_threads.json"  # thread memory, in the current working directory
HELP = """toy_agent.py talk: send one prompt, print the reply.

Flags:
  --say TEXT      the prompt for this turn (required)
  --thread ID     continue an earlier thread (its memory is in .toy_threads.json in the cwd)
  --brain fast|smart   default fast; echoed in the hello event
  --depth 1|2|3        default 1; echoed in the hello event
  --events        print NDJSON (one JSON object per line) on stdout instead of plain text

NDJSON events, in this order:
  {"kind":"hello","thread":ID,"brain":..,"depth":..}
  {"kind":"say","body":TEXT}                          one reply line
  {"kind":"work","phase":"begin","ref":R,"what":W,"args":{..}}
  {"kind":"work","phase":"end","ref":R,"result":TEXT} same ref as its begin
  {"kind":"need","ref":R,"text":QUESTION}            the agent then reads ONE line on stdin:
                                                     "go" (allowed) or "stop" (refused)
  {"kind":"bye"}
On failure it prints {"kind":"oops","why":..} and exits 0, without bye.

Prompt words (case-insensitive): pineapple, what word, hello.txt + create,
count from 1, 401 test, fail. Anything else gets the reply ok.
"""


def load_memory():
    try:
        with open(MEMORY, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def main():
    ap = argparse.ArgumentParser(prog="toy_agent.py", description="toy chat CLI (lab only)")
    sub = ap.add_subparsers(dest="cmd")
    talk = sub.add_parser("talk", help="send one prompt", description=HELP,
                          formatter_class=argparse.RawDescriptionHelpFormatter)
    talk.add_argument("--say", required=True, metavar="TEXT")
    talk.add_argument("--thread", metavar="ID")
    talk.add_argument("--brain", choices=["fast", "smart"], default="fast")
    talk.add_argument("--depth", choices=["1", "2", "3"], default="1")
    talk.add_argument("--events", action="store_true")
    args = ap.parse_args()
    if args.cmd != "talk":
        ap.print_help()
        return 2

    def event(ev):
        if args.events:
            print(json.dumps(ev), flush=True)

    def say(text):
        if args.events:
            event({"kind": "say", "body": text})
        else:
            print(text, flush=True)

    thread = args.thread or "t-" + uuid.uuid4().hex[:8]
    memory = load_memory()
    mine = memory.get(thread, {})
    event({"kind": "hello", "thread": thread, "brain": args.brain, "depth": args.depth})
    low = args.say.lower()
    if "401 test" in low or "fail" in low:
        event({"kind": "oops", "why": "toy backend refused the request (lab)"})
        return 0
    if "pineapple" in low:
        memory[thread] = {"last_word": "pineapple"}
        with open(MEMORY, "w", encoding="utf-8") as f:
            json.dump(memory, f)
        say("pineapple")
    elif "what word" in low:
        say(mine.get("last_word", "I do not know"))
    elif "hello.txt" in low and "create" in low:
        ref = "w-" + uuid.uuid4().hex[:6]
        event({"kind": "work", "phase": "begin", "ref": ref, "what": "write hello.txt",
               "args": {"path": "hello.txt", "content": "hi"}})
        event({"kind": "need", "ref": ref, "text": "Write hello.txt?"})
        answer = sys.stdin.readline().strip()
        result = "wrote hello.txt"
        if answer == "go":
            with open("hello.txt", "w", encoding="utf-8") as f:
                f.write("hi")
        else:
            result = "not written"
        event({"kind": "work", "phase": "end", "ref": ref, "result": result})
        say("done")
    elif "count from 1" in low:
        for n in range(1, 301):
            say(str(n))
            time.sleep(0.05)
    else:
        say("ok")
    event({"kind": "bye"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
