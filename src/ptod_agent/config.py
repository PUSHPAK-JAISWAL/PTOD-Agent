from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    groq_api_key: str = Field(default="", repr=False)
    groq_model: str = "openai/gpt-oss-120b"
    agent_secret: str = Field(default="", repr=False)
    dry_run: bool = True

    leetcode_session: str = Field(default="", repr=False)
    leetcode_csrftoken: str = Field(default="", repr=False)
    gfg_cookie: str = Field(default="", repr=False)
    tuf_cookie: str = Field(default="", repr=False)
    tuf_token: str = Field(default="", repr=False)

    http_timeout_seconds: float = 30.0
    max_agent_steps: int = 12
    notify_webhook_url: str = Field(default="", repr=False)

    llm_max_concurrency: int = 2
    llm_reasoning_effort: str = "low"
    llm_effort_ladder: str = "low,medium,high"
    llm_max_completion_tokens: int = 2000
    prompt_max_statement_chars: int = 1800
    llm_max_retries: int = 3
    local_test_timeout_seconds: float = 2.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
