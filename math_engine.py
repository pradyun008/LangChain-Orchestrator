"""Math engine: validation, the persistent SymPy worker, and result formatting.

Decisions: D-017 to D-021, D-022 amendment (see log.md).

Deliberately imports nothing from LangChain or config: the worker process
re-imports this module on start, and it must never load the API key.
"""

import asyncio
import multiprocessing as mp
import re

OPERATIONS = ("diff", "integrate", "limit", "solve", "simplify", "expand", "factor", "Eq")
FUNCTIONS = ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "log", "exp", "Abs", "factorial")
CONSTANTS = ("pi", "E", "oo", "I")
SYMBOLS = ("x", "y", "z", "t", "n")

CALLABLES = frozenset(OPERATIONS + FUNCTIONS)
ALLOWED_NAMES = CALLABLES | frozenset(CONSTANTS + SYMBOLS)

MAX_EXPRESSION_CHARS = 200
MAX_RESULT_CHARS = 1000
STARTUP_TIMEOUT_SECONDS = 30.0
MEMORY_LIMIT_BYTES = 512 * 1024 * 1024

TIMEOUT_ERROR = "Error: calculation timed out. Try a simpler form or split the problem."
CRASH_ERROR = "Error: calculation crashed (likely too much memory). Try a simpler form."
UNAVAILABLE_ERROR = "Error: math engine is unavailable right now."

# Common names models reach for that we don't support, with the fix.
_NAME_HINTS = {
    "e": "use E for Euler's number",
    "ln": "use log(x) for the natural log",
    "inf": "use oo for infinity",
    "infinity": "use oo for infinity",
    "i": "use I for the imaginary unit",
    "arcsin": "use asin",
    "arccos": "use acos",
    "arctan": "use atan",
    "abs": "use Abs",
}

# Numbers (incl. decimals and 1e5), ASCII names, or one allowed operator.
# Anything else fails to match, which is the character allowlist (D-017 layer 1).
_TOKEN = re.compile(
    r"[ \t]*(?:"
    r"(?P<number>[0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?|\.[0-9]+)"
    r"|(?P<name>[A-Za-z]+)"
    r"|(?P<op>\*\*|[-+*/^(),=.])"
    r")"
)


# ---------------------------------------------------------------------------
# Validation (D-017 layers 1-2). Runs in the server process; no SymPy needed.
# ---------------------------------------------------------------------------

def _tokenize(expression: str) -> list[tuple[str, str]] | str:
    tokens, pos = [], 0
    while pos < len(expression):
        match = _TOKEN.match(expression, pos)
        if not match or match.end() == pos:
            bad = expression[pos:].lstrip(" \t")[:1]
            if not bad:
                break  # only trailing whitespace left
            return (
                f"Error: character {bad!r} not allowed. "
                "Use only numbers, letters, + - * / ^ ( ) , . ="
            )
        kind = match.lastgroup
        tokens.append((kind, match.group(kind)))
        pos = match.end()
    return tokens


def _name_error(name: str) -> str:
    if name in _NAME_HINTS:
        return f"Error: {name!r} is not supported; {_NAME_HINTS[name]}."
    if len(name) == 1:
        return f"Error: unknown symbol {name!r}. Use {', '.join(SYMBOLS)}."
    return (
        f"Error: {name!r} is not supported. Allowed: "
        f"{', '.join(OPERATIONS + FUNCTIONS + CONSTANTS)}."
    )


def validate(expression: str) -> str | None:
    """Return an 'Error: ...' message describing the first problem, or None if valid."""
    expression = expression.strip()
    if not expression:
        return "Error: empty expression."
    if len(expression) > MAX_EXPRESSION_CHARS:
        return f"Error: expression too long (max {MAX_EXPRESSION_CHARS} chars). Simplify or split it."

    tokens = _tokenize(expression)
    if isinstance(tokens, str):
        return tokens

    depth = 0
    for i, (kind, text) in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None

        if kind == "op":
            if text == ".":
                return "Error: '.' is only allowed inside numbers like 1.5."
            if text == "=":
                return "Error: use Eq(left, right) for equations, e.g. solve(Eq(x**2, 4), x)."
            if text == "(":
                depth += 1
            elif text == ")":
                depth -= 1
                if depth < 0:
                    return "Error: unbalanced parentheses."

        if kind == "name" and text not in ALLOWED_NAMES:
            return _name_error(text)

        if kind == "name" and text in CALLABLES:
            if nxt != ("op", "("):
                return f"Error: {text!r} must be called with parentheses, e.g. {text}(x)."
            continue

        # Implicit multiplication: a value directly followed by another value or "(".
        ends_value = kind in ("number", "name") or text == ")"
        if ends_value and nxt and (nxt[0] in ("number", "name") or nxt[1] == "("):
            return (
                f"Error: missing operator between {text!r} and {nxt[1]!r}. "
                "Use * for multiplication, e.g. 2*x."
            )

    if depth != 0:
        return "Error: unbalanced parentheses."
    return None


# ---------------------------------------------------------------------------
# Worker process side (D-017 layer 3, D-020, D-021). SymPy is imported only here.
# ---------------------------------------------------------------------------

def _limit_memory() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
    except (ImportError, ValueError, OSError):
        pass  # Not enforced on macOS/Windows; the timeout still applies.


def _build_globals() -> dict:
    import sympy

    names = {name: getattr(sympy, name) for name in OPERATIONS + FUNCTIONS + CONSTANTS}
    names.update({name: sympy.Symbol(name) for name in SYMBOLS})
    # Used by parse_expr's own number/symbol transformations.
    names.update(Integer=sympy.Integer, Float=sympy.Float, Rational=sympy.Rational, Symbol=sympy.Symbol)
    names["__builtins__"] = {}
    return names


def _decimal(value) -> str:
    text = str(value.evalf(15))
    if "." in text and "e" not in text and "*" not in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _format(result) -> str:
    import sympy

    if result in (sympy.zoo, sympy.nan):
        return "Error: result is undefined (e.g. division by zero)."

    if isinstance(result, sympy.Basic) and result.is_number and not result.free_symbols:
        if result.is_Integer:
            text = str(result)
        elif result.is_Float:
            text = _decimal(result)
        else:
            exact, approx = str(result), _decimal(result)
            text = exact if exact == approx else f"{exact} ≈ {approx}"
        if len(text) > MAX_RESULT_CHARS:
            return f"≈ {_decimal(result)} (exact value too long to show)"
        return text

    text = str(result)
    if len(text) > MAX_RESULT_CHARS:
        return f"Error: result too long ({len(text)} chars). Simplify or split the problem."
    return text


def _compute(expression: str, safe_globals: dict) -> str:
    from sympy.parsing.sympy_parser import convert_xor, parse_expr, standard_transformations

    try:
        result = parse_expr(
            expression,
            local_dict={},
            global_dict=safe_globals,
            transformations=standard_transformations + (convert_xor,),
        )
        return _format(result)
    except MemoryError:
        return "Error: calculation used too much memory. Try a simpler form."
    except (SyntaxError, TypeError) as exc:
        if isinstance(exc, SyntaxError):
            return "Error: invalid syntax. Check operators and parentheses."
        return f"Error: {str(exc)[:200]}"
    except Exception as exc:  # SymPy raises many types; the model just needs the reason.
        return f"Error: {type(exc).__name__}: {str(exc)[:200]}"


def _worker_main(conn) -> None:
    _limit_memory()
    safe_globals = _build_globals()  # imports SymPy once
    conn.send("ready")
    while True:
        try:
            expression = conn.recv()
        except EOFError:
            return
        conn.send(_compute(expression, safe_globals))


# ---------------------------------------------------------------------------
# Server side: one persistent worker shared by all requests (D-020).
# ---------------------------------------------------------------------------

class MathWorker:
    def __init__(self, timeout_seconds: float):
        self._timeout = timeout_seconds
        self._ctx = mp.get_context("spawn")
        self._lock = asyncio.Lock()
        self._process = None
        self._conn = None
        self._ready = False

    def start(self) -> None:
        """Launch the worker process (non-blocking; it signals 'ready' once SymPy is loaded)."""
        parent_conn, child_conn = self._ctx.Pipe()
        process = self._ctx.Process(target=_worker_main, args=(child_conn,), daemon=True)
        process.start()
        child_conn.close()
        self._process, self._conn, self._ready = process, parent_conn, False

    def stop(self) -> None:
        if self._process is not None:
            self._process.kill()
            self._process.join(timeout=1)
        if self._conn is not None:
            self._conn.close()
        self._process, self._conn, self._ready = None, None, False

    def _restart(self) -> None:
        self.stop()
        self.start()

    async def _ensure_ready(self) -> bool:
        if self._process is None or not self._process.is_alive():
            self._restart()
        if self._ready:
            return True
        try:
            if await asyncio.to_thread(self._conn.poll, STARTUP_TIMEOUT_SECONDS):
                self._ready = self._conn.recv() == "ready"
        except (EOFError, OSError):
            self._ready = False
        return self._ready

    async def evaluate(self, expression: str) -> str:
        # One job at a time; requests wait here, server-side, not inside the worker.
        async with self._lock:
            if not await self._ensure_ready():
                self.stop()
                return UNAVAILABLE_ERROR
            try:
                self._conn.send(expression)
                # Timeout clock starts only now that the worker has the job.
                finished = await asyncio.to_thread(self._conn.poll, self._timeout)
                if not finished:
                    self._restart()
                    return TIMEOUT_ERROR
                return self._conn.recv()
            except (EOFError, OSError):
                self._restart()
                return CRASH_ERROR
            except asyncio.CancelledError:
                # Client went away mid-job: discard the worker so its late
                # answer can't be delivered to the next request.
                self._restart()
                raise
