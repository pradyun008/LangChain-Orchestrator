# How Things Work

Plain-language walkthroughs of how the system behaves. For **why** each choice was made, see [`log.md`](log.md).

---

## The whole thing in one go

> **Setup:** config loads, the model is built once, the maths worker starts, and the system prompt and tool docstring are ready.
>
> **Request:** the user sends a question via `POST /ask`; `main.py` validates it (an empty query gets a 400; history is cleaned and trimmed).
>
> **Us → Groq:** we send the **system prompt** (behaviour rules, including the flagging rule), the **history + question**, and the **tool definition** (from the docstring). Groq runs Llama on it.
>
> **Llama decides:** general, maths, or **both**. Text streams Llama → Groq → us → user right away. For maths, Llama **writes** a tool request, which arrives in pieces; we act on it once it's complete.
>
> **Tool:** we validate. If the structure is wrong, specific feedback goes back to Llama as the tool's result. If it's valid, SymPy computes it in the worker. **Results and errors** (including timeouts) both go back to Llama.
>
> **Loop:** we resend the whole conversation plus the result. **Llama decides** whether to call the tool again or answer. At 5 iterations, it gets one final no-tools call.
>
> **Answer:** Llama writes the final response, Groq streams it to us, we stream it to the user over SSE, then send `done`.

### Common misunderstandings

| ❌ Easy to think | ✅ Actually |
|---|---|
| The flagging rule is part of the tool info | It's in the **system prompt** (behaviour). The docstring only covers the tool's syntax and names. |
| We only send the new question | **Every** request includes the system prompt, the **history** (last 10 exchanges) and the tool definition. Llama remembers nothing. |
| A timeout, an error or the tool limit means no answer | Errors go back to Llama as tool results, and it decides what to do. The tool limit triggers one final no-tools answer. **The user always gets a reply.** |
| We tell Llama "now give the final version" | We just resend the conversation plus the result. **Llama decides** when it's finished, and the loop ends when it replies without a tool request. The only "wrap it up" instruction is added at the iteration cap. |
| Llama calls the tool | Llama **writes** a tool request; **we** call the tool. |
| A question is either maths or general | It can be **both** in one answer. |
| The user only gets text | The user also gets `tool_start` / `tool_end` while tools run, and `done` at the end. |

---

## Who's who

| Party | What it is | Job |
|---|---|---|
| **User** | The person in the browser | Asks questions and sees the streamed answer |
| **Our server** | `main.py` + `orchestrator.py` + `tools.py` | The **middleman** for everything: calls Groq, runs tools, streams to the user |
| **Groq** (with a **q**) | An **inference provider**: a company whose chips run other people's models. Not a model itself (and not *Grok* with a **k**, xAI's model). | Runs Llama and sends Llama's words back to **our server**, piece by piece |
| **Llama 3.3 70B** | The **model**, made by Meta, running inside Groq's data centre | Does **all the thinking**: decides math vs general, writes the SymPy expression, writes the answer |

- **Llama thinks, Groq carries, our server acts.** Llama only ever *writes* text. Every *action* (running the tool, streaming to the user) is our code.
- **Groq never reaches `tools.py`**, and **the user never talks to Groq.** Everything goes through our server, so the API key never leaves it.
- In config: `llm_provider = "groq"` is the provider, and `llm_model = "llama-3.3-70b-versatile"` is the model.

---

## The full workflow: us, Groq and Llama

Example: *"what's 453 × 22, and who invented multiplication?"*

| Step | Who | What happens |
|---|---|---|
| 1 | User → us | `POST /ask` with the question and up to 10 past exchanges. `main.py` validates it. |
| 2 | Us → Groq | One HTTPS call: **system prompt** + **history** + **question** (the `messages`) + **tool definitions** (the `tools` field) + model name + API key |
| 3 | Groq → Llama | Groq feeds it all into Llama on its chips |
| 4 | Llama | Decides that 453 × 22 needs the tool and the history part doesn't. Writes `"Let me calculate that."` + a **tool request** `calculate_math("453 * 22")`. Writing a tool request *is* how Llama says "this is maths". |
| 5 | Groq → us | Streamed piece by piece. **Text** is forwarded to the user immediately. **Tool-request fragments** are held until complete (`on_chat_model_end`). |
| 6–8 | Us | `tool_start` → `tools.py` validates → worker computes `9966` → `tool_end` |
| 9 | Us → Groq | **The whole conversation again**, plus Llama's own tool request and the result `"9966"` (with a matching `tool_call_id`) |
| 10 | Groq → Llama | Llama reads it all and writes the final answer, combining the maths with the general part |
| 11–12 | Groq → us → user | Tokens stream out, then `done` |

- **General-only question:** Llama writes no tool request, so steps 6–10 are skipped. One round trip.
- **Validation error:** step 7 returns `Error: <how to fix>`, Llama fixes it in step 10, and we go round again (costs 1 iteration).
- **Multi-step maths:** steps 5–9 repeat, up to 5 times. After that, Llama gets one final answer with tools switched off (D-027).

### Why the result goes back to Llama

The tool returns a bare `"9966"`, which isn't an answer yet. Only Llama can turn it into a sentence, combine it with the general part, decide whether more steps are needed, and recover from errors. **Llama asks, we compute, Llama explains.**

### How Llama "remembers": the diary

Llama has **no memory between calls**. It doesn't remember; it **re-reads**. On every call, we send the full transcript, including Llama's own earlier tool requests:

```
[system]     our rules
[user]       what's 453 × 22, and who invented multiplication?
[assistant]  Let me calculate that.  → tool request id=call_abc calculate_math("453 * 22")
[tool]       id=call_abc → "9966"
```

Llama reads it fresh and works out: *"I asked for 453 * 22; call_abc returned 9966."* The **`tool_call_id`** matches each result to its request, which matters when there are several calls. Our messages list is Llama's entire memory. That's why follow-ups work, why history costs money, and why we cap it at 10 exchanges.

---

## What Llama reads on every call

| Piece | Written in | Sent as | Tells Llama |
|---|---|---|---|
| **System prompt** | `orchestrator.py` | First message in `messages` (role `system`, invisible to the user) | **How to behave**: when to use tools, the facts rule, how to handle ambiguity |
| **History + question** | The client | The rest of `messages` | What's being asked |
| **Tool docstring** | `tools.py` | The **`tools`** field, converted to a JSON definition by `@tool` and attached by `bind_tools` | **What tools exist and how to use them**: syntax, allowed names, examples |

- Both are **re-sent on every call**. Llama forgets the rulebook and the toolbox too.
- The docstring is the **only** way Llama knows the tool exists, so it must list exactly the allowed names (D-018).

### Prompt steers, code enforces

The system prompt is **guidance, not a guarantee**. Llama usually follows it, but it can drift or be manipulated. Anything that **must** hold is enforced in code:

| Must always hold | Enforced by |
|---|---|
| No dangerous expressions get run | Validation in `math_engine.py` |
| The loop always stops | The iteration cap |
| Users can't override our rules | Clients can't send `system` messages (D-024) |
| The API key never leaks | D-014 |

**Known limitation (D-029):** code **can't** force Llama to use the tool. If it writes "453 × 22 = 9966" without calling the tool, that's just text. We handle this by making tool use **visible** (the `tool_start` / `tool_end` events) and by **measuring** the skip rate with a test set against the real model.

---

## The math chain

What happens when a question needs maths:

```
1. User: "add 1 and 2, then add 3"
2. MODEL decides it needs the tool, and combines the steps: "1 + 2 + 3"
3. MODEL writes it in SymPy syntax → calls calculate_math("1 + 2 + 3")
      → stream: tool_start
4. TOOL validates (3 layers)
      ✗ invalid → returns "Error: <how to fix>" → back to step 2 (costs 1 iteration)
      ✓ valid   → sends it to the worker
5. WORKER computes
      ✓ result        → "6"
      ✗ normal error  → "Error: <reason>"   (worker stays alive)
      ✗ timeout/crash → kill + replace worker → "Error: timed out"
      → stream: tool_end
6. Result goes back to the MODEL
7. MODEL writes the final answer: "1 + 2 + 3 = 6"  → stream: tokens → done
```

### Who does what

| Part | Job | Does NOT |
|---|---|---|
| **Model (LLM)** | Decides whether a tool is needed, combines dependent steps, writes the SymPy expression, **fixes its own mistakes** after an error | Run any maths itself |
| **`tools.py`** | Validates the input, **explains exactly what's wrong**, sends valid input to the worker, formats the result | Fix or guess at bad input (the only automatic conversion is `^` → `**`, which can only mean one thing) |
| **Worker process** | Runs SymPy, under a time limit and a memory limit | Share memory with the server |
| **`orchestrator.py`** | Runs the loop and counts iterations (max 5) | Decide "this is maths". The model does that. |

### Key points

- **There's no "is this maths?" step.** The model chooses on its own to call the tool (D-012).
- **Every tool call counts as one iteration**, whatever the reason: a validation retry, the next step of a multi-step problem, or a retry after a timeout. They all share the budget of 5 (D-015).
- **Validation errors are specific.** Each check knows exactly which rule failed, so the message says what's wrong *and* what to write instead, e.g. `missing operator near 'sin x'. Write sin(x).` If several rules fail, only the first is reported (D-017).
- **Normal errors don't kill the worker.** Bad maths or division by zero just return `Error: ...`. Only a **timeout or crash** kills the worker and starts a replacement (D-020).
- **A timed-out job is not retried.** It would only time out again. The model decides whether to simplify, split the problem or give up. Requests that were waiting go to the new worker, so nothing is lost (D-020).
- **The result goes to the model, not straight to the user.** The user sees `tool_start` / `tool_end` events in the stream, then the model writes the real answer in text.
