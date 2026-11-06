# Driver protocol (core <-> driver)

The core (`acp_core.py`) starts the driver as a child process, one per ACP session, and talks to it
over the driver's stdin and stdout. Each message is one JSON object on one line, UTF-8 or ASCII
with `\u` escapes. Every message has a field `t` (the type). The driver's stderr goes to the core's
stderr: use it for logs. A driver writes nothing but protocol lines to stdout. Lines that are not
JSON are ignored. Unknown types and unknown fields are ignored on both sides.

A driver can be written in any language: read lines, parse JSON, write lines, flush after each.

## Core to driver

| `t` | fields | meaning |
| --- | --- | --- |
| `start` | `cwd` | First message. Create the agent for this session folder, then send `capabilities`. |
| `prompt` | `turn` (int), `text` | Run one turn. Every later message about it carries the same `turn`. Prompts never overlap, except that an older cancelled turn may still be winding down. |
| `answer` | `ask`, `allow` (bool) | The client's answer to an `ask`. |
| `cancel` | `turn` | The turn is over for the client. Stop work quickly, stop its child processes, treat every open `ask` of it as denied and stop waiting. Send `done` when finished. The core drops everything the turn sends after this and never sends `answer` for its asks. |
| `set_option` | `id`, `value` | A config option changed. The core already checked the value and never sends this during a turn. No reply. |
| `stop` | none | Stop every child process you started and exit. Also treat end of stdin as `stop`. |

## Driver to core

| `t` | fields | meaning |
| --- | --- | --- |
| `capabilities` | flags below | Reply to `start`. Sent once, before any turn. |
| `text` | `turn`, `text` | A piece of the answer. |
| `thought` | `turn`, `text` | A piece of reasoning. |
| `tool_start` | `turn`, `id`, `title`, `kind`, `path`?, `input`? | A tool call begins. `kind` is an ACP kind (`edit`, `execute`, `read`, `other`...). `path` becomes the location of every update of this tool. |
| `tool_output` | `turn`, `id`, `text` | More output for the tool. Appended. Optional. |
| `tool_end` | `turn`, `id`, `status` (`completed` or `failed`), `diff`?, `text`?, `exit`? | The tool finished. `diff` is `{path, old, new}` (`old` null for a new file). `text` replaces the output so far. `exit` is an exit code. |
| `ask` | `turn`, `ask` (unique id), `title`, `kind` (`edit`, `execute`...) | Ask the client for permission. Wait for `answer` or `cancel`. |
| `usage` | `turn`, `used`, `size` | Tokens in the context now, and the context size. Only send real numbers. |
| `done` | `turn`, `stop` (`end_turn` default, or `cancelled`) | The turn ended. Exactly one `done` or `error` per turn, including cancelled turns. |
| `error` | `turn`, `message` | The turn failed. The client gets a JSON-RPC error with this message, never `end_turn`. Never put keys or secrets in it. |

## `capabilities`

```json
{"t":"capabilities","streaming":true,"permissions":true,"diffs":true,"cancel":true,
 "usage":false,"thoughts":false,
 "options":[{"id":"model","name":"Model","category":"model","current":"a",
             "values":["a","b"]}]}
```

- `streaming`: sends `text` as it is produced, not once at the end.
- `permissions`: sends `ask` before changing files or running commands.
- `diffs`: sends `diff` in `tool_end` for file edits.
- `cancel`: stops work on `cancel`. If false, the core still answers the client at once and drops the
  stale turn, but the driver keeps running it.
- `usage`: sends `usage`. `thoughts`: sends `thought`.
- `options`: config options the client may change (a select each). `values` are strings or
  `{value, name}`. The core lists them in `session/new`, checks changes, and sends `set_option`.

Flags are declarations. A checker uses them to decide which protocol checks apply to a driver.

## What the core guarantees

- The client gets exactly one answer per prompt (the driver's `done` or `error`, or `cancelled` from
  the core, whichever comes first). Later messages of that turn are dropped.
- After a cancel the client gets no more updates from that turn and no asks. A client answer that
  arrives after the cancel is discarded.
- Updates are sent in order, and never after the answer to their prompt.
- One live driver per session. When it exits, open turns get an error and later prompts fail.
- On stop (client closed stdin) the core sends `stop`, waits 3 s, then kills the driver's process
  tree by PID.

## Python helper

`core/driver_kit.py` is an optional helper for drivers written in Python: the message loop, turn registry, cancel (flag, child process trees, open asks), asks and stop. It is not part of the protocol.
