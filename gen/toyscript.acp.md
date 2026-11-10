# toyscript: ACP level L3

Run (an ACP client starts this, speaking JSON-RPC on stdio):

    "C:\Program Files\Python314\python.exe" D:\pm-research\acp-lab\acp_shim.py D:\pm-research\acp-lab\gen\toyscript.plain.toml

How it was chosen:

- L0: no ACP hint in the help text and no <agent>-acp executable
- L2: no definition and no --generator
- L3: minimal definition gen/toyscript.plain.toml: `<command> <prompt>` WARNING: no headless flag in the help; it may start an interactive UI. Run with --roundtrip to check, or --probe

Limits: Text and cancel only. No permission asks, diffs, usage or tool cards. One process per turn.
