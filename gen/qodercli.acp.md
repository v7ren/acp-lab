# qodercli: ACP level L2

Run (an ACP client starts this, speaking JSON-RPC on stdio):

    "C:\Program Files\Python314\python.exe" D:\pm-research\acp-lab\acp_shim.py D:\pm-research\acp-lab\gen\qodercli.toml

How it was chosen:

- L0: C:/Users/Ren-pc/.qoder/bin/qodercli\qodercli.exe acp: exited before replying
- L2: definition gen/qodercli.toml
- probe: probe: wrote gen/qodercli.toml (rule driver, text at message.content.0.text, tools unverified)

Limits: Depends on the definition: usually text, cancel and resume; permissions only if the CLI asks.
