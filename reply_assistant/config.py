from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    api_key: str = ""
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    database: str = ":memory:"
    context_url: str = ""
    context_token: str = ""
    auth_tokens: str = "{}"
    timeout: float = 40.0
    session_ttl: int = 1800
    max_session_age: int = 7200
    max_context_chars: int = 28000
    max_rounds: int = 20
    search_provider: str = "tavily"
    search_api_key: str = ""
    search_timeout: float = 20.0
    research_cache_ttl: int = 900
    max_model_calls: int = 8
    max_tool_calls: int = 6
    max_search_calls: int = 3
    max_page_calls: int = 2
    max_context_calls: int = 2
    run_timeout: float = 120.0
    max_output_tokens: int = 3000
    max_transcript_chars: int = 120000

    def __post_init__(self):
        if not 2 <= self.max_model_calls <= 20 or not 1 <= self.max_tool_calls <= 20:
            raise ValueError("invalid agent call budget")
        if not 1 <= self.run_timeout <= 300 or not 256 <= self.max_output_tokens <= 8000:
            raise ValueError("invalid agent time/output budget")
        if any(not 0 <= n <= 10 for n in (self.max_search_calls, self.max_page_calls, self.max_context_calls)):
            raise ValueError("invalid tool budget")

    @classmethod
    def from_env(cls):
        search_provider = os.getenv("REPLY_ASSIST_SEARCH_PROVIDER", "tavily").lower()
        return cls(
            api_key=os.getenv("REPLY_ASSIST_API_KEY") or os.getenv("DEEPSEEK_API_KEY", ""),
            base_url=os.getenv("REPLY_ASSIST_BASE_URL", "https://api.deepseek.com").rstrip("/"),
            model=os.getenv("REPLY_ASSIST_MODEL", "deepseek-flash"),
            database=os.getenv("REPLY_ASSIST_DB", ":memory:"),
            context_url=os.getenv("REPLY_ASSIST_CONTEXT_URL", ""),
            context_token=os.getenv("REPLY_ASSIST_CONTEXT_TOKEN", ""),
            auth_tokens=os.getenv("REPLY_ASSIST_AUTH_TOKENS", "{}"),
            max_model_calls=int(os.getenv("REPLY_ASSIST_MAX_MODEL_CALLS", "8")),
            max_tool_calls=int(os.getenv("REPLY_ASSIST_MAX_TOOL_CALLS", "6")),
            max_search_calls=int(os.getenv("REPLY_ASSIST_MAX_SEARCH_CALLS", "3")),
            max_page_calls=int(os.getenv("REPLY_ASSIST_MAX_PAGE_CALLS", "2")),
            max_context_calls=int(os.getenv("REPLY_ASSIST_MAX_CONTEXT_CALLS", "2")),
            run_timeout=float(os.getenv("REPLY_ASSIST_RUN_TIMEOUT", "120")),
            max_output_tokens=int(os.getenv("REPLY_ASSIST_MAX_OUTPUT_TOKENS", "3000")),
            search_provider=search_provider,
            search_api_key=os.getenv("REPLY_ASSIST_SEARCH_API_KEY") or os.getenv(
                "BOCHA_API_KEY" if search_provider == "bocha" else "TAVILY_API_KEY", ""),
        )
