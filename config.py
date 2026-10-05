"""Application settings, loaded and validated once at import time.

Decisions: D-009, D-013, D-014, P-003 (see log.md).

Only GROQ_API_KEY must be set; everything else has a safe default and can be
overridden via environment variables or .env (names are case-insensitive).
"""

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )
    groq_api_key: SecretStr
    llm_provider: Literal["groq"] = "groq"
    llm_model: str = "llama-3.3-70b-versatile"
    max_history_turns: int = Field(default=10, ge=0)
    max_tool_iterations: int = Field(default=5, ge=1)
    tool_timeout_seconds: float = Field(default=5.0, gt=0)
    reload: bool = False

    @field_validator("groq_api_key", mode="before")
    @classmethod
    def _key_not_blank(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("GROQ_API_KEY is empty; copy .env.example to .env and set it")
        return value


settings = Settings()
