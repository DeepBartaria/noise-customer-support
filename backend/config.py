from __future__ import annotations

import os
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from pydantic_settings import BaseSettings, SettingsConfigDict


def sanitize_database_url(raw_url: str) -> str:
    """Normalize PostgreSQL scheme for psycopg2 and strip Prisma-specific query parameters."""
    if not raw_url or raw_url.startswith("sqlite"):
        return raw_url
    normalized = raw_url
    if normalized.startswith("postgres://"):
        normalized = "postgresql+psycopg2://" + normalized[len("postgres://"):]
    elif normalized.startswith("postgresql://"):
        normalized = "postgresql+psycopg2://" + normalized[len("postgresql://"):]

    parsed = urlparse(normalized)
    query = parse_qs(parsed.query, keep_blank_values=True)
    for unsupported in ("connection_limit", "pool_timeout", "pgbouncer"):
        query.pop(unsupported, None)
    if "supabase.com" in (parsed.hostname or "") and "sslmode" not in query:
        query["sslmode"] = ["require"]
    clean_query = urlencode(query, doseq=True)
    return urlunparse(parsed._replace(query=clean_query))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = os.getenv("DATABASE_URL", "postgresql://localhost:5432/noise_copilot")
    fallback_sqlite_url: str = "sqlite:///./data/support_copilot.db"
    llm_provider: str = "openrouter"
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = "openrouter/free"
    kb_version: str = "v2.4.0"

    @property
    def clean_database_url(self) -> str:
        return sanitize_database_url(self.database_url)


settings = Settings()
