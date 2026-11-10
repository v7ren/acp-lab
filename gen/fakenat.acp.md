# fakenat: ACP level L0

Run (an ACP client starts this, speaking JSON-RPC on stdio):

    "C:\Program Files\Python314\python.exe" D:\pm-research\acp-lab\launch_native_pair.py --init-file D:\pm-research\acp-lab\gen\fakenat.init.json --name fakenat --title fakenat -- "C:\Program Files\Python314\python.exe" D:\pm-research\acp-lab\fake_native_agent.py acp

How it was chosen:

- L0: handshake ok: C:\Program Files\Python314\python.exe D:\pm-research\acp-lab\fake_native_agent.py acp

Limits: Behaviour is the agent's own, repaired at protocol level by the core (one answer per prompt, cancel, errors). Missing permission asks or broken tools of the agent are NOT fixed.
