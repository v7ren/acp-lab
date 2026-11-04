# fakenat: ACP card

- Source CLI: `C:/Program Files/Python314/python.EXE fake_native_agent.py`
- Mode: **native ACP**. The CLI speaks ACP itself; the shim only relays it.
- Rounds used: 0 of 6
- Definition: `gen/fakenat.toml`
- Checked: with the mock
- Totals: PASS 10, FAIL 0, NOT CLAIMED 0, NOT TESTED 0

## Capabilities

| Capability | Status | Note |
|---|---|---|
| handshake | REAL | result={'protocolVersion': 1, 'agentCapabilities': {'loadSession': False}, '_meta': {'permission': 'ask'}} |
| text | REAL | stop=end_turn err=None |
| resume | REAL | stop=end_turn err=None text='pineapple' |
| tool_call | REAL | content='hi' tool_calls=1 stop=end_turn |
| option brain | REAL | values=['fast', 'smart'] every turn ended |
| option depth | REAL | values=['1', '2', '3'] every turn ended |
| permission allow | REAL | content='hi' asked=1 |
| permission deny | REAL | file exists=False asked=1 |
| cancel | REAL | stop=cancelled err=None (agent kept, one per shim) |
| failure | REAL | stop=None error='fake native: refused (lab)' |

## Adapter-style extras missing

- `loadSession`: resume a session after a restart
- `promptCapabilities.image`: image prompt blocks
- `sessionCapabilities`: list and fork sessions
- `mcpCapabilities`: MCP servers passed in by the client

## How to use

ACP client command (one agent process per shim, the shim relays lines unchanged for native agents):

    python "D:\pm-research\acp-lab\acp_shim.py" "D:\pm-research\acp-lab\gen\fakenat.toml"

The CLI's own ACP server: `C:/Program Files/Python314/python.EXE fake_native_agent.py acp` (or the flag the native record names).
