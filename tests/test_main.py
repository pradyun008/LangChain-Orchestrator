# tests/test_main.py — endpoint and SSE tests with a mocked LLM (P-005, P-008, D-014)
#
# TODO:
# 1. Mock run_agent so no real Groq calls are made.
# 2. Empty or whitespace query -> HTTP 400.
# 3. Text-only answer -> frames go token, token, ..., done.
# 4. Tool answer -> token*, tool_start, tool_end, token*, done (in that order).
# 5. Follow-up: history is passed through, and trimmed to max_history_turns.
# 6. Mock raises an exception (whose text contains the fake key) -> stream has
#    a generic `error` event, then `done`, and the key/exception text NEVER appears.
# 7. Response header content-type is text/event-stream.
