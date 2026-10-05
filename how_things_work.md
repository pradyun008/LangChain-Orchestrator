# How Things Work

Plain-language walkthroughs of how the system behaves. For **why** each choice was made, see [`log.md`](log.md).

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
