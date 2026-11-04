# native-gemini: ACP card

- Source CLI: `C:/Users/Ren-pc/AppData/Roaming/npm/gemini.CMD`
- Mode: **native ACP**. The CLI speaks ACP itself; the shim only relays it.
- Rounds used: 0 of 6
- Definition: `gen/native-gemini.toml`
- Checked: no mock, handshake only (real agent, needs login)
- Totals: PASS 1, FAIL 0, NOT CLAIMED 0, NOT TESTED 8

## Capabilities

| Capability | Status | Note |
|---|---|---|
| handshake | REAL | result={'protocolVersion': 1, 'authMethods': [{'id': 'oauth-personal', 'name': 'Log in with Google', 'description': 'Log in with your Google account'} |
| text | NOT TESTED | real agent: only the handshake ran (needs login) |
| resume | NOT TESTED | real agent: only the handshake ran (needs login) |
| tool_call | NOT TESTED | real agent: only the handshake ran (needs login) |
| option | NOT TESTED | real agent: only the handshake ran (needs login) |
| permission allow | NOT TESTED | real agent: only the handshake ran (needs login) |
| permission deny | NOT TESTED | real agent: only the handshake ran (needs login) |
| cancel | NOT TESTED | real agent: only the handshake ran (needs login) |
| failure | NOT TESTED | real agent: only the handshake ran (needs login) |

## Adapter-style extras missing

- `sessionCapabilities`: list and fork sessions

## How to use

ACP client command (one agent process per shim, the shim relays lines unchanged for native agents):

    python "D:\pm-research\acp-lab\acp_shim.py" "D:\pm-research\acp-lab\gen\native-gemini.toml"

The CLI's own ACP server: `C:/Users/Ren-pc/AppData/Roaming/npm/gemini.CMD acp` (or the flag the native record names).
