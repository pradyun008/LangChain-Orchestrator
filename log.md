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

### D-015 · What counts as one tool iteration
- **Context:** `max_tool_iterations` caps the agent loop. We need to define what one "iteration" is.
- **Decision:** One iteration is **one model response that contains tool calls**. If the model asks for several tools in the same response (parallel calls), that still counts as 1. The math steps SymPy performs inside a single call never count. The counter resets to 0 on every new `/ask` request.
- **Why:** The cap exists to stop the loop running away (a model retrying the same broken call forever), not to limit how much work a round does. Very complex math inside one call is bounded by `tool_timeout_seconds`, not by this cap.
- **Consequence:** Steps that depend on each other ("add 7 to 10, then add 2") can't be run in parallel. If the model splits them, they cost 2 iterations. To keep calls to a minimum, the system prompt asks the model to **combine work into a single expression when it can** (e.g. `7 + 10 + 2`).
- **Status:** Accepted (2026-10-04).

### D-016 · Two layers: the model translates, the tool checks
- **Context:** Users type messy, ambiguous maths ("sin x^2", "derivative of that"). Who is responsible for turning that into something SymPy can run?
- **Decision:** There are two layers with separate jobs:
  1. **The model translates (a best effort).** The LLM converts natural language into explicit SymPy syntax and resolves ambiguity. By convention `sin x²` means `sin(x**2)`. This layer lives in the system prompt (`orchestrator.py`) and in the tool's **docstring**, which LangChain sends to the model as the tool's manual.
  2. **The tool checks (strict, never trusts its input).** `tools.py` validates every expression before parsing. If it rejects one, the short error goes back to the model, which fixes its syntax and retries. That costs one iteration (D-015).
- **Why:** The model handles ambiguity well, but it isn't guaranteed to be right, and it can be manipulated by prompt injection. The tool is where `eval` actually happens, so the security check has to live **in the tool** ("put the guard where the danger is"). If the check were in the orchestrator, any other caller of `calculate_math` (tests, a future agent, a refactor) could bypass it.
- **Ambiguity rule:** The system prompt tells the model: *"If the user's notation is ambiguous, state the interpretation you used"* (e.g. "Interpreting sin x² as sin(x²)…"). The user can then spot a wrong reading and ask again.
- **Status:** Accepted (2026-10-04).

### D-017 · Safe parsing: three layers (corrects P-002)
- **Correction:** P-002 said `parse_expr` with a restricted `global_dict` would be safe. That's **not enough on its own**: `parse_expr` also calls `eval`, and Python has known escapes that need no builtins at all (e.g. `().__class__.__bases__[0].__subclasses__()`).
- **Decision:** Validate in three layers, in this order:
  1. **Character allowlist:** only digits, letters, whitespace and `+ - * / ^ ( ) , . =`. Rejects quotes, `[ ] { } ; @ \` and so on. Input is capped at 200 characters.
  2. **Name allowlist:** tokenize the input. **Every** name must be on the allowlist (D-018). This layer does most of the work: anything we didn't list (`__class__`, `eval`, `os`, `environ`, `import`, `lambda`) is rejected without us having to predict it.
  3. **Restricted `parse_expr`:** `global_dict` holds only the allowed SymPy names, with `__builtins__` empty. This catches anything that gets past layers 1 and 2.
- **Why:** An allowlist fails closed: unknown means rejected. A blocklist fails open: unknown means allowed.
- **Status:** Accepted (2026-10-04). It replaces the approach described in P-002.

### D-018 · Allowed names
- **Operations:** `diff`, `integrate`, `limit`, `solve`, `simplify`, `expand`, `factor`, `Eq`. `Eq` is needed because `=` isn't valid SymPy; equations are written `solve(Eq(x**2, 4), x)`.
- **Functions:** `sqrt`, `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `log`, `exp`, `Abs`, `factorial`
- **Constants:** `pi`, `E`, `oo` (infinity), `I` (imaginary unit)
- **Symbols:** `x`, `y`, `z`, `t`, `n`
- **Rule:** The docstring must list **exactly** these names. If the docstring advertises something that isn't on the allowlist, the model will try it, get an error and waste an iteration.
- **Status:** Accepted (2026-10-04).

### D-019 · Syntax leniency: allow `^`, reject implicit multiplication
- **`^` is allowed.** It's converted to `**` (SymPy's `convert_xor` transformation), because models and users write `x^2` constantly.
- **Implicit multiplication is rejected** (`2x`, `sin x`). It's ambiguous: `sin x^2` could mean sin(x²) or (sin x)². An error the model can fix is safer than our parser guessing and silently returning the wrong answer.
- **Example:** If the model passes `sin x^2` as-is: `^` becomes `**`, giving `sin x**2`. Two names sit side by side with no operator, so the tool returns *"Error: invalid syntax, use explicit * and parentheses, e.g. sin(x**2)"*. The model retries with `sin(x**2)`. That costs 1 extra iteration, and the answer is never silently wrong.
- **Status:** Accepted (2026-10-04).

### D-020 · Timeout via a persistent worker process
- **Context:** SymPy is pure Python and keeps the CPU busy while it computes. A hostile expression (a nasty integral, or `10**10**10`) can run for a very long time or exhaust memory. We need a timeout that actually **stops** the computation.
- **Why a thread doesn't work:** A thread lives *inside* the server's process and shares its memory. Python deliberately offers no way to kill a thread, because killing it mid-way could corrupt shared state (a held lock, a half-updated cache). Cancellation is only polite ("stop at your next checkpoint"), and SymPy never checks for it. A stuck thread also takes turns on the GIL, which slows every other user's stream.
- **Why a process does work:** A process has its own memory and only talks to the server through a pipe. The operating system can kill it instantly and throw away all its memory, and the server is untouched because nothing it depends on lived there.
- **Decision:** Run **one persistent worker process**. It's started once when the server starts, imports SymPy once (~0.5–1s), and is **reused by every request**. It is not one process per question; that option was rejected because every call would pay the SymPy import cost.
- **How requests share it:**
  - Requests wait on the **server side**, behind an `asyncio.Lock` (a "one at a time" token). Only the request holding the token is sent to the worker.
  - The **timeout clock starts when the worker begins that job**, not when the request starts waiting. Every request gets its full `tool_timeout_seconds` of real compute time, and waiting in line never counts against it.
- **When a job times out:**
  1. Kill the worker. The stuck job was the only thing inside it.
  2. Start a replacement worker.
  3. The stuck job is **not retried** (it would only time out again). The tool returns *"Error: calculation timed out. Try a simpler form or split the problem."* The **model** decides whether to simplify, split the problem, or tell the user. If it keeps retrying the same thing, the iteration cap stops it (D-015).
  4. Release the token. Waiting requests go to the **new** worker. They had never been sent to the dead one, so nothing is lost.
  5. The next request absorbs the ~0.5–1s restart cost once. The timed-out request already got its error immediately.
- **Crashes follow the same path:** The worker runs with a memory limit (`resource.setrlimit`), so a memory bomb crashes the *worker*, not the server. When the server sees the pipe close, it follows exactly the same recovery path (error, restart, next request). One recovery path keeps the code simple.
- **Trade-off:** With a single worker, simultaneous math requests are served one at a time. Each takes milliseconds, so this is fine at our scale. If it ever matters, upgrade to a small pool (2–4 workers) with the same kill-and-replace rule. Text-only chat never touches the worker.
- **Alternatives:** A thread with `asyncio.wait_for` (can't actually stop the computation); a fresh process per call (safe, but adds ~0.5–1s to every call).
- **Status:** Accepted (2026-10-04).

### D-021 · Output format (accepts P-007)
| Result | Returned as |
|---|---|
| Integer | `9966` (not `9966.00000000000`) |
| Rational | `17/25 ≈ 0.68` (exact and decimal) |
| Irrational number | `sqrt(2) ≈ 1.41421356237310` |
| Symbolic | `2*x`, `-cos(x)` |
| `solve` result | `[-2, 2]` |
| Failure | `Error: <short reason>`. No traceback; the expression is echoed only after it has passed validation. |
- **Status:** Accepted (2026-10-04).

### D-022 · What `tools.py` is responsible for
- **Decision:** `tools.py` has four jobs: (1) the **docstring**, i.e. the model's manual; (2) **validation** (D-017); (3) **computation** in the persistent worker (D-020); (4) **formatting** (D-021). The tool is `async`, so a running calculation never blocks other users' streams.
- **One file for now:** It should be around 150 lines. Split it into `tools.py` (`@tool` wrapper + docstring) and `math_engine.py` (validation, worker, formatting) only if it grows, e.g. when a second tool needs the same worker.
- **Amendment (2026-10-04): split now, into `tools.py` + `math_engine.py`.** The split happened because of a technical constraint, not file size. On macOS (and Python's `spawn` start method generally), a worker process starts by **re-importing the module its code lives in**. If the worker lived in `tools.py`, every worker start or restart would also import LangChain and `config.py`, which reads the API key. That's slower, and it hands the key to a process that never needs it. `math_engine.py` imports neither LangChain nor `config`. It holds validation, the worker and formatting. `tools.py` holds only the `@tool` wrapper and its docstring.
- **Memory limit caveat:** `resource.setrlimit(RLIMIT_AS)` is enforced on Linux but **ignored on macOS**. During local development, memory bombs are stopped by the timeout instead of the memory limit.
- **One generic tool:** Not separate `differentiate` / `integrate` / `solve` tools. The model already knows SymPy syntax, and a single tool keeps routing simple (D-001).
- **Status:** Accepted (2026-10-04).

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
- **Status:** **Required** (see D-014 #4). Without this fix, a prompt injection could read the API key. **Superseded by D-017:** `parse_expr` with restricted dicts is not enough on its own, so we use three layers of validation. The timeout is handled by D-020.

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
- **Status:** **Accepted**, see D-021.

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
- **2026-10-04:** Added D-015 (definition of a tool iteration).
- **2026-10-04:** Implemented `tools.py` + `math_engine.py`. Amended D-022 (the split, and the macOS memory-limit caveat).
- **2026-10-04:** Tool design settled: D-016 (model translates, tool checks), D-017 (three-layer parsing; corrects P-002), D-018 (allowed names), D-019 (`^` allowed, implicit multiplication rejected), D-020 (persistent worker), D-021 (output format), D-022 (scope of `tools.py`).
- **2026-10-04:** Added the architecture diagram (`docs/architecture.svg`) and linked it here.
