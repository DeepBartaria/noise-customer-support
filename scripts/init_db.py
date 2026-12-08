from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import inspect

from backend.database import SessionLocal, active_database_url, engine, ensure_schema_columns
from backend.seed_data import seed_database


def main() -> None:
    print(f"Database URL target: {active_database_url}")
    print(f"SQLAlchemy dialect : {engine.dialect.name}")
    ensure_schema_columns(engine)
    with SessionLocal() as db:
        counts = seed_database(db)
    inspector = inspect(engine)
    tables = [t for t in inspector.get_table_names() if t.startswith("copilot_")]
    print(f"Created/verified tables: {sorted(tables)}")
    print(f"Seeded counts: {counts}")


if __name__ == "__main__":
    main()
