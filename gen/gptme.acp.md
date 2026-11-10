# gptme: ACP level L0

Run (an ACP client starts this, speaking JSON-RPC on stdio):

    "C:\Program Files\Python314\python.exe" D:\pm-research\acp-lab\launch_native_pair.py -- D:\pm-research\acp-lab\gptme-env\venv\Scripts\python.exe D:\pm-research\acp-lab\acp_winpipe.py gptme.acp.__main__ main

How it was chosen:

- L0: handshake ok only through acp_winpipe.py (gptme.acp.__main__:main); direct start crashed on Windows pipes

Limits: Behaviour is the agent's own, repaired at protocol level by the core (one answer per prompt, cancel, errors). Missing permission asks or broken tools of the agent are NOT fixed.
