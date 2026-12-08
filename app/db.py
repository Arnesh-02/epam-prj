"""Guarded PostgreSQL read-only execution layer for the MCP data service."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
import logging
from typing import Any

import psycopg
from psycopg import errors as pg_errors

from app.config import Settings
from app.schemas import McpErrorDetail, McpQueryResponse, QueryColumn, QueryExecutionResult
from app.sql_policy import inspect_sql_policy

logger = logging.getLogger(__name__)

# Common PostgreSQL type OIDs mapped to readable column types.
_PG_OID_TYPE_MAP: dict[int, str] = {
    16: "boolean",
    20: "integer",
    21: "integer",
    23: "integer",
    25: "text",
    700: "float",
    701: "float",
    1042: "text",
    1043: "text",
    1082: "date",
    1114: "timestamp",
    1184: "timestamptz",
    1700: "numeric",
}


def _serialize_value(value: Any) -> Any:
    """Convert database cell values into JSON-safe Python primitives."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _infer_column_type(type_code: int, rows: list[tuple[Any, ...]], col_idx: int) -> str:
    if type_code in _PG_OID_TYPE_MAP:
        return _PG_OID_TYPE_MAP[type_code]
    for row in rows:
        val = row[col_idx]
        if val is None:
            continue
        if isinstance(val, bool):
            return "boolean"
        if isinstance(val, int):
            return "integer"
        if isinstance(val, Decimal):
            return "numeric"
        if isinstance(val, float):
            return "float"
        if isinstance(val, dt.date):
            return "date"
        if isinstance(val, str):
            return "text"
    return "unknown"


def _error_response(
    code: str,
    message: str,
    *,
    repairable: bool,
) -> McpQueryResponse:
    return McpQueryResponse(
        ok=False,
        result=None,
        error=McpErrorDetail(
            code=code,  # type: ignore[arg-type]
            message=message,
            repairable=repairable,
        ),
    )


class PostgresReadOnlyExecutor:
    """Executes policy-validated queries against PostgreSQL in read-only transactions."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def execute_readonly_query(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
    ) -> McpQueryResponse:
        """Validate SQL policy and execute inside a read-only PostgreSQL transaction."""
        policy = inspect_sql_policy(sql, parameters)
        if not policy.allowed or policy.normalized_sql is None:
            return McpQueryResponse(ok=False, result=None, error=policy.error)

        if not self._settings.database_configured or not self._settings.database_url:
            return _error_response(
                "DATA_SOURCE_UNAVAILABLE",
                "Analytics database is not configured or unavailable.",
                repairable=False,
            )

        timeout_ms = max(100, int(self._settings.db_query_timeout_seconds * 1000))
        max_rows = self._settings.db_max_rows
        bound_params = parameters or {}

        try:
            with psycopg.connect(
                self._settings.database_url,
                connect_timeout=5,
                autocommit=False,
            ) as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute("SET TRANSACTION READ ONLY")
                        cur.execute(f"SET LOCAL statement_timeout = {timeout_ms}")
                        cur.execute(policy.normalized_sql, bound_params)
                        description = cur.description or []
                        fetched = cur.fetchmany(max_rows + 1)

            truncated = len(fetched) > max_rows
            bounded_rows = fetched[:max_rows]
            columns = [
                QueryColumn(
                    name=desc.name,
                    type=_infer_column_type(desc.type_code, bounded_rows, idx),
                )
                for idx, desc in enumerate(description)
            ]
            col_names = [col.name for col in columns]
            json_rows = [
                {
                    col_names[idx]: _serialize_value(row[idx])
                    for idx in range(len(col_names))
                }
                for row in bounded_rows
            ]

            return McpQueryResponse(
                ok=True,
                result=QueryExecutionResult(
                    columns=columns,
                    rows=json_rows,
                    returned_row_count=len(json_rows),
                    truncated=truncated,
                ),
                error=None,
            )
        except pg_errors.QueryCanceled:
            logger.warning("PostgreSQL query timed out after %sms", timeout_ms)
            return _error_response(
                "QUERY_TIMEOUT",
                "Query exceeded the allowed execution timeout.",
                repairable=False,
            )
        except pg_errors.UndefinedColumn:
            logger.info("PostgreSQL reported an undefined column.")
            return _error_response(
                "UNKNOWN_COLUMN",
                "Query referenced a column that does not exist in analytics.sales_daily.",
                repairable=True,
            )
        except (pg_errors.InsufficientPrivilege, pg_errors.ReadOnlySqlTransaction):
            logger.warning("PostgreSQL denied query due to read-only permissions.")
            return _error_response(
                "POLICY_DENIED",
                "Query was denied by database read-only permissions.",
                repairable=False,
            )
        except (pg_errors.SyntaxError, pg_errors.UndefinedFunction, pg_errors.ProgrammingError):
            logger.info("PostgreSQL rejected invalid SQL query syntax/expression.")
            return _error_response(
                "INVALID_QUERY",
                "Query syntax or expression is invalid for the analytics view.",
                repairable=True,
            )
        except (psycopg.OperationalError, psycopg.InterfaceError):
            logger.error("PostgreSQL connection unavailable during query execution.")
            return _error_response(
                "DATA_SOURCE_UNAVAILABLE",
                "Analytics database is currently unavailable.",
                repairable=False,
            )
        except Exception as exc:
            logger.error("Unexpected database execution error: %s", type(exc).__name__)
            return _error_response(
                "DATA_SOURCE_UNAVAILABLE",
                "Analytics database execution failed safely.",
                repairable=False,
            )
