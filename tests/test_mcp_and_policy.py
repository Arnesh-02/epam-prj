"""Focused tests for SQLGlot policy enforcement, DB guardrails, seed SQL, and MCP primitives."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import anyio
import psycopg
from psycopg import errors as pg_errors

from app.config import Settings
from app.db import PostgresReadOnlyExecutor
from app.mcp_client import McpDataClient
from app.mcp_server import create_mcp_server
from app.sql_policy import inspect_sql_policy
from scripts.seed import resolve_seed_dsn


def _settings(db_url: str | None = "postgresql://bi_readonly:pw@localhost:5432/bi") -> Settings:
    return Settings(
        gemini_api_key="test-key",
        gemini_model="gemini-3.5-flash-lite",
        app_host="127.0.0.1",
        app_port=8000,
        log_level="INFO",
        database_url=db_url,
    )


def test_policy_allows_valid_select_cte_and_subquery() -> None:
    params = {"start_date": "2026-10-01", "end_date_exclusive": "2026-12-01"}

    simple = inspect_sql_policy(
        "SELECT DATE_TRUNC('month', business_date)::date AS month, SUM(net_sales) AS net_sales "
        "FROM analytics.sales_daily "
        "WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s "
        "GROUP BY 1 ORDER BY 1",
        params,
    )
    assert simple.allowed is True

    cte = inspect_sql_policy(
        "WITH monthly AS ("
        "  SELECT DATE_TRUNC('month', business_date)::date AS month, net_sales "
        "  FROM analytics.sales_daily "
        "  WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s"
        ") SELECT month, SUM(net_sales) AS net_sales FROM monthly GROUP BY month ORDER BY month",
        params,
    )
    assert cte.allowed is True

    subquery = inspect_sql_policy(
        "SELECT sub.month, SUM(sub.net_sales) AS net_sales "
        "FROM (SELECT DATE_TRUNC('month', business_date)::date AS month, net_sales "
        "      FROM analytics.sales_daily "
        "      WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s) AS sub "
        "GROUP BY sub.month",
        params,
    )
    assert subquery.allowed is True


def test_policy_denies_writes_ddl_multistatement_tables_and_unsafe_funcs() -> None:
    cases = [
        "DELETE FROM analytics.sales_daily",
        "INSERT INTO analytics.sales_daily (business_date) VALUES ('2026-10-01')",
        "UPDATE analytics.sales_daily SET net_sales = 0",
        "DROP TABLE analytics.sales_transactions",
        "SELECT SUM(net_sales) FROM analytics.sales_daily; DROP TABLE analytics.sales_transactions",
        "SELECT gross_amount FROM analytics.sales_transactions",
        "SELECT business_date FROM pg_catalog.pg_tables",
        "SELECT pg_sleep(5) FROM analytics.sales_daily",
        "SELECT version() FROM analytics.sales_daily",
        "SELECT * FROM analytics.sales_daily",
    ]
    for sql in cases:
        res = inspect_sql_policy(sql, {})
        assert res.allowed is False, f"Expected denial for: {sql}"
        assert res.error is not None
        assert res.error.code == "POLICY_DENIED"
        assert res.error.repairable is False


def test_policy_flags_unknown_column_as_repairable() -> None:
    res = inspect_sql_policy(
        "SELECT SUM(net_revenue) FROM analytics.sales_daily "
        "WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s",
        {"start_date": "2026-10-01", "end_date_exclusive": "2026-12-01"},
    )
    assert res.allowed is False
    assert res.error is not None
    assert res.error.code == "UNKNOWN_COLUMN"
    assert res.error.repairable is True


def test_executor_enforces_readonly_tx_timeout_and_row_truncation(monkeypatch) -> None:
    executed_statements: list[str] = []

    class FakeCursor:
        def __init__(self) -> None:
            self.description = [
                SimpleNamespace(name="month", type_code=1082),
                SimpleNamespace(name="net_sales", type_code=1700),
            ]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            executed_statements.append(sql)

        def fetchmany(self, n):
            # Return 201 rows when n == 201 to trigger truncation at 200.
            return [(date(2026, 10, 1), Decimal("10.00")) for _ in range(n)]

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def transaction(self):
            return self

        def cursor(self):
            return FakeCursor()

    monkeypatch.setattr("app.db.psycopg.connect", lambda *a, **kw: FakeConn())
    executor = PostgresReadOnlyExecutor(_settings())
    resp = executor.execute_readonly_query(
        "SELECT DATE_TRUNC('month', business_date)::date AS month, net_sales FROM analytics.sales_daily"
    )
    assert resp.ok is True
    assert resp.result is not None
    assert resp.result.returned_row_count == 200
    assert resp.result.truncated is True
    assert "SET TRANSACTION READ ONLY" in executed_statements
    assert "SET LOCAL statement_timeout = 5000" in executed_statements


def test_executor_maps_timeout_and_outage_safely(monkeypatch) -> None:
    def raise_timeout(*a, **kw):
        raise pg_errors.QueryCanceled("canceling statement due to statement timeout")

    monkeypatch.setattr("app.db.psycopg.connect", raise_timeout)
    executor = PostgresReadOnlyExecutor(_settings())
    resp = executor.execute_readonly_query(
        "SELECT SUM(net_sales) AS net_sales FROM analytics.sales_daily"
    )
    assert resp.ok is False
    assert resp.error is not None
    assert resp.error.code == "QUERY_TIMEOUT"
    assert resp.error.repairable is False

    def raise_conn_err(*a, **kw):
        raise psycopg.OperationalError("connection refused to secret-host")

    monkeypatch.setattr("app.db.psycopg.connect", raise_conn_err)
    resp2 = executor.execute_readonly_query(
        "SELECT SUM(net_sales) AS net_sales FROM analytics.sales_daily"
    )
    assert resp2.ok is False
    assert resp2.error is not None
    assert resp2.error.code == "DATA_SOURCE_UNAVAILABLE"
    assert resp2.error.repairable is False
    assert "secret-host" not in resp2.error.message


def test_mcp_server_exposes_resources_and_guards_tool() -> None:
    async def _run() -> None:
        server = create_mcp_server(executor=PostgresReadOnlyExecutor(_settings(db_url=None)))
        client = McpDataClient(server)

        schema, glossary = await client.load_context()
        assert schema["view_name"] == "analytics.sales_daily"
        assert [c["name"] for c in schema["columns"]] == [
            "business_date",
            "category",
            "gross_sales",
            "refund_amount",
            "net_sales",
        ]
        assert glossary["metrics"][0]["metric_id"] == "net_sales"

        # Direct write attempt via MCP tool must be denied before any DB call.
        write_resp = await client.execute_readonly_query(
            "DELETE FROM analytics.sales_daily", {}
        )
        assert write_resp.ok is False
        assert write_resp.error is not None
        assert write_resp.error.code == "POLICY_DENIED"
        assert write_resp.error.repairable is False

        # Direct unapproved table query via MCP tool must be denied.
        table_resp = await client.execute_readonly_query(
            "SELECT gross_amount FROM analytics.sales_transactions", {}
        )
        assert table_resp.ok is False
        assert table_resp.error is not None
        assert table_resp.error.code == "POLICY_DENIED"
        assert table_resp.error.repairable is False

    anyio.run(_run)


def test_seed_sql_files_and_dsn_resolution(monkeypatch) -> None:
    schema_sql = Path("sql/001_schema.sql").read_text(encoding="utf-8")
    seed_sql = Path("sql/002_seed.sql").read_text(encoding="utf-8")

    assert "CREATE OR REPLACE VIEW analytics.sales_daily" in schema_sql
    assert "ON CONFLICT (transaction_id) DO UPDATE" in seed_sql
    assert "cancelled" in seed_sql
    assert "refund" in seed_sql

    monkeypatch.delenv("DATABASE_ADMIN_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    try:
        resolve_seed_dsn()
        raise AssertionError("Expected RuntimeError when DSN is missing")
    except RuntimeError:
        pass
