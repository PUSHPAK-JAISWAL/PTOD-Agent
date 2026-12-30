from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    agent_secret: str = ""
    dry_run: bool = True

    leetcode_session: str = ""
    leetcode_csrftoken: str = ""
    gfg_cookie: str = ""
    tuf_cookie: str = ""
    tuf_token: str = ""

    http_timeout_seconds: float = 30.0
    max_agent_steps: int = 12
    notify_webhook_url: str = ""

    llm_max_concurrency: int = 2
    llm_reasoning_effort: str = "low"
    llm_max_completion_tokens: int = 1600
    prompt_max_statement_chars: int = 1800
    llm_max_retries: int = 3


@lru_cache
def get_settings() -> Settings:
    return Settings()
