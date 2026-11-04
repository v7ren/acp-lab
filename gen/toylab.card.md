# toylab: ACP card

- Source CLI: `C:/Program Files/Python314/python.EXE toy_agent.py`
- Mode: **shim**, driver `rule`. The shim translates the CLI's output.
- Rounds used: 6 of 6 (kept round 1)
- Definition: `gen/toylab.toml`
- Checked: no mock
- Totals: PASS 0, FAIL 1, NOT CLAIMED 0, NOT TESTED 0

## Capabilities

| Capability | Status | Note |
|---|---|---|
| definition | FAIL | refused: argv starts with ['python', 'D:\\pm-research\\acp-lab\\gen/../toy_agent.py', 'talk'], not with the --cli command ['C:/Program', 'Files/Python |

## Adapter-style extras missing

- `loadSession`: resume a session after a restart
- `promptCapabilities.image`: image prompt blocks
- `sessionCapabilities`: list and fork sessions
- `mcpCapabilities`: MCP servers passed in by the client

## How to use

ACP client command (one agent process per shim, the shim relays lines unchanged for native agents):

    python "D:\pm-research\acp-lab\acp_shim.py" "D:\pm-research\acp-lab\gen\toylab.toml"

## Rounds

- round 1: PASS 0, FAIL 1
- round 2: PASS 0, FAIL 1
- round 3: PASS 0, FAIL 1
- round 4: PASS 0, FAIL 1
- round 5: PASS 0, FAIL 1
- round 6: PASS 0, FAIL 1
