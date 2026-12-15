# acp-lab

Give it any agent command (for example `opencode acp`, `qodercli`, `freebuff`). It works out how to talk to it and exposes it as an **ACP** (Agent Client Protocol) server, so it can be imported into a client such as Potato Workspace as a custom agent. It also ships a local chat window (ACP Studio) to try the result.

> Research code, not a product. Tested on Windows 11 with Python 3.14. It has not been exercised inside Potato Workspace itself; the generated definition follows the documented schema and parses, nothing more.

## Quick start

```powershell
python acp_studio.py          # or double-click START-STUDIO.cmd
```

Open http://127.0.0.1:8765, enter an agent command, press Create. You get a chat window with model/mode/effort chips, thoughts, tool cards, plans, permission prompts, slash commands, cancel, and a Potato Workspace agent definition you can copy.

Command line only:

```powershell
python acp_any.py "opencode acp"            # pick a level, write dist/<name>.agent.toml
python acp_any.py "qodercli" --probe        # live probe: up to 2 real model calls, you opt in
python acp_any.py "some-tui" --text         # force plain-text mode (L3)
python acp_any.py --self-test
```

## How it picks a level

| Level | Meaning |
|-------|---------|
| L0 | The agent already speaks ACP. Wrapped by the core with `drivers/acp_client_driver.py` so options, restore and permissions behave uniformly. |
| L2 | A definition (TOML) tells `acp_shim.py` how to run a headless CLI (`-p`, JSON output, rules for events). Hand-written or written by `--probe`. |
| L3 | Plain text in, text out. Only with `--text`. |
| L5 | Terminal only: no ACP, no headless flag. Exported as a terminal definition; Studio refuses to open it as a chat. |

Known bridges (codex, claude) are reported as hints; they are not installed by this repo.

## Layout

| Path | What |
|------|------|
| `acp_any.py` | entry point, level ladder |
| `acp_studio.py`, `studio/index.html` | local server and chat UI |
| `core/` | agent-independent ACP server and driver protocol (`core/DRIVER-PROTOCOL.md`) |
| `drivers/` | per-agent drivers |
| `acp_shim.py`, `probe_cli.py`, `probe_options.py` | definition runner and CLI probe |
| `acp_pack.py` | builds `dist/acp_adapter.pyz` (deterministic, SHA-256 pinned) and the Potato definition |
| `acp_client.py` | threaded ACP client used by Studio and tests |
| `check_*.py` | tests; only a fake mock model is used |
| `fakes/` | fake CLIs for tests (the fake `sk-...` token is deliberate, it tests masking) |
| `gen/`, `dist/` | generated records from runs against real installed agents |
| `LAB-REPORT.md`, `ACP-STUDIO-REPORT.html` | findings and the final report |

## Tests

```powershell
python check_studio.py; python check_edges.py; python check_probe.py; python check_qodercli.py; python check_echo.py; python acp_any.py --self-test
```

Requires `agent-client-protocol<1` (0.12.1) for some checks. No real API keys are used.

## Safety

- Probes strip variables matching `KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL` unless `--live`.
- Permission-bypass flags (`--dangerously-*`) are recorded but never enabled automatically.
- Processes are killed by PID tree only. There is no sandbox: an agent you wrap can do whatever it can do normally.
- Studio listens on 127.0.0.1 only and checks Host/Origin.

## Known limits

- Agents that never ask for permission still never ask; print-mode CLIs deny writes instead of asking.
- Images, audio and mid-turn steering are not forwarded.
- Full-screen TUIs without a headless mode (freebuff, copilot here) are L5 only; no screen reading.
- Generated files under `gen/` and `dist/` contain absolute paths from the author's machine.
- Windows-first; other platforms untested.

## License

MIT, see `LICENSE`.
