# ACP Adapter Lab: Full Report

Compiled 2026-11-10 from the lab's own files (result logs, `gen/` reports, plan docs, git history, scripts).
Facts were gathered by four read-only Haiku agents and assembled by Claude. **Nothing was re-run for this report.** Numbers are what the files say. Items marked ⚠ are unclear or contradictory in the sources.

## 1. Purpose

Let any agent that has no native ACP (Agent Client Protocol) be imported into Potato Workspace's custom-agent wizard, by generating an ACP adapter for it. The adapter speaks JSON-RPC 2.0 over stdio and gives the app streaming, permission cards, diffs, Stop, model/effort options and usage.

## 2. Timeline (git)

| Phase | Date | What happened |
|---|---|---|
| 1. Foundations | 2026-11-05 | `acp_shim.py` (TOML-driven shim), checker, generator, Aider definitions; creator detects native ACP, generates, checks, retries; PTY driver (pywinpty) and fake TUI; gptme found to have its own ACP (report corrected). |
| 2. Generated adapters | 11-05 to 11-06 | Model-written in-process Aider adapter (fake 16/16, real DeepSeek 12/12); stability test and fixes; generated Open Interpreter adapter (written by a Haiku agent); reply packs and a neutral adapter brief; OI passes real DeepSeek 12/12. |
| 3. Real app | 11-06 | Lab wrapper and launcher run Aider inside the real workspace app; adapter gains thoughts, edit cards, shell output, one shell ask, usage; `SHIP-PLAN.md` and `SETTINGS-CUT-PLAN.md` written. |
| 4. Shared core | 11-07 | `core/acp_core.py` (agent-independent ACP), driver protocol doc, `driver_kit.py`, first real driver (Aider), echo driver with its checks, cancel-during-ask check, late-allow-after-cancel fix. |

Uncommitted: `.aider.*` history files modified; `.aider.tags.cache.v4/` and `login-isolation/` untracked.

## 3. Architecture (as of now)

Three generations coexist:

1. **Definition shim** (`acp_shim.py`, 648 lines): one TOML per CLI, one CLI process per turn. Drivers `rule` (JSON lines), `text` (regex), `pty` (ConPTY via `pty_driver.py`), `acp` (pass-through to a native ACP agent). Cheap, declarative. Weak on permissions, diffs, usage.
2. **Whole-program generated adapters** (`gen/aider_adapter.py`, `gen/oi_adapter.py`): the model writes the full ACP adapter. Passed the checker but **failed stability** until patched. Superseded.
3. **Core + driver split** (current direction): `core/acp_core.py` (437 lines) owns turns, one answer per prompt, cancel semantics, permission asks, tool-call lifecycle, usage, options, and process-tree kill. Drivers speak a small JSON-lines protocol (`start/prompt/answer/cancel/set_option/stop` in; `capabilities/text/thought/tool_*/ask/usage/done/error` out). Drivers so far: `echo_driver.py` (58 lines), `aider_driver.py` (584 lines, imports Aider and hooks its coder/IO). `driver_kit.py` (159 lines) is the Python helper.

The creator (`acp_creator.py`, 429 lines) wraps the flow: detect native ACP, else generate a definition in up to 6 rounds graded by `check_def.py`, keep the best round, write a card.

## 4. Results

### 4.1 Adapter conformance (`check_adapter.py`, 12 probes)

| Run | Adapter | Model | Result |
|---|---|---|---|
| adapter-mock-results | Aider | mock | 12 PASS |
| adapter-mock-results-oi | Open Interpreter | mock | 12 PASS |
| adapter-real-results | not named in file | OpenRouter DeepSeek | 12 PASS |
| adapter-real-results-oi | `gen/oi_adapter.py` | DeepSeek | 12 PASS; `shell_allow` needed retry 2 of 3 (first try: no shell ask arrived) |

Probes: stream, edit, perm_deny, perm_allow, shell_deny, shell_allow, cancel (0.0 s), memory (same PID), model_switch, effort, error (JSON-RPC error, not end_turn), stdout_clean (all lines valid JSON-RPC).
Caveat from the files themselves: **model_switch and effort PASSes only show the request was accepted, not that the new value reached the model.**

### 4.2 Aider via shim, mock model (`aider-results.txt`)

19 checks, all PASS: handshake, options, streaming, history, edit + tool_call, model/effort, `-32005` while a turn runs, `-32602` for bad values, permission allow/deny for edit and shell, 401 as error, cancel with all 4 agent PIDs gone in 3.4 s. ⚠ The "b: history" check passed on text that looks like a prompt_toolkit console error, not a clear reply; the reason is not recorded.

### 4.3 Stability (`stress_adapter.py`, `stress-results.txt`)

17/17 PASS, 561 s. Soak: 200 turns, 0 errors, memory flat at 9 MB, 6 threads. 50/50 cancel storm. Cancel during stalled model, during a permission ask, with a hung shell (cmd.exe/PING.EXE killed), client gone (exit 1.7 s, no orphans), client killed abruptly (no orphans), model stream drop, 500/429/garbage/empty model errors, 1 MB line, unicode, 1,000,007-char prompt, bad input, two sessions, 20 rapid restarts, python process-tree cancel.
⚠ The file does not say which adapter or model. Other docs attribute 16/16 to Aider and 17/17 to OI, so it is probably the OI run, unconfirmed.
**`stress-results.oi.txt` shows a FAIL**: `cancel_python` "no python permission request arrived" after 70 s, while the same check passed in the other file. It is unclear if this is an older run, a partial rerun, or flakiness. **Rechecked 2026-11-10:** `stress_adapter.py --only cancel_python --replies oi --adapter gen/oi_adapter.py` passed 3 of 3 runs (cancelled in 0.02-0.03 s, no process left alive, next prompt fine). The recorded FAIL looks like a stale log from before a fix, not a current bug. Only the single scenario was rerun, not the full OI suite.

### 4.4 Per-agent creator outcomes (`gen/`)

| Agent | Native ACP? | Driver | Rounds | Result | Notes |
|---|---|---|---|---|---|
| aider (shim) | no | text | n/r | 10/0/0 | |
| aiderloop | no | text | n/r | 10/0/0 | |
| aiderblind (help text only) | no | text, no rules | n/r | 2/0/6 NC | text and cancel only |
| aiderblind2 | no | n/r | n/r | 0/2/6 | shim `proc.stdin is None` crash (`acp_shim.py:288`) |
| aider-pty | no | pty | n/r | 2/5/1 | no edit applied, ask rule never fired, cancel left PIDs alive |
| aider_adapter (whole program) | n/a | own ACP | 1 real round | 14/0/0 | round-0 "hang" was the checker using relative paths |
| oi_adapter (whole program) | n/a | own ACP | 5 | 16/0/0 | r1 9/7 (model used function-call path), r2 stray fence, r3 next prompt refused after cancel, r4 model change not reaching LLM object |
| fakenat | yes (`acp`) | acp | 0 | 10/0/0 | |
| gptme | **has own `gptme-acp.exe`** (lab detection said no; it is a separate executable, not a flag; needs the `agent-client-protocol` package, not installed in `gptme-env`) | text | 4 of 6 | **rechecked 2026-11-10: 4/1/3** (text, resume, option model, cancel PASS; failure probe FAIL; tool_call and both permissions not claimed) | shim stdin crash was already fixed in commit 3ba88bc, so rounds 2 and 3 were stale. Remaining: the failure probe (bad key ends as `end_turn` with empty error) and the resume turn's text starts with a banner line (`Using model: local/mock`), which a text-level shim cannot strip. Old report kept as `gen/gptme.report.before-recheck.json` |
| toy | no | rule | n/r | 9/0/0 | |
| toylab | no | rule | 2 of 6 | 9/0/0 | round 1 guessed wrong event keys, round 2 fixed |
| tui (fake) | no | pty | n/r | 7/0/1 | option not claimed |
| native-gemini | yes (`--acp`) | acp | 0 | handshake only | login needed |
| native-kilo | yes (`acp`) | acp | 0 | handshake only | login needed |
| native-kimi | yes (`acp`) | acp | 0 | handshake only | login needed |
| native-opencode | yes (`acp`) | acp | 0 | handshake only | login needed |
| native-copilot | no | none | stuck at round 1 | no report | VS Code copilot shim |
| native-kiro-cli | no | none | stuck at round 1 | no report | `acp` failed "home directory not found" |

(n/r = not recorded. NC = not claimed. P/F/other.)

**gptme native ACP, tried 2026-11-10:** installed `agent-client-protocol` 1.0.0 into `gptme-env` with `uv pip`. `gptme-acp.exe` then crashed in asyncio (`WinError 87` on stdout, then `WinError 6` on stdin) when stdio is an ordinary anonymous pipe, which is what `subprocess.PIPE` makes. `gptme_acp_winpipe.py` (lab, about 120 lines) swaps asyncio's pipe connect calls for thread-based transports and then runs gptme's unchanged `main()`. With it, gptme answers `initialize` correctly (protocolVersion 1, agentInfo gptme 0.36.0, auth method api-key). It then reports "No provider configured", as expected without a key. **Not yet done:** a full prompt, permission, cancel or diff run, which needs gptme pointed at the mock model; the 12-probe checker's reply packs are Aider/OI-specific (SEARCH/REPLACE edits), so gptme needs its own pack. Whether Potato Workspace's Rust side hits the same pipe crash is untested.

**gptme native ACP, behaviour test (2026-11-10, `check_gptme_native.py`, gptme 0.36.0, local mock, isolated home):**
needed `agent-client-protocol` pinned to 0.12.1 (gptme declares `>=0.11.0` with no upper bound; 1.0.0 removed `text_block`, so every prompt failed with an import error).
Result 8 PASS / 7 FAIL, and the failures are not all independent: a cancelled or errored turn left later checks tainted.

| Check | Result |
|---|---|
| initialize, session/new, text, clean text (`pineapple`, no banner), memory, stdout clean, exit on stdin close with no orphans | PASS |
| streaming | only 1 chunk for a 15-piece mock stream; gptme's 0.1 s / 50-char batching did not split it, cause not found |
| permissions | **0 permission requests in default mode.** `save new.txt` wrote the file even after the client answered reject (nothing was asked); no tool_call updates were sent. Not fully explained: the confirm callback exists in gptme but was not invoked on this path |
| shell | failed before running: gptme mapped the working folder to `/mnt/c/Users/...` (WSL-style), `WinError 3` |
| save over an existing file | `Cannot safely preserve Windows security descriptor` |
| model 401 | returned as chat text with `stopReason: cancelled`, **not** a JSON-RPC error |
| cancel | inconclusive: the turn had already finished before the cancel was sent. gptme's log shows `cancel` removes the session, and the next prompt gets `Unknown session`, so a cancel kills the session |

Also: on a cp950 console gptme's own status emoji crash its output and the turn ends as `cancelled`; `PYTHONUTF8=1` is required. Conclusion: native ACP does not mean a good ACP on Windows. A thin core layer (one answer per prompt, cancel semantics, error mapping, permission gating) is still needed in front of it. Not verified: whether the permission gap is a gptme bug or a harness artefact.

**Native ACP behind the shared core (2026-11-10):** new `drivers/acp_client_driver.py` (about 250 lines, generic) is an ACP client of any native agent and a driver of `core/acp_core.py`; `launch_native_pair.py -- <native command>` starts the pair. It maps message and thought chunks, tool calls with diffs, usage and permission requests to driver messages; on cancel it sends `session/cancel`, waits 2 s, then drops the turn and opens a fresh native session with the earlier exchanges carried as text; an agent that ends a turn as `cancelled` without a cancel is reported as an error. Same gptme test, `VIA_CORE=1 python check_gptme_native.py`:

| Check | gptme direct | gptme behind core |
|---|---|---|
| model 401 | `cancelled` + chat text | **JSON-RPC error -32000** with the agent's text |
| cancel | inconclusive | **PASS, 0.00 s** (core answers at once) |
| prompt after cancel | session destroyed | **not proven**: the replay prompt carries earlier PROBE-* markers, so the marker-driven mock answers the wrong reply; a test artefact, not evidence about replay |
| text, clean text, memory, stdout, shutdown | PASS | PASS |
| streaming (1 chunk), permissions (0 asks, files written without asking), shell (`/mnt/c` path bug), overwrite (security-descriptor error) | FAIL | **still FAIL**: these are gptme's own behaviour and cannot be fixed by the core |

Take-away: the core layer repairs protocol-level faults (errors, cancel). It cannot add missing permission gating or fix an agent's tools. For gptme specifically, a permission-less native ACP is unsafe to expose unless the wrapper sets its `auto`/`default` mode correctly or the app warns; this still needs checking against gptme's source (the `confirm` callback was not invoked on the save path).

## 4.4b The finished entry point: `acp_any.py` (2026-11-10)

`python acp_any.py "<agent command>" [--name x] [--generator "<cmd>"] [--roundtrip [--live]]` takes any agent command and prints the ACP command to run, plus a launch spec (`gen/<name>.acp.json`) and a card (`gen/<name>.acp.md`). It walks a ladder and uses the first level that works:

| Level | How it is found | What runs |
|---|---|---|
| L0 native ACP | help text hints (`acp`, `--acp`) or a sibling `<agent>-acp` executable; the `initialize` reply is verified. If the direct start fails and the agent is a Python console script, its entry point is read from the exe's embedded zip and started through `acp_winpipe.py` | `launch_native_pair.py` = shared core + `acp_client_driver.py` + the native agent |
| L2 definition | `gen/<name>.toml` exists, or `--generator` runs `acp_creator.py` (up to 6 graded rounds) | `acp_shim.py <toml>` |
| L3 plain text | always possible; `<command> <prompt>` per turn (the command must end where the prompt goes) | `acp_shim.py` with a minimal definition |
| L1 / L4 | in-process import (`drivers/`) and terminal screen reading (`pty_driver.py`) are still written by hand; not selected automatically | |

Tested: `--self-test` passes for a fake native agent (L0, round trip `end_turn`) and a plain CLI (L3, round trip `end_turn`); gptme resolves to L0 automatically (finds `gptme-acp.exe`, applies the pipe launcher, wraps it in the core). `--roundtrip` strips API key variables by default so it cannot reach a real model; `--live` passes them. (An earlier run without that filter reached a real provider and got a 401; nothing was consumed.)

Not done: automatic L1/L4 selection, a probe for flags such as `--json`/`--resume` (L2 relies on a definition file or a generator you supply), permission gating for agents that skip asks, and any Rust or Potato Workspace integration.

### 4.5 Real workspace app

Aider ran in the real Chat tab through a lab wrapper on PATH (real DeepSeek, test copy of the app, no app code changed): reply streamed, new-file permission card, shell Allow, and Stop all worked. Model/effort picker was shown but switching was not proven; Deny was not observed.

### 4.6 Negative controls

A deliberately broken auto-approve adapter failed 4 checks; deny-ignored failed 2; `stub_adapter.py` (handshake only) must fail `check_adapter.py`. The checker can catch a cheater.

### 4.7 Login isolation experiment (`login-isolation/`)

A fake Node agent shows that setting `CLAUDE_CONFIG_DIR` selects which credentials are used: account-a, account-b, signed-out, and FAIL when unset. This supports per-session isolated logins for agents run through the app. (Not committed.)

## 5. What the lab proved

- A helper agent can produce a working integration if it can test and retry, and the checker is behavioural.
- Generated in-process adapters can reach real-model 12/12 and run in the real app.
- Native ACP detection works for Gemini, Kilo, Kimi, OpenCode (handshake only, login needed).
- Splitting generic protocol logic out of agent-specific code is the right shape, because whole-program adapters failed stability.

## 6. Lessons recorded

1. A fake model must depend on its input; it once hid a bug where existing files never reached the model.
2. A checker pass is not enough: stability is a separate required test (16/16 protocol, then badly failed stability: 11/16 before fixes).
3. Dev mode hid a blank-screen bug that only a built app showed.
4. A shim bug may have caused an Aider "hang" that was blamed on help text.
5. Aider could fail its login while the shim reported a normal finish; the detector could not run npm `.cmd` commands.
6. A checker tests behaviour; it cannot prove generated code is safe. Use hash pinning (the definition fingerprint ignores extra files).
7. Helper writes a definition, not code. If the shim cannot ask permission it says so and never auto-approves.
8. Python agents need `PYTHONUNBUFFERED=1`. Claim only what the CLI help says.

## 7. Open problems and risks

| Area | Issue |
|---|---|
| Unproven | Model change and effort reaching the model; Aider update tolerance; Deny in the real app |
| Failing / unresolved | `stress-results.oi.txt` `cancel_python` FAIL; gptme final state (card vs report disagree); aider-pty (2/5/1); shim `proc.stdin is None` crash in text driver |
| Not built | Hooks and transcript reading; Node agents; real TUI scraping beyond a fake TUI; probe step to choose level; anything inside the three apps' code |
| OI quirks | One small edit asked 9 times (5 in the real run); raw Python traceback in errors; AGPL-3.0 (legal check before a paid app) |
| Safety | Model-written code and code-running agents can read outside the folder; no sandbox exists; Job-object kill only on exit |
| Detection gaps | Kiro and Copilot native ACP missed; `acp_detect` in the app has no initialize check; Add chat only works for known agents |
| Housekeeping | ~1.3 GB of test installs kept; Python-only lab |
| Report hygiene | Several gen files have no state or rounds record; `aiderblind2.toml` missing from `gen/`; result logs often omit adapter/model |

## 8. Plans on the table

- **SHIP-PLAN.md**: Step 1 reviewed adapters shipped by us (overlay source `adapter`, SHA-256 pin, agent's own Python, named key route, full-path agents, post-update recheck); Step 2 the generator (helper loop in a temp folder, checker ported to Rust with a fake model server, show-before-run approval). Level table: Python importable = in-process; Node importable = same idea (untested); closed with hooks/JSON = wrapper; closed terminal-only = text shim, no real permissions.
- **SETTINGS-CUT-PLAN.md**: unrelated UI work (cut 83 settings controls to about 20 visible).
- **Opus architecture plan (this session)**: recipes (declarative data) instead of generated code, Rust engines (JSON, text, PTY), core-level after-the-fact diffs via workspace snapshots, a probe that picks the level L0-L5, honest capability chips, drift detection with Repair, shared conformance vectors, 8 milestones and 7 experiments. Unvalidated.

## 9. Recommended next steps

1. Re-run and settle the open failures: OI `cancel_python`, gptme final state, shim stdin crash.
2. Prove model/effort reach the model (fake server records the request fields).
3. Run the cheap probe experiments in Python: can each CLI be redirected to a fake server; does PTY scraping hold up on a real TUI; is the recipe format expressive enough.
4. Move the OI adapter onto `core/` + driver, then retire whole-program adapters.
5. Only then port core and engines to Rust.

## 4.4c qodercli, nested rule paths, the probe (added later)

- `acp_shim.py` rule keys now accept dotted paths (`message.content.0.text`) in `when` and in field names.
- `probe_cli.py` + `acp_any.py --probe`: reads the help, finds a headless flag and a format flag, runs the CLI at most twice with a nonce prompt (stdin closed, TUI/idle/total timeouts, PID-tree kill, samples masked), infers rules, writes `gen/<name>.toml` and `gen/<name>.probe.json`. Tool rules are added only for Claude-style blocks and stay unverified.
- L3 now refuses when the help shows a headless flag the command lacks (it used to start qodercli's interactive UI).
- qodercli 1.1.86: the probe wrote the definition by itself (`--print -o stream-json`); `check_qodercli.py` 5/5 (text, memory, tool card, cancel 0.4 s, clean stdout). Print mode cannot ask permissions: writes are denied in default mode.
- Opus planned the probe (no code access). Cut from its plan: live resume test, permission bridge, subcommand help, fake-TUI/secret tests (not written).

### 4.4d Survey of the agents installed on this PC (no model calls)
`acp_any.py <agent>` on 10 CLIs: kilo, opencode, gemini, kimi -> L0 (handshake ok, behind the core). codex, claude -> no own ACP; known bridges (`codex-acp`, `claude-agent-acp`) not installed, hint printed; L3 refused, static scan finds `exec` / `--print`. cursor-agent, pi -> L3 refused, headless `--print` found (run `--probe`). copilot, freebuff -> L3 with a warning (no headless flag found). Bug found: PATHEXT gave `kimi.EXE`; kimi rejects its upper-case name ("'kimi' is not in list"), fixed by lower-casing the extension. Bug fixed in the probe: codex `-p` is a profile flag, not print.
Not run: a prompt through any of the L0 agents (needs their logins), `--probe` on codex/claude/cursor-agent/pi.

## 4.5 The finished product: ACP Studio (added overnight)

Enter any agent command, get an ACP adapter, a Potato Workspace definition and a chat window.

    python acp_studio.py          (or START-STUDIO.cmd)       the chat window, http://127.0.0.1:8765
    python acp_any.py "<command>" [--probe] [--text]           the same pipeline on the command line
    python acp_pack.py                                         rebuilds dist/acp_adapter.pyz (deterministic SHA-256)

What was added, against what Potato Workspace reads (study of D:/pm-workspace/packages/app/src-tauri/src/acp):
- **Real identity and sign-in**: the native agent's own initialize reply (agentInfo, authMethods incl. terminal login commands) is saved (gen/<name>.init.json) and returned by the core.
- **Model / mode / effort chips**: native `configOptions`, `models` and `modes` are mapped to core options; changes call `session/set_config_option`, `session/set_model` or `session/set_mode`. Potato reads only configOptions (categories model, mode, thought_level), so models/modes are republished as configOptions. L2 agents get a model option from the CLI's own `--list-models` (qodercli: 15 models).
- **Session-level updates**: available_commands_update (slash menu), plan, current_mode_update, config_option_update, session_info_update, usage_update (context ring), thoughts, tool cards with diffs and raw output.
- **Resume**: the core uses the native agent's session id, `session/load` / `session/resume` restore it after a restart (opencode: code word recalled after the adapter process was restarted); an unknown id is -32602 so Potato starts fresh. The id equals the agent's own, so "Open in terminal" works.
- **One-file adapter**: dist/acp_adapter.pyz (core, drivers, shim, Windows pipe launcher; modes native, shim, driver-client, winpipe), pinned by SHA-256 in dist/<name>.agent.toml (`[agent]` + `[acp]` + `[[acp.pins]]`, bare program names when PATH finds them).
- **Levels**: L0 native, L2 definition (hand-written or probed), L3 plain text only with --text, **L5 terminal only** (no headless flag found: a chat is not possible; freebuff and copilot land here, their OpenTUI screen needs a real terminal emulator).
- **Probe** (probe_cli.py, probe_options.py): reads help, finds headless/format/resume flags, runs the CLI at most twice with a nonce, infers rules from JSON lines (nested paths), adds a model/effort option, writes gen/<name>.toml. Guards: stdin closed, TUI escape codes, first-byte / idle / total timeouts, PID-tree kill, secrets masked, no login/logout or bypass flag.
- **Fixes found on the way**: PATHEXT upper-case `kimi.EXE` made kimi fail its own agent-name check; late chunks of a replaced session leaked into the next turn (updates are now filtered by session id); a missing program or a bad quote no longer creates an adapter; a dead adapter fails fast instead of hanging an hour.

Tests (all local, no or tiny model cost): acp_any --self-test, check_studio 19/19, check_edges 8/8, check_probe 14/14, check_echo 11/11, check_qodercli 5/5.
Real-agent runs: opencode (tool card, 39 slash commands, usage ring, thoughts, restore), kimi (L0, sign-in needed: the window shows `kimi login`), kilo (L0, 450 models), gemini (L0, this account refused by Google: the message reaches the window), qodercli (L2 probed, model switch, cancel 0.4 s).

Not done / limits: images and audio are not forwarded (resource links become text); steering and async-task panels are not mapped; permission asks exist only where the agent asks (print-mode CLIs deny writes instead of asking); the Potato definition was written to the documented schema but not loaded into the app; no Rust port.
