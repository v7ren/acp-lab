# Cutting the settings page

Status: plan only, nothing changed. Written 2026-11-06. App: pm-workspace, `packages/app/src/components/settings`.

## The problem

Today: **83 controls and about 280 lines of description**, always on screen. General alone has 40 controls and about 110 lines. There is no "advanced" level, so a theme switch sits next to a bridge address.

## The goal

| | Today | After (estimate) |
| --- | --- | --- |
| Shown at first | 83 | about 20 |
| Under Advanced, one click away | 0 | about 30 |
| Under Developer, off by default | 0 | about 20 |
| Moved to where they are used | 0 | about 10 |
| Removed | 0 | a few, after checking |
| Description text | about 280 lines | one short line per row |

Nothing useful is lost. Search still finds everything, including hidden rows.

## Five changes, smallest first

### 1. Add a level to each row

Add `level: 'basic' | 'advanced' | 'developer'` to `RowDef` (`model.ts:58`). Each section shows basic rows, then a closed **Advanced** group. Developer rows only show when **Show developer settings** is on. This is one small change that does most of the work, and it is easy to undo.

Basic: Your name, Theme, Default project folder, Start at sign-in, Ask before closing a working agent, Away digest, Version, What's new, plus keys, pairing a phone and adding an agent.

Advanced: Checkpoints, Budgets, Warn when stuck, Keep going, Collision, Keep agents ready, Accounts, Custom models, Default provider and model, Project index builder, Agent definitions, Typing delay.

Developer: Bridge address, Runtime status, Rust MCP toggle, Install MCP, Snippets by hand, Settings file path, Diagnostic file, Task and activity data, Agent versions, Helper tools.

### 2. One line of text per row

Rule: a hint fits on one line, about 80 characters. Longer detail goes behind a small "?" or disappears. A test fails if a hint is too long. Worst now: Checkpoints, Bring old chats, Mobile keyboard resizes, Chat add-ons, Package check, Telegram, Assign issue.

### 3. Merge duplicates

- Check my setup, Runtime status and Install MCP runtime become one **Check my setup**.
- Agent safety lives in one place, with no pointer.
- Pair a phone, Paired phones and Public address become one **Phone** page.
- Labs has one entrance, with no extra pointers.
- Telegram moves into Labs, because it is marked early.

### 4. Move settings to where they are used

| Setting | New home |
| --- | --- |
| Bring my old chats, Chat search index | Chat search |
| Checkpoints | History |
| Away digest, Focus Time | Digest and focus screens |
| Live Room | Share menu |
| Custom models | Model picker |
| Keep going | Task pane |
| Settings file, Diagnostic file | Help menu |

This is the slowest part, because each one needs a change on another screen. It can come last, or in pieces.

### 5. Remove what nothing uses

Check each first, as grep counts can miss things:

- `dev_server_port`: the Rust side never reads it, and the phone port is fixed.
- `public_pwa_url`: only the UI writes it. Check that pairing really uses it.

## Rules so it doesn't grow back

- A new row is `advanced` unless there's a reason.
- Features that only work when turned on hide their settings until then.
- A test limits basic rows per section.

## Combine note

`level` lives in `RowDef`, so the other two apps can adopt it when the apps are combined.
