# Project Progress — Self-Correcting MCP-Based BI Analyst

## Current Status
- **Active Phase:** Phase 2 — Read-Only Database & Guarded MCP Integration
- **Status:** Implemented and unit/MCP-verified; **live PostgreSQL seeding & live DB query execution remain blocked** because PostgreSQL/Docker is not yet installed or configured on this host (per user decision, Phase 2 targets PostgreSQL as specified in `prj-desc.txt`).

## Phase 1 Baseline Confirmed
- Existing Phase 1 files verified before Phase 2 edits: `main.py`, `prj-desc.txt`, `requirements.txt`, `pyproject.toml`, `.env.example`, `app/config.py`, `app/semantic_context.py`, `app/schemas.py`, `app/sql_validator.py`, `app/gemini_service.py`, `app/api.py`, and `tests/test_api.py` (12/12 Phase 1 tests passed outside the Windows sandbox).
- `PROJECT_PROGRESS.md` and `ERROR_LOG.md` were absent at the start of Phase 2 and are created here.

## What Phase 2 Added
- **PostgreSQL Schema & Idempotent Seed (`sql/001_schema.sql`, `sql/002_seed.sql`, `scripts/seed.py`):**
  - Created `analytics.sales_transactions` base table and `analytics.sales_daily` view (`business_date`, `category`, `gross_sales`, `refund_amount`, `net_sales`), excluding cancelled orders.
  - Restricted `analytics.sales_transactions` and granted `SELECT` only on `analytics.sales_daily` to the `bi_readonly` role when present.
  - Added idempotent `ON CONFLICT (transaction_id) DO UPDATE` fixture seeding via `python -m scripts.seed`.
- **SQLGlot AST Policy & Read-Only PostgreSQL Executor (`app/sql_policy.py`, `app/db.py`):**
  - Parses complete queries (including CTEs and nested subqueries) with SQLGlot (`read="postgres"`).
  - Denies writes, DDL, multiple statements, comments, `SELECT *`, joins, set operations, unapproved tables, and unsafe functions (`POLICY_DENIED`, `repairable=False`).
  - Flags unapproved column names as `UNKNOWN_COLUMN` (`repairable=True`).
  - Executes via Psycopg 3 inside `SET TRANSACTION READ ONLY` with `SET LOCAL statement_timeout = 5000` (5s default) and a 200-row result limit (`truncated` flag).
- **MCP Data Service & Client (`app/mcp_server.py`, `app/mcp_client.py`):**
  - Built with official MCP Python SDK `mcp` 2.3.0 (`MCPServer`) over Streamable HTTP (`/mcp`, default `http://127.0.0.1:8001/mcp`).
  - Exposes resources `db://schema/catalog` and `db://glossary/metrics`, and guarded tool `execute_readonly_query(sql, parameters)`.
- **API & Bounded Self-Correction (`app/api.py`, `app/gemini_service.py`, `app/schemas.py`):**
  - Preserved Phase 1 `POST /api/v1/analyze` contract and extended responses with `executed_sql`, `status="completed" | "blocked"`, `execution.result` (`columns`, `rows`, `returned_row_count`, `truncated`), and trace steps (`request_validation`, `context_loading`, `planning`, `validation_and_execution`, `sql_repair`, `answer_generation`).
  - Added single-attempt bounded SQL repair for repairable errors (`UNKNOWN_COLUMN` / `INVALID_QUERY`), stopping on policy denials, timeouts, unavailable services, or identical repeated SQL.
  - Added `format_answer_from_rows` so answers use only MCP-returned rows without inventing currency or timezone.

## Synthetic Fixture & Metric Rules (Non-Production Demo Data)
- **Metric (`net_sales`):** `gross_sales - refund_amount`, excluding `order_status = 'cancelled'`, filtered by `business_date >= start_date AND business_date < end_date_exclusive`.
- **Synthetic Fixture Totals (`sql/002_seed.sql`):**
  - **October 2026 (`2026-10-01`):** `TXN-2026-10-01` (+1200.00 Electronics), `TXN-2026-10-02` (+800.00 Home), `TXN-2026-10-03` (-150.00 Electronics refund), `TXN-2026-10-04` (500.00 Home cancelled, excluded) -> **`net_sales = 1850.00`**
  - **November 2026 (`2026-11-01`):** `TXN-2026-11-01` (+1500.00 Electronics), `TXN-2026-11-02` (+950.00 Apparel), `TXN-2026-11-03` (-50.00 Apparel refund) -> **`net_sales = 2400.00`**
  - **Combined Oct–Nov 2026:** **`4250.00`**
  - **December 2026 (`2026-12-05`):** `TXN-2026-12-01` (+600.00 Home) — out-of-range control row excluded from Oct–Nov queries.

## Exact Files Created or Changed in Phase 2
- `requirements.txt` (section-edited)
- `.env.example` (fully replaced)
- `sql/001_schema.sql` (created)
- `sql/002_seed.sql` (created)
- `scripts/seed.py` (created)
- `app/config.py` (section-edited)
- `app/semantic_context.py` (section-edited)
- `app/schemas.py` (section-edited)
- `app/sql_policy.py` (created)
- `app/db.py` (created)
- `app/mcp_server.py` (created)
- `app/mcp_client.py` (created)
- `app/gemini_service.py` (section-edited)
- `app/api.py` (section-edited)
- `tests/test_api.py` (section-edited)
- `tests/test_mcp_and_policy.py` (created)
- `PROJECT_PROGRESS.md` (created)
- `ERROR_LOG.md` (created)

## Commands & Checks Run
- `.\.venv\Scripts\python.exe -m pytest -v` (outside sandbox): **24 passed in 3.24s** (covers Phase 1 & Phase 2 endpoint contracts, SQLGlot policy, mocked PostgreSQL read-only executor, bounded repair, policy denials, DB/MCP unavailability, and in-process MCP resources/tool).
- Live Streamable HTTP MCP check (`python -m app.mcp_server` + `McpDataClient("http://127.0.0.1:8001/mcp")`): **Passed** — read `db://schema/catalog` (`analytics.sales_daily`) and `db://glossary/metrics` (`net_sales`), denied `DELETE FROM analytics.sales_daily` (`POLICY_DENIED`, `repairable=False`), and denied `SELECT gross_amount FROM analytics.sales_transactions` (`POLICY_DENIED`, `repairable=False`).
- Live FastAPI + MCP check (`uvicorn main:app` + `python -m app.mcp_server`): `GET /health` returned `200`, empty question returned `422`. Live `POST /api/v1/analyze` with `gemini-3.5-flash-lite` initially failed schema validation on `group_by` (fixed in `app/schemas.py` / `app/semantic_context.py` / `app/gemini_service.py`); follow-up live probe hit temporary Gemini `503 UNAVAILABLE` high-demand error, returning safe HTTP `502` (`gemini_upstream_error`).
- Live PostgreSQL seeding (`python -m scripts.seed`) and live DB-backed end-to-end execution: **Blocked / Not run** (no PostgreSQL server or Docker installed on host).

## Current Blockers
1. **No local PostgreSQL instance or Docker:** Live `python -m scripts.seed` and live PostgreSQL query execution for October/November 2026 cannot run until PostgreSQL is provisioned and `DATABASE_ADMIN_URL` / `DATABASE_URL` are configured.
2. **Gemini hosted model transient capacity:** `gemini-3.5-flash-lite` returned `503 UNAVAILABLE` on the latest live probe; re-test when API capacity stabilizes.

## Next Phase (Phase 3)
- Implement Tableau workbook/view mapping (`monthly_net_sales`), typed filter resolution, and server-side short-lived embed-session/token generation (keeping Tableau credentials server-side), plus updating `visualization` status from `not_ready` when an approved view applies.
