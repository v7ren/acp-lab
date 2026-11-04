# Task: write one shim definition for the CLI `C:/Users/Ren-pc/AppData/Local/Kiro-Cli/kiro-cli.EXE`

You write a TOML definition for `acp_shim.py`. Output only one file, `D:\pm-research\acp-lab\gen\native-kiro-cli.toml`. Nothing else. No prose in the file.

## Rules

- `shim.argv` must start with the CLI command exactly as given: `C:/Users/Ren-pc/AppData/Local/Kiro-Cli/kiro-cli.EXE`. Use `{dir}` for the folder of the definition when the program lives next to it.
- Claim only what the help text below says the CLI supports. Every claim becomes a probe.
- Use `permission = "none"` if you are not sure the CLI asks for permission.
- Do not run the CLI with a real model, a real key, or a real account. Do not write keys.
- Use only keys listed in the guide.

## Definition guide

# ACP shim definition guide

A definition is one TOML file. `acp_shim.py <def.toml>` reads it and speaks ACP (JSON-RPC 2.0, one object per line on stdio) to a client, and runs one CLI process per turn. Nothing in the shim knows any agent name; everything comes from the file.

## Placeholders

| Where | Placeholders |
|---|---|
| `argv`, `prompt_args`, `resume_args`, `env` values | `{dir}` folder of the definition file, `{cwd}` session working folder, `{session}` see below |
| `prompt_args` | `{prompt}` the turn's text (default `prompt_args = ["{prompt}"]`) |
| option `args` | `{value}` the chosen value, after `map` |
| `text_rule` name and input | `{1}`, `{2}` ... regex groups of the matched line |
| option `values`, `default`, `env` | `{env:NAME}` parent environment value (empty when unset). Option values only: `env` values and `argv` do not expand `{env:...}` |

`{session}` means the agent's own session id in the `rule` driver (taken from a `session_id` rule). In the `text` driver the shim has no agent id, so `{session}` there is the shim's session id, which the agent does not know. Do not use it in `text` driver resume args.

## `[agent]` (informational)

`id`, `label`: names for humans. The shim does not read them.

## `[shim]` keys

| Key | Type | Meaning |
|---|---|---|
| `driver` | `"rule"` (default) or `"text"` | How output is read. See the two examples. |
| `argv` | list of strings | Command for every turn. First token must be the CLI command. |
| `prompt_args` | list | Added after the options. Default `["{prompt}"]`. |
| `resume_args` | list | Added on turns after the first, once the agent has an id (`rule`) or after one turn (`text`). |
| `env` | table | Extra environment for each turn. The parent environment is inherited. |
| `permission` | string | Reported to the client as `_meta.permission` at `initialize`. Use `"ask"` when the CLI asks for permission and the shim should ask the client. Otherwise `"none"`. |
| `rule` | array of tables | `rule` driver only. Maps one JSON event per line. |
| `text_rule` | array of tables | `text` driver only. Turns a matching line into a tool call. |
| `ask_rule` | array of tables | `text` driver only. Answers a prompt the CLI shows without a newline. |
| `fail_rule` | array of tables | Both drivers. A matching output line ends the turn with a JSON-RPC error. |
| `option` | array of tables | Settings the client can change. Each chosen value adds `args` to the next turn. |

### `[[shim.rule]]` (driver `rule`)

Each output line is parsed as JSON. The first rule whose `when` matches every key/value exactly is used. Other keys in the rule name fields of the JSON object (the value is the field name).

| `emit` | Fields | Effect |
|---|---|---|
| `session_id` | `id` | Remembers the agent's session id for `{session}` and `resume_args` |
| `text` | `text` | Sends a text chunk |
| `tool_start` | `id`, `name`, `input` | Starts a tool call (`input` is shown as raw input) |
| `tool_end` | `id`, `output` | Completes that tool call |
| `ask` | `id`, `question`, optional `answer_yes`, `answer_no` | Asks the client for permission and writes the answer to the agent's stdin. With `answer_yes`/`answer_no` (strings, for example `"go\n"`), the agent gets that exact text. Without them, the agent gets `{"allow": true}` or `{"allow": false}` as a JSON line. |
| `done` | none | The turn ends with `end_turn` |

### `[[shim.text_rule]]` (driver `text`)

`match` is a regex run on each complete output line. Each match sends a finished tool call. `name` and `input` may use `{1}`... The tool call has `_meta.source = "scraped"`.

### `[[shim.ask_rule]]` (driver `text`)

`match` is a regex run on the unfinished tail of output (a prompt with no newline yet). The client is asked once per prompt. The agent gets `answer_yes` or `answer_no` (strings, for example `"y\n"`).

### `[[shim.fail_rule]]` (both drivers)

`match` is a regex. In the `text` driver it runs on complete lines. In the `rule` driver it runs on every raw line. A match ends the turn with a JSON-RPC error that contains the line.

### `[[shim.option]]`

| Key | Meaning |
|---|---|
| `id`, `name`, `category` | The client shows these. `category` is free text, for example `"model"`. |
| `values` | Allowed values. Empty strings are dropped. |
| `default` | Starting value. Must be in `values`, else the first value is used. |
| `args` | Added to the turn's argv. `{value}` is replaced by the value, or by `map[value]`. |
| `skip` | A value that adds no args at all. |
| `map` | Table, value to the text shown in `args`. Example: `map = { code = "diff" }`. |

## Example: driver `text` (plain text output)

```toml
[agent]
id = "example-text"
label = "Example plain-text CLI"

[shim]
driver = "text"
permission = "ask"
argv = ["example_cli", "--plain", "--cwd", "{cwd}"]
prompt_args = ["--message", "{prompt}"]
resume_args = ["--continue"]

[[shim.ask_rule]]
match = '\(y/n\)\s*$'
answer_yes = "y\n"
answer_no = "n\n"

[[shim.fail_rule]]
match = 'Error: unauthorized'

[[shim.text_rule]]
match = 'Wrote (.+)$'
name = "write {1}"
input = {path = "{1}"}
```

## Example: driver `rule` (NDJSON output)

```toml
[agent]
id = "example-rule"
label = "Example NDJSON CLI"

[shim]
argv = ["python", "{dir}/example_cli.py", "run", "--events"]
prompt_args = ["--say", "{prompt}"]
resume_args = ["--thread", "{session}"]
permission = "ask"

[[shim.rule]]
when = {kind = "hello"}
emit = "session_id"
id = "thread"

[[shim.rule]]
when = {kind = "say"}
emit = "text"
text = "body"

[[shim.rule]]
when = {kind = "need"}
emit = "ask"
id = "ref"
question = "text"
answer_yes = "go\n"
answer_no = "stop\n"

[[shim.rule]]
when = {kind = "bye"}
emit = "done"

[[shim.fail_rule]]
match = '"kind": "oops"'

[[shim.option]]
id = "depth"
name = "Depth"
category = "thought_level"
values = ["1", "2"]
default = "1"
args = ["--depth", "{value}"]
```

## Example: option with `map` and `skip`

```toml
[[shim.option]]
id = "mode"
name = "Mode"
category = "mode"
values = ["default", "plan", "edit"]
default = "default"
args = ["--mode", "{value}"]
skip = "default"
map = { edit = "auto-edit" }
```

## Checklist for a new definition

1. `argv[0]` is the CLI command you were given, with `{dir}` if it lives next to the file.
2. Only claim what the CLI's help says. Every claim (a `resume_args`, a `rule`, a `fail_rule`, `permission = "ask"`) becomes a probe in `check_def.py`.
3. If unsure whether the CLI asks for permission, use `permission = "none"`.
4. Use no keys, tokens, or real model names in the file. Use `{env:NAME}` for values from the parent environment.
5. Output only the TOML file.

## Practical tips

- The shim has no terminal. Use flags that turn off first-run checks, update checks, browsers, git prompts and colour.
- If the agent asks anything and `permission` is not "ask", its stdin is empty, so it may stop or take a default.
- If output arrives only at the end, set env to unbuffer it. A Python-based agent needs `PYTHONUNBUFFERED = "1"`.
- `resume_args` are added from the second turn on. `{cwd}` and `{session}` work in args.
- If help shows a model or effort flag, add a `[[shim.option]]` for it. `{env:NAME}` reads a value from the environment.

## Driver `acp` (native ACP agents)

Use it when the CLI speaks ACP itself (`<cli> acp`, `--acp`, or `--experimental-acp`). `acp_creator.py` writes this kind of definition when it finds one.

```toml
[agent]
id = "example-native"
label = "Example CLI with its own ACP server"

[shim]
driver = "acp"
argv = ["example_cli", "acp"]
```

- The shim starts the agent's ACP server once per shim and relays lines unchanged both ways. Nothing is translated, so no `rule`, `text_rule`, `ask_rule`, `fail_rule` or `option` keys are needed: the agent's own answers pass through.
- Its stderr goes to the shim's stderr with an `agent:` prefix. The shim exits when the agent exits.
- `argv` must start with the CLI command, as for every driver. Use `{dir}` and `{env:NAME}` as elsewhere.
- `check_def.py` on a real agent runs only the handshake (`initialize`), and marks the other probes NOT TESTED because they need a login. Only `fake_native_agent.py` with `--mock` runs every probe.

## CLI help

### `C:/Users/Ren-pc/AppData/Local/Kiro-Cli/kiro-cli.EXE --help`

````
The Kiro CLI

Usage: kiro-cli.EXE [OPTIONS] [COMMAND]

Commands:
  agent       Manage agents
  chat        AI assistant in your terminal
  login       Log in to Kiro
  logout      Log out of Kiro
  whoami      Print info about the current login session
  profile     Show the profile associated with this idc user
  settings    Customize appearance & behavior
  diagnostic  Run diagnostic tests
  issue       Create a new Github issue
  crew        Launch Kiro Crew, installing it if it is not already installed
  mcp         Model Context Protocol (MCP)
  powers      Manage Powers (install and uninstall plugins)
  update      Check for and install updates
  serve       Start a persistent WebSocket server for the v3 engine
  help        Print this message or the help of the given subcommand(s)

Options:
  -v, --verbose...              Increase logging verbosity
      --tui                     Launch chat in TUI mode
      --legacy-ui               Launch chat in legacy UI mode [aliases: --classic]
      --v3                      Launch the next generation Kiro agent
      --v2                      Use the V2 agent engine (the pre-3.0 default)
  -r, --resume                  Resume the most recent conversation from this directory
      --resume-id <SESSION_ID>  Resume a specific conversation by session ID
      --resume-picker           Interactively select a conversation to resume from this directory
                                [aliases: --list]
      --cloud                   Run this session in a cloud sandbox, shorthand for `chat --cloud`
      --repo <REPO>             Repository to open in a cloud session, shorthand for `chat --repo`
  -h, --help                    Print help
  -V, --version                 Print version

````

## Example definition (fake.toml)

````toml
[agent]
id = "fake"
label = "Fake agent (lab only)"

[shim]
argv = ["python", "{dir}/fake_agent.py"]
resume_args = ["--resume", "{session}"]

[[shim.rule]]
when = {type = "session"}
emit = "session_id"
id = "id"

[[shim.rule]]
when = {type = "delta"}
emit = "text"
text = "text"

[[shim.rule]]
when = {type = "tool_start"}
emit = "tool_start"
id = "id"
name = "name"
input = "input"

[[shim.rule]]
when = {type = "tool_end"}
emit = "tool_end"
id = "id"
output = "output"

[[shim.rule]]
when = {type = "ask"}
emit = "ask"
id = "id"
question = "question"

[[shim.rule]]
when = {type = "done"}
emit = "done"
````

Write the file now: `D:\pm-research\acp-lab\gen\native-kiro-cli.toml`.
