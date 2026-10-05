"""LangChain tools exposed to the model.

Decisions: D-004, D-005, D-016, D-022 (see log.md). The machinery lives in
math_engine.py; this file is what the model sees.
"""

from langchain_core.tools import tool

from config import settings
from math_engine import MathWorker, validate

_worker = MathWorker(timeout_seconds=settings.tool_timeout_seconds)


def start_math_worker() -> None:
    """Call from the FastAPI lifespan so SymPy is loaded before the first request."""
    _worker.start()


def stop_math_worker() -> None:
    _worker.stop()


# The docstring is the model's manual (D-016). Keep the allowed names in sync
# with math_engine.py (D-018).
@tool
async def calculate_math(expression: str) -> str:
    """Evaluate a math expression exactly with SymPy. Use this for ANY arithmetic,
    algebra, or calculus instead of computing in your head.

    Syntax rules:
    - Write * for multiplication and parentheses for calls: 2*x, sin(x**2). Never 2x or sin x.
    - Powers: ** or ^.
    - Equations: Eq(left, right), never '='. Example: solve(Eq(x**2, 4), x).
    - Combine dependent steps into one expression, e.g. '7 + 10 + 2'.

    Allowed names (anything else is rejected):
    - Operations: diff, integrate, limit, solve, simplify, expand, factor, Eq
    - Functions: sqrt, sin, cos, tan, asin, acos, atan, log, exp, Abs, factorial
    - Constants: pi, E, oo (infinity), I (imaginary unit)
    - Variables: x, y, z, t, n

    Examples:
    - '453 * 22'
    - '17000 / 25000'
    - 'diff(sin(x**2), x)'
    - 'integrate(sin(x), (x, 0, pi))'
    - 'limit(sin(x)/x, x, 0)'
    - 'solve(Eq(x**2, 4), x)'

    Returns the result as text, or 'Error: <reason>' explaining how to fix the expression.
    """
    error = validate(expression)
    if error:
        return error
    return await _worker.evaluate(expression)
