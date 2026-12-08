from __future__ import annotations

import logging
import os
from typing import Generator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def _build_engine():
    primary_url = settings.clean_database_url
    connect_args = {}
    if primary_url.startswith("sqlite"):
        os.makedirs("data", exist_ok=True)
        connect_args = {"check_same_thread": False}
        return create_engine(primary_url, connect_args=connect_args, future=True), primary_url

    try:
        eng = create_engine(primary_url, pool_pre_ping=True, connect_args={"connect_timeout": 5}, future=True)
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        logger.info("Connected to primary PostgreSQL database.")
        return eng, primary_url
    except Exception as exc:
        logger.warning("Primary database unavailable (%s). Falling back to SQLite: %s", exc, settings.fallback_sqlite_url)
        os.makedirs("data", exist_ok=True)
        fb_eng = create_engine(
            settings.fallback_sqlite_url,
            connect_args={"check_same_thread": False},
            future=True,
        )
        return fb_eng, settings.fallback_sqlite_url


engine, active_database_url = _build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def ensure_schema_columns(target_engine=engine) -> None:
    """Create missing tables and idempotently add new columns to existing tables."""
    Base.metadata.create_all(bind=target_engine)
    inspector = inspect(target_engine)
    if "copilot_audit_logs" in inspector.get_table_names():
        existing_cols = {c["name"] for c in inspector.get_columns("copilot_audit_logs")}
        with target_engine.begin() as conn:
            if "latency_ms" not in existing_cols:
                conn.execute(text("ALTER TABLE copilot_audit_logs ADD COLUMN latency_ms INTEGER"))
            if "grounding_score" not in existing_cols:
                conn.execute(text("ALTER TABLE copilot_audit_logs ADD COLUMN grounding_score NUMERIC(4, 2)"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
