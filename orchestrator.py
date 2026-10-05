# orchestrator.py — the LangChain agent loop: model + tools + streaming events.
# Decisions: D-001, D-002, D-003, D-006, D-011, D-012, D-013, P-001, P-006
#
# TODO:
# 1. build_llm(): the ONLY place the model is created (D-013).
#    - ChatGroq(model=settings.llm_model, temperature=0.0, streaming=True,
#               api_key=settings.groq_api_key.get_secret_value())   (P-003)
#    - Call .bind_tools([calculate_math]).
#    - Build it ONCE at module load or in the FastAPI lifespan, not per
#      request (P-006).
# 2. SYSTEM_PROMPT constant (D-012):
#    - "Use calculate_math for ANY exact computation. Never do arithmetic in your head."
#    - "Answer conceptual or explanatory questions directly in text."
#    - "Use the conversation history to resolve follow-ups like 'explain the problem'."
#    - "Combine dependent steps into ONE expression when possible (e.g. 7 + 10 + 2)." (D-015)
#    - "If notation is ambiguous, state the interpretation you used." (D-016)
#    - "Always write explicit * and parentheses, e.g. sin(x**2)." (D-019)
# 3. build_messages(query, history):
#    - [SystemMessage, ...history as HumanMessage/AIMessage (last N turns), HumanMessage(query)]
# 4. run_agent(query, history): an async generator, i.e. the hand-written
#    loop (P-001). It yields plain dicts (event type + data), not SSE strings;
#    main.py does the SSE formatting.
#    loop up to settings.max_tool_iterations times:
#      a. Stream the model with astream_events(version="v2"):
#           on_chat_model_stream with text -> yield {"type": "token", ...}
#      b. Collect the full AIMessage (merge chunks) so you get .tool_calls.
#      c. If there are no tool_calls -> append it and stop (final answer).
#      d. For each tool_call:
#           yield {"type": "tool_start", name, args}
#           result = await calculate_math.ainvoke(args)
#           yield {"type": "tool_end", name, output}
#           append AIMessage + ToolMessage(tool_call_id=...) to messages
#      e. Go back to (a). One pass = one iteration, even if it had several
#         parallel tool_calls (D-015).
#    If the max is hit -> yield one final note saying the iteration limit was reached.
# 5. Don't catch exceptions here. Let them reach main.py, which hides the
#    details from the client.
