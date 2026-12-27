import os
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ROOT_DIR / ".env", BACKEND_DIR / ".env"), extra="ignore"
    )

    database_url: str = "postgresql+asyncpg://twiggy:twiggy@localhost:5433/twiggy"

    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = ""
    # USD per 1M tokens, used only for the cost figures in traces and evals.
    price_input_per_m: float = 0.15
    price_cached_input_per_m: float = 0.075
    price_output_per_m: float = 0.60

    # Where Genie reaches its own MCP server. Empty means this process, on `port`.
    mcp_internal_url: str = ""
    port: int = 8000
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    token_ttl_days: int = 30
    eval_token_enabled: bool = True

    confirmation_ttl_seconds: int = 600
    high_value_threshold: int = 2000
    max_item_quantity: int = 50

    delivery_speed_kmph: float = 25.0
    enforce_open_hours: bool = False

    simulator_enabled: bool = True
    simulator_step_seconds: int = 20

    # Optional. With a key, every Genie turn is traced in LangSmith.
    langsmith_api_key: str = ""
    langsmith_tracing: bool = True
    langsmith_project: str = "twiggy-genie"
    langsmith_endpoint: str = ""

    data_dir: str = str(ROOT_DIR / "data")
    frontend_dist: str = str(ROOT_DIR / "frontend" / "dist")

    @model_validator(mode="after")
    def _default_mcp_url(self):
        # Hosts such as Render choose the port, so the address must follow it.
        if not self.mcp_internal_url:
            self.mcp_internal_url = f"http://127.0.0.1:{self.port}/mcp"
        return self


def configure_tracing(settings: Settings) -> bool:
    """Turns on LangSmith tracing. LangChain reads these from the process environment, not from .env."""
    if not (settings.langsmith_api_key and settings.langsmith_tracing):
        return False
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key
    os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project
    if settings.langsmith_endpoint:
        os.environ["LANGSMITH_ENDPOINT"] = settings.langsmith_endpoint
    # The LangSmith client caches environment lookups.
    from langsmith.utils import get_env_var

    get_env_var.cache_clear()
    return True


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    configure_tracing(settings)
    return settings
