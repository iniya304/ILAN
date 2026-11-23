from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All secrets come from environment variables. SecretStr keeps them out of logs/repr."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"
    supabase_url: str
    supabase_anon_key: SecretStr
    supabase_service_role_key: SecretStr
    anthropic_api_key: SecretStr | None = None
    allowed_origins: list[str] = []
    rate_limit_storage: str = "memory://"


@lru_cache
def get_settings() -> Settings:
    return Settings()
