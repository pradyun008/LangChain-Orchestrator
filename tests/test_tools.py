# tests/test_tools.py — unit tests for calculate_math (P-002, P-007, P-008)
#
# TODO:
# 1. Arithmetic: '453 * 22' -> '9966' (exact, not '9966.00000000000').
# 2. Ratios: '17000 / 25000' -> exact plus decimal ('17/25 ≈ 0.68').
# 3. Calculus: 'diff(x**2, x)' -> '2*x'; 'integrate(sin(x), x)' -> '-cos(x)'.
# 4. Bad input returns an "Error evaluating expression" string and doesn't raise.
# 5. SECURITY: each of these must return an error and never the key:
#      '__import__("os").environ', 'open("/etc/passwd")', 'lambda: 1',
#      "().__class__.__bases__", very long input
#    Set a fake GROQ_API_KEY in the test env and assert it never appears in output.
# 6. Timeout: a deliberately expensive expression returns an error within the limit.
