# gptme: ACP card

- Source CLI: `D:/pm-research/acp-lab/gptme-env/venv/Scripts/gptme.exe`
- Mode: **shim**, driver `text`. The shim translates the CLI's output.
- Rounds used: 4 of 6 (kept round 4)
- Definition: `gen/gptme.toml`
- Checked: with the mock
- Totals: PASS 5, FAIL 0, NOT CLAIMED 3, NOT TESTED 0

## Capabilities

| Capability | Status | Note |
|---|---|---|
| text | REAL | stop=end_turn err=None |
| resume | REAL | stop=end_turn err=None text='· Using model: local/mock                                   ' |
| tool_call | NOT CLAIMED | no tool rule or text_rule in the definition |
| option model | REAL | values=['local/mock'] every turn ended |
| permission allow | NOT CLAIMED | permission is 'none', not 'ask' |
| permission deny | NOT CLAIMED | permission is 'none', not 'ask' |
| cancel | REAL | stop=cancelled pids=[77352, 100292, 70636, 42840] all gone |
| failure | REAL | stop=None error='agent exited 76:            D:\\pm-research\\acp-lab\\gptme-env\\venv\\Lib\\site-packages\\gptme\\llm\\ll\r\n           m_openai.py' |

## Adapter-style extras missing

- `loadSession`: resume a session after a restart
- `promptCapabilities.image`: image prompt blocks
- `sessionCapabilities`: list and fork sessions
- `mcpCapabilities`: MCP servers passed in by the client

## How to use

ACP client command (one agent process per shim, the shim relays lines unchanged for native agents):

    python "D:\pm-research\acp-lab\acp_shim.py" "D:\pm-research\acp-lab\gen\gptme.toml"

## Rounds

- round 1: PASS 1, FAIL 3
- round 2: PASS 0, FAIL 4
- round 3: PASS 0, FAIL 4
- round 4: PASS 5, FAIL 0
