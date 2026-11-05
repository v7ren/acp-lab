# oi_adapter rounds

- Round 1: 9 PASS, 7 FAIL (edit, perm, shell, cancel, model_switch). Cause: gpt-4o auto-detects as function-calling, so OI took its tool-call path and never ran the fenced code. Change: text path (supports_functions=False) plus an "execute" tool when the model supports it.
- Round 2: 11 PASS, 5 FAIL. Cause: when a fence and its language name arrive in one stream chunk, OI keeps a stray "```" in the first code chunk, so allowed code was a syntax error. Change: normalize the content stream so fence markers and the language line are separate chunks; tool-call arguments map to the same fence form.
- Round 3: 14 PASS, 2 FAIL (cancel, model_switch). Cause: the next prompt after session/cancel was refused as "turn already running" because the cancelled turn was not cleared. Change: clear the session turn in the cancel handler; the next prompt still joins the old worker first.
- Round 4: 15 PASS, 1 FAIL (model_switch). Cause: a model change updated the session value but not the LLM object. Change: set llm.model on the config change.
- Round 5: 16 PASS, 0 FAIL, 0 SKIP. Full run saved to gen/oi_adapter.run.json.
