# tools.py — the calculate_math tool: SymPy math with a safe parser.
# Decisions: D-004, D-005, D-014 #4, P-002, P-007 (see log.md)
#
# TODO:
# 1. Define calculate_math(expression: str) -> str with LangChain's @tool decorator.
#    - The docstring IS the tool description the model sees. Keep the
#      blueprint's examples ('453 * 22', 'diff(x**2, x)', 'integrate(sin(x), x)').
# 2. SAFE PARSING. Do NOT use sympy.sympify, because it calls eval (P-002).
#    - Use sympy.parsing.sympy_parser.parse_expr with:
#        global_dict -> {"__builtins__": {}} plus only the SymPy names you allow
#        local_dict  -> a whitelist: diff, integrate, limit, solve, simplify,
#                       expand, factor, sqrt, sin, cos, tan, log, exp, pi, E,
#                       and the symbols x, y, z, t
#    - Before parsing, reject input longer than ~200 chars, and anything
#      containing "__", "import", "lambda" or "[".
#    - Goal: '__import__("os").environ' must NOT be able to read GROQ_API_KEY.
# 3. TIMEOUT: run the evaluation with settings.tool_timeout_seconds as the
#    limit (e.g. in a worker thread or process) so a hostile integral can't
#    hang the server.
# 4. OUTPUT FORMAT (P-007):
#    - Integer or Rational result -> return it exact ("9966", "17/25 ≈ 0.68").
#    - Other numeric result -> evalf with sensible precision.
#    - Symbolic result -> str(result).
# 5. ERRORS (D-005): catch exceptions and RETURN "Error evaluating expression: ..."
#    so the model can retry. Don't raise.
#    Keep the message short, with no tracebacks and no environment details.
