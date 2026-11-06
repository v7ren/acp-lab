# Shipping generated ACP adapters

Status: plan only, nothing built. Written 2026-11-06. Paths are under `D:\pm-workspace\packages\app\src-tauri\src`.

## The goal

A person installs a CLI agent with no ACP, clicks **Add chat (ACP)**, and gets the Chat tab with streaming, permission cards and Stop.

## What we proved

- Aider ran in the real Chat tab through a generated adapter, with no adapter or app code changed.
- Two very different agents passed the same brief and checks. Both also needed the stability test.
- It only ran through a lab wrapper on PATH. Nothing below exists in the app yet.

## Recommendation

Ship in two steps. **First a reviewed adapter we ship ourselves, then the generator.** Reviewed adapters need the app plumbing but not the risky part: running model-written code on a user's PC. If the plumbing is right, the generator only adds a new source of adapters.

## Step 1: reviewed adapters

1. **New overlay source `adapter`** in `acp/overlay.rs`, next to command, registry and bridge. It stores the adapter folder, a SHA-256, and the agent version it was tested on.
2. **Reuse the pin check.** `acp/pin.rs:50` already re-checks a file hash before each start. Registry adapters already live in `<app data>\acp\adapters`, so use the same place.
3. **Use the agent's own Python.** The adapter imports the agent's code, so it must run in the agent's install. Find that Python from the agent's program, for example the launcher in its venv. Nothing to bundle. The app builds this command itself, as it does for registry and bridge (`overlay.rs:234`), so the interpreter rule stays closed for user-typed commands.
4. **Pass keys to the adapter.** Today no key reaches an ACP child from Keys settings (`acp/config.rs:401`, `secrets.rs`). Add a named route: the adapter lists which keys it needs, the person approves them, and only those are passed.
5. **Find agents outside PATH.** Windows PATH comes from the registry (`shell_env.rs:263`). Allow a full path in the adapter entry.
6. **Recheck after updates.** When an agent updates, run a short check. If it fails, the chat turns off with a clear reason and the terminal stays available. The app already notices version changes (canary).

Done when: Aider installed the normal way gets a chat from one click, on a clean Windows user account, with no lab files.

## Step 2: the generator

1. **Helper agent loop.** `wizard/ask.rs:39` runs one read-only turn, which is not enough. Add a mode that may write only in a temp folder and run the checker, for up to 5 rounds. It uses the person's own installed agent and login, so it costs their usage. Show that before starting.
2. **Port the checker to Rust.** It needs a fake model server and the existing ACP client. Both the protocol and stability tests must pass: one adapter passed protocol 16 of 16, then failed stability badly.
3. **Fake model must depend on input.** That rule caught a real bug the old fake hid. Keep the marker rule, and keep the "broken on purpose" tests.
4. **Show before running.** After it passes, the person sees what the adapter does and approves. The hash is pinned, so any later change needs a new approval.

Done when: a Python agent the lab never saw gets a working chat from one click.

## Safety

- A generated adapter is model-written code running with the person's rights. The checker tests behaviour, so it can't prove the code is safe.
- The app has no sandbox today. `acp/job.rs` only kills child processes on exit.
- Agents that run code can read outside the project. Open Interpreter showed this. Label those agents clearly until there is a sandbox.
- The definition fingerprint does not cover extra files (`fingerprint.rs:43`). Adapters must use the hash pin instead.

## Limits

- This only works for agents with importable code (Python, maybe Node). A closed binary stays on the bridge or terminal.
- An agent update can break an adapter, because it uses the agent's internal code. Rechecks catch that, but each break needs a fix or a new generation.
- Open Interpreter is AGPL-3.0. We wouldn't ship its code, but get legal advice before offering an adapter for it in a paid app.

## Fix first, needed either way

- `acp_detect`, the wizard's session path, still has no initialize check.
- A failed Approve left the dialog open with no clear next step.
- Add chat only works for agents the app already knows, so a new CLI has no path to it.
- Add a built-page start test. Dev mode hid the blank-screen bug, and only a built app showed it.

## Any agent: pick the level first

"Any agent" means every agent gets the best chat its design allows, and the app says what it can't do.

| Agent | Level |
| --- | --- |
| Python, importable | In-process adapter (proven) |
| Node, importable | Same idea, needs a Node runtime (not tested) |
| Closed, with hooks or JSON | Wrapper (permissions only if it can pause) |
| Closed, terminal only | Text shim, no real permissions |

So the generator first picks the strongest level that works, then writes for it. The catalog keeps `runtime` as data, so adding Node and the lower levels stays a small change.

## Status, 2026-11-06

Step 1 runs in a test copy with no lab files: Aider installed with `uv`, Add chat, key from Keys, real reply. pm-workspace commits 6be4295 to c805ff6. Not done: clean Windows account, Deny in the app, real model switch. The Sign-in-style failure on earlier tries was never explained.
