# main.py — FastAPI app: request validation + SSE streaming.
# Decisions: D-007, D-008, D-011, D-014 #3, P-005, P-008
#
# TODO:
# 1. Pydantic request models:
#    - Message: role ("user" | "assistant"), content: str
#    - QueryRequest: query: str, history: list[Message] = []
#      Reject an empty or whitespace-only query with HTTP 400.
#      Trim history to the last settings.max_history_turns turns.
# 2. sse(event: str, data: dict) -> str helper:
#      returns "event: <event>\ndata: <json>\n\n"   (P-004/P-005 typed events)
#    Event types: token, tool_start, tool_end, error, done.
# 3. response_streamer(request, payload): an async generator.
#    - `async for` over orchestrator.run_agent(...) and yield sse(...) for each item.
#    - Check `await request.is_disconnected()` and stop early if the client
#      has gone (stops paying for tokens no one reads).
#    - try/except around everything:
#        log the full exception SERVER-SIDE ONLY
#        yield sse("error", {"message": "Something went wrong."}), never the
#        raw exception text (D-014 #3)
#    - finally: yield sse("done", {}).
# 4. POST /ask -> StreamingResponse(response_streamer(...), media_type="text/event-stream")
#    Headers: Cache-Control: no-cache, X-Accel-Buffering: no (stops proxy buffering).
# 5. Optional GET /health -> {"status": "ok"} (never include config values).
# 6. if __name__ == "__main__": run uvicorn with reload=settings.reload
#    (dev only), not hard-coded True.
