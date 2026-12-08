"""Idempotent PostgreSQL schema and synthetic fixture seed runner."""

from __future__ import annotations

import os
from pathlib import Path
import sys

import psycopg

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_SQL_PATH = PROJECT_ROOT / "sql" / "001_schema.sql"
SEED_SQL_PATH = PROJECT_ROOT / "sql" / "002_seed.sql"


def resolve_seed_dsn() -> str:
    """Resolve the admin/seed PostgreSQL DSN without touching runtime credentials."""
    dsn = (
        os.getenv("DATABASE_ADMIN_URL", "").strip()
        or os.getenv("DATABASE_URL", "").strip()
    )
    if not dsn:
        raise RuntimeError(
            "DATABASE_ADMIN_URL or DATABASE_URL must be set to seed PostgreSQL."
        )
    return dsn


def run_seed(dsn: str) -> tuple[int, int]:
    """Apply schema and idempotent seed SQL; return (txn_count, view_row_count)."""
    schema_sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    seed_sql = SEED_SQL_PATH.read_text(encoding="utf-8")

    with psycopg.connect(dsn) as conn:
        with conn.transaction():
            conn.execute(schema_sql)
            conn.execute(seed_sql)
            txn_count = conn.execute(
                "SELECT COUNT(*) FROM analytics.sales_transactions"
            ).fetchone()[0]
            view_count = conn.execute(
                "SELECT COUNT(*) FROM analytics.sales_daily"
            ).fetchone()[0]
    return int(txn_count), int(view_count)


def main() -> int:
    try:
        dsn = resolve_seed_dsn()
        txn_count, view_count = run_seed(dsn)
    except Exception as exc:
        print(f"Seed failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(
        f"Seeded analytics.sales_transactions ({txn_count} rows) "
        f"and verified analytics.sales_daily ({view_count} daily category rows)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
