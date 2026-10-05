# config.py — Settings: load and validate configuration once at startup.
# Decisions: D-009, D-013, D-014, P-003 (see log.md)
#
# TODO:
# 1. Create a Settings class that extends pydantic-settings' BaseSettings.
#    - Read from ".env" (utf-8), ignoring unknown variables.
# 2. Fields:
#    - llm_provider: str, default "groq". Validate it: only "groq" is allowed
#      for now (D-013), anything else raises at startup.
#    - groq_api_key: pydantic.SecretStr, required with no default.
#      SecretStr shows "**********" when printed or logged (D-014 #2).
#    - model_name: str, default "llama-3.3-70b-versatile". Check Groq still
#      serves this model.
#    - max_history_turns: int (e.g. 10). Caps the follow-up history (D-011).
#    - max_tool_iterations: int, default 5 (P-001).
#    - tool_timeout_seconds: float (e.g. 5). Limit for the SymPy work (P-002).
#    - reload: bool, default False. Dev auto-reload only (P-008).
# 3. If the key is missing or empty, fail at startup with a clear message
#    that does NOT include the key (D-014 #5).
# 4. Create one module-level `settings` instance for other files to import.
# 5. Never call .get_secret_value() here. Only build_llm() in
#    orchestrator.py unwraps the key.
