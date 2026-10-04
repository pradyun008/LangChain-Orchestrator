# Decision Log — MyPip Streaming Orchestrator

Records **why** each design choice was made. Source: `mypip_project_blueprint.pdf`.
Each entry: context → decision → why → alternatives considered → status.

**Architecture diagram:** [`docs/architecture.svg`](docs/architecture.svg) shows each file's role and how one request flows through the app.

![Architecture](docs/architecture.svg)

Status values: **Accepted** (taken from the blueprint as-is) · **Proposed** (a change we think the blueprint needs, not yet agreed) · **Open** (needs an answer before building).

---

## Goal

Build a FastAPI endpoint that uses LangChain to orchestrate LLM queries and streams the output asynchronously over Server-Sent Events (SSE). It has to be fast, secure and production-ready, and it should show we understand the framework internals instead of writing a thin wrapper.

---

## Accepted decisions (from the blueprint)

### D-001 · Native tool calling over a two-hop classifier ("Approach B")
- **Context:** A query can be general chat or a math/analysis task. One way to handle that is a first LLM call that classifies the query, followed by a second call that answers it.
- **Decision:** Use a single capable model with tools bound natively (`bind_tools`). The model decides for itself whether to answer in text or call a tool.
- **Why:** A classifier hop doubles network round-trips and adds latency before the first token arrives. Native tool calling routes and answers in the same call, and adding a capability later means adding a tool, not retraining a router.
- **Alternatives:** (A) a classify-then-route chain, rejected for its latency and the extra prompt it needs; keyword/regex routing, rejected because it breaks easily.
- **Status:** Accepted.

### D-002 · Groq + `llama-3.3-70b-versatile`
- **Context:** Speed matters most for a streaming UX. The key also needs to be free to get for evaluation.
- **Decision:** Use `ChatGroq` with `llama-3.3-70b-versatile`.
- **Why:** Groq's LPU inference gives very low time-to-first-token and high tokens/sec, and the free tier makes it easy for reviewers to run. A 70B model calls tools reliably; smaller models often skip a tool call or produce a malformed one.
- **Alternatives:** OpenAI (it's left in `.env` as future-proofing, but it costs money); a smaller Llama model (faster, but worse tool calling).
- **Status:** Accepted. *Verify the model ID is still served by Groq before building.*

### D-003 · `temperature=0.0`
- **Why:** We want deterministic routing, so the same query always picks the same tool, with stable arguments. Creativity isn't a goal here.
- **Status:** Accepted.

### D-004 · SymPy as the math tool
- **Context:** LLMs get arithmetic wrong and hallucinate calculus results.
- **Decision:** Hand computation to a `calculate_math` tool that uses SymPy, so arithmetic, algebra, derivatives and integrals are all exact.
- **Why:** The results are exact and symbolic, with no hallucinated numbers. The tool docstring doubles as the model's tool description, and its examples (`diff(x**2, x)` and others) teach the model the expected syntax.
- **Alternatives:** Python `eval` (unsafe); asking the LLM to "think step by step" (still unreliable); an external API such as Wolfram (adds latency, cost and a dependency).
- **Status:** Accepted. *But see P-002 on how the expression is parsed.*

### D-005 · Errors in the tool are returned as strings, not raised
- **Why:** The model can read the error and retry with a corrected expression, instead of the whole stream crashing.
- **Status:** Accepted.

### D-006 · `astream_events(version="v2")` for streaming
- **Context:** We need to stream LLM text tokens and also show the user when a tool is running.
- **Decision:** Consume LangChain's event stream and branch on event type: `on_chat_model_stream` becomes a text chunk, `on_tool_start` becomes a "[System: Invoking tool]" notice, and `on_tool_end` becomes the tool's result.
- **Why:** One async iterator gives us the token chunks and the tool lifecycle together, with no custom callbacks. This is the "intercept chunks mid-flight" pattern the challenge is asking for.
- **Alternatives:** `.astream()` (only gives model chunks, not tool lifecycle); custom `AsyncCallbackHandler` + queue (more code to write and maintain).
- **Status:** Accepted. *But see P-001: as written, the tool events never fire.*

### D-007 · SSE via `StreamingResponse` with `text/event-stream`
- **Why:** SSE is simpler than WebSockets for a stream that only flows from server to client. It works over plain HTTP, gets through proxies and is easy to consume. Each frame is a `data: {json}\n\n` payload, so clients parse it one way every time.
- **Alternatives:** WebSockets (we don't need two-way traffic); chunked plain text (has no framing and no event types).
- **Status:** Accepted.

### D-008 · `POST /ask` with a Pydantic body, and empty queries rejected with 400
- **Why:** A JSON body is cleaner than query strings for long prompts, and it's simple to extend later (history, options). Rejecting blank input up front avoids wasting an LLM call.
- **Trade-off:** The browser `EventSource` API only supports GET, so clients must use `fetch()` and read the response stream. That's fine for our use.
- **Status:** Accepted.

### D-009 · `pydantic-settings` for config, with secrets in a git-ignored `.env`
- **Why:** Settings are typed and validated when the app starts, and there's one place to change them. The `llm_provider` field leaves room to swap providers later.
- **Status:** Accepted.

### D-010 · Flat six-file layout
- `config.py` (settings) · `tools.py` (tools) · `orchestrator.py` (model + bindings) · `main.py` (HTTP/SSE)
- **Why:** Each file owns one concern, and the project is small enough that packages would just get in the way. Tools can be added or tested without touching the HTTP layer.
- **Status:** Accepted.

### D-011 · Follow-up questions via client-sent history
- **Context:** Follow-up questions are in scope (e.g. "now integrate that", "explain the problem"). For those to work, the model needs to see the earlier turns.
- **Decision:** The request takes `{"query": str, "history": [{"role": "user"|"assistant", "content": str}, ...]}`. The server turns this into `HumanMessage`/`AIMessage` objects before the new query. Cap the history at the last N turns, so old turns don't eat up the context window and cost.
- **Why:** The server stays stateless: no session store, no memory leaks, and it scales horizontally. It's also easy to test with curl. Tool calls and their results from earlier turns don't need to be resent, because the assistant's text answer already contains the result.
- **Alternatives:** A server-side `session_id` with an in-memory store. It's simpler for clients, but it loses state on restart and breaks with more than one worker. We can add it later behind the same interface.
- **Status:** Accepted (2026-10-04).

### D-012 · "General vs math" is decided by the model on each turn, not by a classifier
- **Context:** Does a question like "explain the problem" count as general or as math?
- **Decision:** There is no explicit category. Because of D-001, the model decides on every turn whether to call `calculate_math`. "Explain the problem" is a request for an explanation, so the model normally answers in text (general). If the explanation needs a number computed exactly, it can call the tool partway through and then keep explaining. One answer can therefore mix text, a tool call, and more text.
- **Why:** A request like "explain" depends on context (explain *what*?). A classifier that looks only at the latest message would get this wrong. The model sees the full history (D-011), so it knows "the problem" refers to the earlier turn.
- **Guardrail:** The system prompt tells the model to use the tool for any exact computation and never do arithmetic in its head, and to answer conceptual questions directly.
- **Status:** Accepted (2026-10-04).

### D-013 · Groq only, behind a one-function model factory
- **Context:** The blueprint hints at OpenAI support (`llm_provider`, a commented-out `OPENAI_API_KEY`). Does the choice of provider matter?
- **Decision:** Ship with Groq only. All model construction lives in one place, `build_llm()` in `orchestrator.py`, so swapping providers later only touches that function. Don't add `langchain-openai` as a dependency.
- **Why:** For our code, the difference barely matters. `ChatGroq` and `ChatOpenAI` both implement LangChain's `BaseChatModel`, so `bind_tools`, `astream_events`, `AIMessage.tool_calls` and `ToolMessage` behave the same way. The differences that do exist are about the model, not our code: tool-calling reliability, latency, cost, and rate limits. Groq is free and fast, which is what we need. Wiring up a second provider that we never run would be untested code.
- **Status:** Accepted (2026-10-04). The `llm_provider` setting stays, but only `"groq"` is accepted for now (validation rejects anything else).

### D-014 · "Secure" means the API key is never exposed
- **Context:** The user clarified that "secure" in the challenge means not exposing API keys. Auth and rate limiting on `/ask` are out of scope.
- **Decision:** These are the ways the key could leak, and how we guard each one:
  1. **Committed to git:** `.env` goes in `.gitignore`, and the repo only ships `.env.example` with a placeholder.
  2. **Printed in logs or tracebacks:** store the key as a `pydantic.SecretStr`, so `repr`/`print`/logging shows `**********`. Call `.get_secret_value()` only at the point where we build `ChatGroq`.
  3. **Sent to the client in an error:** never forward raw exception text from the Groq SDK into the SSE stream. Log the full error on the server and send the client a generic `error` event.
  4. **Pulled out through the math tool:** see P-002. Because `sympify` uses `eval`, a prompt-injected expression such as `__import__('os').environ['GROQ_API_KEY']` could read the key, and the tool result would then be streamed straight back to the user. P-002 is therefore a key-exposure fix, not just general hardening.
  5. **Hard-coded in code:** the key is only ever read from the environment or `.env`, and the app refuses to start if it's missing (P-003).
- **Status:** Accepted (2026-10-04). This upgrades P-002 and P-003 from Proposed to required.

---

## Proposed changes (gaps found while reviewing the blueprint)

These are things in the blueprint code that look wrong or fragile. We should agree on each one before building.

### P-001 · `bind_tools` alone never executes tools  ⚠️ functional bug
- **Problem:** `llm.bind_tools([...])` only makes the model *emit* `tool_calls`. Nothing actually runs the tool or feeds its result back to the model. As written, `on_tool_start` and `on_tool_end` will never fire: the stream would end on a tool-call message, and the user would get no answer.
- **Proposal:** Wrap the bound model in a small agent loop: model → if there are tool_calls, run the tools → append `ToolMessage`s → call the model again, until it returns a plain answer. Options:
  1. LangGraph `create_react_agent` (adds a dependency, but it's the standard way and streams events cleanly).
  2. A hand-written async loop with a max-iterations guard (no new dependency, and it shows we understand the framework, which is the point of the challenge).
- **Status:** **Decided (2026-10-04): use LangChain.** Write the loop with `langchain-core` primitives: `bind_tools`, `AIMessage.tool_calls`, `tool.ainvoke()` and `ToolMessage`, with a max of 5 iterations. LangGraph is not used. Why: the user chose LangChain; it adds no dependencies; and every step of the loop is visible in our code, which is what the challenge rewards. Streaming still goes through `astream_events` on the model, and we emit the tool start/end events ourselves around `tool.ainvoke()`.

### P-002 · `sympy.sympify` is not safe  ⚠️ security
- **Problem:** The comment says sympify "safely" converts strings, but `sympify` uses `eval` internally. The expression comes from the LLM, which comes from user input, so a prompt-injected string could run arbitrary Python on the server.
- **Proposal:** Use `sympy.parsing.sympy_parser.parse_expr` with a restricted `local_dict` and `global_dict`, whitelisting only the functions we expose (`diff`, `integrate`, `sin`, `sqrt`, etc.) and the symbols, with `__builtins__` removed. Add input length limits and a timeout, because some symbolic ops can hang on hostile input.
- **Status:** **Required** (see D-014 #4). Without this fix, a prompt injection could read the API key.

### P-003 · The API key never reaches `ChatGroq`
- **Problem:** `pydantic-settings` reads `.env` into the `settings` object but does not export it to `os.environ`. `orchestrator.py` never passes `settings.groq_api_key` to `ChatGroq`, so the client will fail to authenticate unless the key happens to be set in the shell.
- **Proposal:** Pass `api_key=settings.groq_api_key` explicitly, and fail at startup if it's empty.
- **Status:** **Required** (see D-014 #2 and #5).

### P-004 · The nested f-string with backslashes needs Python ≥ 3.12
- **Problem:** `f"...{json.dumps({'text': f'\\n[System: ...'})}..."` puts a backslash inside an f-string expression, which is a `SyntaxError` before Python 3.12.
- **Proposal:** Either pin Python 3.12+ or build the payload dict first (more readable anyway). Better still, add a small `sse(event, data)` helper.
- **Status:** **Decided (2026-10-04): target Python 3.12+.** It's widely supported by FastAPI, LangChain and SymPy, so the f-string is legal. We still use an `sse()` helper because it's easier to read. 3.12 rather than 3.13 because every dependency has stable wheels for it.

### P-005 · Stream protocol: typed events, errors and termination
- **Problem:** Every frame is `{'text': ...}`, so the client can't tell model text apart from tool notices or results. An exception mid-stream just drops the connection, and nothing signals the end of the stream.
- **Proposal:** Use SSE `event:` types (`token`, `tool_start`, `tool_end`, `error`, `done`), or a `type` field in the JSON. Wrap the generator in try/except and emit an `error` event when something fails, then always end with `done`. Also handle client disconnects (`request.is_disconnected()`) so we stop paying for tokens no one is reading.
- **Status:** Proposed.

### P-006 · Build the model and client once, not per request
- **Problem:** `get_orchestrator()` creates a new `ChatGroq` client for every request.
- **Proposal:** Build it once at module level or in the FastAPI lifespan, so HTTP connections are reused and per-request overhead drops.
- **Status:** Proposed.

### P-007 · Format of math output
- **Problem:** `evalf()` turns `453*22` into `"9966.00000000000"`.
- **Proposal:** Return exact integers and rationals as they are, and use `evalf` only for non-integers. Return both the exact and decimal forms when they differ (e.g. `17/25 ≈ 0.68`).
- **Status:** Proposed.

### P-008 · Housekeeping
- Add a `.gitignore`: the blueprint says `.env` is git-ignored, but no ignore file is listed.
- Ship a `.env.example` instead of a real `.env`.
- Remove the unused `import os` lines and the stray `""` after the f-string in `tools.py`.
- `reload=True` is for development only; make it configurable.
- Pin dependency upper bounds or use a lockfile, because the `>=` ranges on LangChain have broken things before.
- Add tests: unit tests for the math tool (including injection attempts), and an endpoint test with a mocked LLM that checks the SSE frame sequence.
- **Status:** Proposed.

---

## Open questions
1. ~~P-001: agent loop~~ → LangChain, hand-written with `langchain-core` (decided)
2. ~~P-004: Python version~~ → 3.12+ (decided)
3. ~~Provider switch?~~ → Groq only, behind a factory function (D-013)
4. ~~Multi-turn?~~ → yes, via client-sent history (D-011)
5. ~~What does "secure" mean?~~ → the API key is never exposed. No auth or rate limiting (D-014)

All open questions are resolved. Ready to build when you are.

---

## Changelog
- **2026-10-04:** Log created from the blueprint review. No code written yet.
- **2026-10-04:** Decided P-001 (LangChain loop) and P-004 (Python 3.12+). Added D-011 (follow-ups) and D-012 (routing for questions like "explain").
- **2026-10-04:** Added D-013 (Groq only) and D-014 (API-key security). Made P-002 and P-003 required.
- **2026-10-04:** Added the architecture diagram (`docs/architecture.svg`) and linked it here.
