"""Starts the shared core with the ACP client driver in front of a native ACP agent.
    python launch_native_pair.py [--init-file f.json] [--name n] [--title t] -- <native agent command and args...>
--init-file holds the native agent's own initialize result (agentInfo, authMethods) so the client sees the real identity."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "core"))
import acp_core  # noqa: E402

args = sys.argv[1:]
if "--" not in args:
    sys.exit("usage: launch_native_pair.py [--init-file f] [--name n] [--title t] -- <native agent command...>")
opts, native = args[:args.index("--")], args[args.index("--") + 1:]
init, name, title = None, "native-acp", "Native ACP agent"
i = 0
while i < len(opts):
    if opts[i] == "--init-file" and i + 1 < len(opts):
        try:
            with open(opts[i + 1], encoding="utf-8") as f:
                init = json.load(f)
        except (OSError, ValueError):
            init = None
        i += 2
    elif opts[i] == "--name" and i + 1 < len(opts):
        name = opts[i + 1]; i += 2
    elif opts[i] == "--title" and i + 1 < len(opts):
        title = opts[i + 1]; i += 2
    else:
        i += 1
pyz = os.environ.get("ACP_ADAPTER_PYZ")
driver = ([sys.executable, pyz, "driver-client", "--"] if pyz
          else [sys.executable, os.path.join(HERE, "drivers", "acp_client_driver.py"), "--"])
acp_core.serve(driver + native, name, title, init)
