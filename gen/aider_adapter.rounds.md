# aider_adapter rounds

- Round 0 (setup): first checker run used the relative command from the brief. The checker starts the adapter with cwd set to a temp work folder, so `aider-env\venv\...` and `gen\aider_adapter.py` did not resolve and handshake/stream HANG. Not an adapter bug; reran with absolute paths (no checker edits).
- Round 1: wrote adapter v1 (in-process Aider, EditBlockCoder subclass, ACP threads, confirm_ask to request_permission, gen_turn cancel via gen.throw(KeyboardInterrupt), model/effort config options). Result: PASS 14, FAIL 0, SKIP 0. No changes needed. Stopped after round 1.
