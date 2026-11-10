"""fake_cli.py <mode>: a stand-in CLI for probe tests. Modes: json, plain, tui, silent, secret, signedout. Lab only."""
import json, sys, time, os
mode = sys.argv[1] if len(sys.argv) > 1 else "plain"
args = sys.argv[2:]
HELP = """Usage: fake [options] [query]

Options:
  -m, --model <model>        Model to use
  -p, --print                Print response and exit (non-interactive)
  -o, --output-format <fmt>  Output format
  -r, --resume [id]          Resume a session
  --list-models              List available models
  --dangerously-skip-permissions  Bypass checks
"""
if "--help" in args or "-h" in args:
    print(HELP if mode != "nohelp" else "fake tool"); sys.exit(0)
if "--list-models" in args:
    print("MODEL\nalpha-1\nbeta-2\ngamma-3"); sys.exit(0)
prompt = args[-1] if args else ""
nonce = prompt.split("Reply with exactly: ")[-1].strip()
if mode == "tui":
    sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[1;1H fake tui"); sys.stdout.flush(); time.sleep(60)
elif mode == "silent":
    time.sleep(60)
elif mode == "signedout":
    print("Error: not logged in. Please sign in with `fake login`."); sys.exit(1)
elif mode == "json":
    sid = "11111111-2222-3333-4444-555555555555"
    for ev in ({"type": "system", "subtype": "init", "session_id": sid},
               {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": nonce}]}, "session_id": sid},
               {"type": "result", "subtype": "success", "is_error": False, "result": nonce, "session_id": sid}):
        print(json.dumps(ev), flush=True)
elif mode == "secret":
    print("token sk-abcdefghijklmnopqrstuvwxyz0123456789 ok " + nonce)
else:
    print(nonce)
