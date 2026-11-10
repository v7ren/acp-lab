# kimi: ACP level L0

Run (an ACP client starts this, speaking JSON-RPC on stdio):

    "C:\Program Files\Python314\python.exe" D:\pm-research\acp-lab\launch_native_pair.py --init-file D:\pm-research\acp-lab\gen\kimi.init.json --name kimi --title "Kimi Code CLI" -- C:\Users\Ren-pc\.local\bin\kimi.exe acp

How it was chosen:

- L0: handshake ok: C:\Users\Ren-pc\.local\bin\kimi.exe acp

Limits: Behaviour is the agent's own, repaired at protocol level by the core (one answer per prompt, cancel, errors). Missing permission asks or broken tools of the agent are NOT fixed.
