# toylab: ACP card

- Source CLI: `python toy_agent.py`
- Mode: **shim**, driver `rule`. The shim translates the CLI's output.
- Rounds used: 2 of 6 (kept round 2)
- Definition: `gen/toylab.toml`
- Checked: no mock
- Totals: PASS 9, FAIL 0, NOT CLAIMED 0, NOT TESTED 0

## Capabilities

| Capability | Status | Note |
|---|---|---|
| text | REAL | stop=end_turn err=None |
| resume | REAL | stop=end_turn err=None same_process=False text='pineapple' |
| tool_call | REAL | content='hi' tool_calls=1 stop=end_turn |
| option brain | REAL | values=['fast', 'smart'] every turn ended |
| option depth | REAL | values=['1', '2', '3'] every turn ended |
| permission allow | REAL | content='hi' asked=1 |
| permission deny | REAL | file exists=False asked=1 |
| cancel | REAL | stop=cancelled pids=[153228, 77408] all gone |
| failure | REAL | stop=None error='agent error: {"kind": "oops", "why": "toy backend refused the request (lab)"}' |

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
- round 2: PASS 9, FAIL 0
