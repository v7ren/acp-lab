# Task: write one shim definition for the CLI `D:/pm-research/acp-lab/gptme-env/venv/Scripts/gptme.exe`

You write a TOML definition for `acp_shim.py`. Output only one file, `D:\pm-research\acp-lab\gen\gptme.toml`. Nothing else. No prose in the file.

## Rules

- `shim.argv` must start with the CLI command exactly as given: `D:/pm-research/acp-lab/gptme-env/venv/Scripts/gptme.exe`. Use `{dir}` for the folder of the definition when the program lives next to it.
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

### `D:/pm-research/acp-lab/gptme-env/venv/Scripts/gptme.exe --help`

````
Usage: gptme [OPTIONS] [PROMPTS]...

  gptme is a chat-CLI for LLMs, empowering them with tools to run shell
  commands, execute code, read and manipulate files, and more.

  If PROMPTS are provided, a new conversation will be started with it. PROMPTS
  can be chained with the '-' separator.

  Examples:
    gptme "hello"                              Start a conversation
    gptme "fix TODOs" main.py                  Include file or URL in context
    gptme "review" github.com/org/repo/pull/1  Include a GitHub PR in context
    gptme --tools none "what is 2+2"           No tools, just chat
    gptme -t read-only "summarize this repo"   Read files only; no writes or execution
    gptme -t patch,save "fix typo" main.py     Only specific tools (comma-separated)
    gptme -t +subagent "plan a refactor"       Default tools + subagent
    gptme -t=-browser "summarize code"         Default tools minus browser
    gptme --context files "do task"             Skip context_cmd, keep project files

  Available tools:
    append, autocommit, autocompact, chats, choice, clarify, complete,
    computer, convert, elicit, form, gh, hashline_edit, ipython, lessons, mcp,
    memory, morph, patch, patch_many, progress, read, recall,
    request_tool_change, restart, save, shell, subagent, todo, vent, vision,
    watch

  The interface provides /commands during a conversation:
  Available commands:
    /undo         Undo the last action
    /backtrack    Rewind conversation to a checkpoint or message index
    /log          Show the conversation log
    /checkpoint   Manage workspace checkpoints
    /edit         Edit the conversation in your editor
    /rename       Rename the conversation
    /fork         Create a copy of the conversation
    /delete       Delete a conversation by ID (alias: /rm)
    /summarize    Summarize the conversation
    /replay       Replay tool operations
    /export       Export conversation as HTML
    /model        Show or switch the current model
    /models       List available models
    /tokens       Show token usage and costs (alias: /cost)
    /context      Show context token breakdown
    /tools        Show available tools
    /commit       Ask assistant to git commit
    /compact      Compact the conversation
    /impersonate  Impersonate the assistant
    /plugin       Manage plugins
    /clear        Clear the terminal screen
    /setup        Setup gptme with completions and configuration
    /doctor       Run system diagnostics
    /restart      Restart gptme, or switch interface: /restart [cli|tui|web]
    /help         Show this help message
    /exit         Exit the program
  
  Keyboard shortcuts:
    Ctrl+X Ctrl+E  Edit prompt in your editor
    Ctrl+J         Insert a new line without executing the prompt

  Subcommand shortcuts:
    gptme search QUERY      Search conversation logs (alias for gptme-util chats search)
    gptme chats [args]      Any gptme-util subcommand works directly (chats, tools, skills, ...)
    gptme <cmd> [args]      gptme-util subcommand or gptme-<cmd> binary, in that order
    (installed gptme-* binaries in PATH are listed at the bottom of this help)

  Utilities:
    gptme tools list        List all tools and their availability
    gptme tools info TOOL   Show detailed tool instructions/examples
    gptme skills list       List discoverable skills in the current workspace
    gptme skills show NAME  Show a skill or lesson by name
    gptme chats list        List past conversations
    gptme chats search Q    Search conversations for query (full options)
    gptme chats send ID MSG Queue a prompt for a running chat from another terminal
    gptme chats rename      Rename a conversation
    gptme models list       List available models
    gptme snapshot list     List workspace snapshots outside a session
    gptme context index     Index project files for RAG
    gptme llm generate      Direct LLM generation without chat

  Run 'gptme-util --help' for all utility commands.

Options:
  --name TEXT                     Conversation ID (used to resume). Defaults
                                  to a random name.
  -m, --model TEXT                Model to use, e.g. openai/gpt-5.6-sol,
                                  anthropic/claude-sonnet-5-5. If only
                                  provider given then a default is used.
  -w, --workspace DIRECTORY       Path to workspace directory, or '@log' to
                                  use the log directory.
  --agent-path DIRECTORY          Path to agent workspace directory.
  -r, --resume                    Load the most recent conversation in this
                                  workspace. Use --name ID to select one.
  -y, --no-confirm                Skip all confirmation prompts.
  -n, --non-interactive           Non-interactive mode. Implies --no-confirm.
  --output-format [text|json]     Output format for non-interactive mode.
                                  'json' emits one JSON object per line on
                                  stdout.
  --system TEXT                   System prompt [full|full-
                                  noexamples|short|<custom>]. Defaults to
                                  'full', or the value of `system` in
                                  gptme.toml [prompt] if set. 'full-
                                  noexamples' omits tool examples (~40% token
                                  reduction).
  -t, --tools TOOL                Tools to allow. Comma-separated or repeated.
                                  Use '+tool' to add to defaults (e.g., '-t
                                  +subagent'). Use '-tool' to exclude from
                                  defaults (e.g., '-t=-browser'). Use 'none'
                                  to disable all tools. Supports .py file
                                  paths for custom tools (e.g., '-t
                                  path/to/tool.py'). See 'Available tools'
                                  above for the list.
  --agent-profile TEXT            Agent profile to use. Profiles provide
                                  system prompts, tool access hints, and
                                  behavior rules. Use 'gptme-util profile
                                  list' to see available profiles.
  --tool-format [markdown|xml|tool]
                                  Tool format to use.
  --prune-tool-output / --no-prune-tool-output
                                  Use a summary model to keep only the
                                  relevant lines from large shell/read tool
                                  outputs.
  --stream / --no-stream          Stream responses
  --show-hidden                   Show hidden system messages.
  --show-prompt-stats             Show startup system-prompt token stats for
                                  the current configuration and exit.
  -v, --verbose                   Show verbose output.
  --version                       Show version. With -v/--verbose, show full
                                  configuration info.
  --version-json                  Show version info as JSON (machine-readable,
                                  for scripting).
  --profile                       Enable profiling and save results to gptme-
                                  profile-{timestamp}.prof
  --context-budget FLOAT          Compaction threshold as a window fraction
                                  (0<x≤1) or absolute tokens (>1).
  --context [all|files|cmd]       Context to include (default: all). Comma-
                                  separated or repeated. Tools and agent
                                  config (--agent-path) are always included.
  --no-workspace                  Skip all workspace context (prompt files and
                                  context_cmd). Tools and agent config are
                                  still included.
  --allow-hosts TEXT              Comma-separated hostnames the agent may
                                  access via web tools (e.g.
                                  'github.com,*.googleapis.com'). Default:
                                  unrestricted. Wildcard subdomains supported.
  --help                          Show this message and exit.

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

## Feedback from the last check

The previous definition was checked. Fix these, and keep the parts that passed.

- FAIL text: stop=None err={'message': "no reply to request 3 within 60s. HINT: output stopped after 'Goodbye! (resume with: gptme --name 2026-11-04-skipping-orange-starfish)'"}
  Output tail:
  ```
  ": {"sessionId": "sess_72a52f3f9fa4", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\r"}}}}
  {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess_72a52f3f9fa4", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\r\nGoodbye! (resume with: gptme --name 2026-11-04-skipping-orange-starfish)\r\n"}}}}
  --- shim and agent stderr ---
      ~~~~~~~~~~~~~~~~~^^^^^^^^^^
    File "C:\Program Files\Python314\Lib\threading.py", line 1023, in run
      self._target(*self._args, **self._kwargs)
      ~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
    File "D:\pm-research\acp-lab\acp_shim.py", line 289, in run_text_turn
      proc.stdin.close()
      ^^^^^^^^^^^^^^^^
  AttributeError: 'NoneType' object has no attribute 'close'
  ```
- FAIL resume: stop=None err={'code': -32005, 'message': 'busy'} text=''
  Output tail:
  ```
  essage_chunk", "content": {"type": "text", "text": "\r"}}}}
  {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess_72a52f3f9fa4", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\r\nGoodbye! (resume with: gptme --name 2026-11-04-skipping-orange-starfish)\r\n"}}}}
  {"jsonrpc": "2.0", "id": 4, "error": {"code": -32005, "message": "busy"}}
  --- shim and agent stderr ---
      ~~~~~~~~~~~~~~~~~^^^^^^^^^^
    File "C:\Program Files\Python314\Lib\threading.py", line 1023, in run
      self._target(*self._args, **self._kwargs)
      ~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
    File "D:\pm-research\acp-lab\acp_shim.py", line 289, in run_text_turn
      proc.stdin.close()
      ^^^^^^^^^^^^^^^^
  AttributeError: 'NoneType' object has no attribute 'close'
  ```
- FAIL option model: values=['local/mock'] local/mock: set={'code': -32005, 'message': 'busy'} stop=None err={'code': -32005, 'message': 'busy'}
  Output tail:
  ```
  4", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\r\nGoodbye! (resume with: gptme --name 2026-11-04-skipping-orange-starfish)\r\n"}}}}
  {"jsonrpc": "2.0", "id": 4, "error": {"code": -32005, "message": "busy"}}
  {"jsonrpc": "2.0", "id": 5, "error": {"code": -32005, "message": "busy"}}
  {"jsonrpc": "2.0", "id": 6, "error": {"code": -32005, "message": "busy"}}
  --- shim and agent stderr ---
      ~~~~~~~~~~~~~~~~~^^^^^^^^^^
    File "C:\Program Files\Python314\Lib\threading.py", line 1023, in run
      self._target(*self._args, **self._kwargs)
      ~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
    File "D:\pm-research\acp-lab\acp_shim.py", line 289, in run_text_turn
      proc.stdin.close()
      ^^^^^^^^^^^^^^^^
  AttributeError: 'NoneType' object has no attribute 'close'
  ```
- FAIL cancel: stop=None err={'code': -32005, 'message': 'busy'} pids=[138388] alive=[]
  Output tail:
  ```
   "text", "text": "\r\nGoodbye! (resume with: gptme --name 2026-11-04-skipping-orange-starfish)\r\n"}}}}
  {"jsonrpc": "2.0", "id": 4, "error": {"code": -32005, "message": "busy"}}
  {"jsonrpc": "2.0", "id": 5, "error": {"code": -32005, "message": "busy"}}
  {"jsonrpc": "2.0", "id": 6, "error": {"code": -32005, "message": "busy"}}
  {"jsonrpc": "2.0", "id": 7, "error": {"code": -32005, "message": "busy"}}
  --- shim and agent stderr ---
      ~~~~~~~~~~~~~~~~~^^^^^^^^^^
    File "C:\Program Files\Python314\Lib\threading.py", line 1023, in run
      self._target(*self._args, **self._kwargs)
      ~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
    File "D:\pm-research\acp-lab\acp_shim.py", line 289, in run_text_turn
      proc.stdin.close()
      ^^^^^^^^^^^^^^^^
  AttributeError: 'NoneType' object has no attribute 'close'
  ```


Write the file now: `D:\pm-research\acp-lab\gen\gptme.toml`.
