"""SQLGlot AST policy enforcement for read-only PostgreSQL queries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.schemas import McpErrorDetail
from app.semantic_context import APPROVED_COLUMNS, APPROVED_VIEW

_APPROVED_VIEW_LOWER = APPROVED_VIEW.lower()
_APPROVED_COLUMNS_LOWER = {col.lower() for col in APPROVED_COLUMNS}

_DISALLOWED_STATEMENT_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Command,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Set,
    exp.Copy,
    exp.Grant,
    exp.Revoke,
    exp.Merge,
    exp.Into,
    exp.Lock,
)

_ALLOWED_FUNC_TYPES = (
    exp.Abs,
    exp.Avg,
    exp.Case,
    exp.Cast,
    exp.Coalesce,
    exp.Connector,
    exp.Count,
    exp.Date,
    exp.DateTrunc,
    exp.Day,
    exp.Extract,
    exp.If,
    exp.Lower,
    exp.Max,
    exp.Min,
    exp.Month,
    exp.Nullif,
    exp.Round,
    exp.StrToDate,
    exp.Sum,
    exp.TimeToStr,
    exp.TimestampTrunc,
    exp.ToChar,
    exp.TryCast,
    exp.Upper,
    exp.Year,
)

_ALLOWED_ANONYMOUS_FUNCS = {"date_trunc", "to_char", "coalesce", "nullif", "round"}


@dataclass(frozen=True)
class PolicyCheckResult:
    """Result of SQLGlot policy inspection."""

    allowed: bool
    normalized_sql: str | None = None
    error: McpErrorDetail | None = None


def _deny(message: str) -> PolicyCheckResult:
    return PolicyCheckResult(
        allowed=False,
        error=McpErrorDetail(code="POLICY_DENIED", message=message, repairable=False),
    )


def _invalid(message: str, *, repairable: bool = True) -> PolicyCheckResult:
    return PolicyCheckResult(
        allowed=False,
        error=McpErrorDetail(code="INVALID_QUERY", message=message, repairable=repairable),
    )


def _unknown_column(column_name: str) -> PolicyCheckResult:
    return PolicyCheckResult(
        allowed=False,
        error=McpErrorDetail(
            code="UNKNOWN_COLUMN",
            message=f"Column '{column_name}' is not in the approved schema for {APPROVED_VIEW}.",
            repairable=True,
        ),
    )


def _collect_defined_aliases(tree: exp.Expression) -> set[str]:
    aliases: set[str] = set()
    for alias_node in tree.find_all(exp.Alias):
        if alias_node.alias:
            aliases.add(alias_node.alias.lower())
    for cte in tree.find_all(exp.CTE):
        alias_expr = cte.args.get("alias")
        if isinstance(alias_expr, exp.TableAlias):
            for col in alias_expr.columns:
                if col.name:
                    aliases.add(col.name.lower())
    return aliases


def _collect_relation_aliases(tree: exp.Expression) -> set[str]:
    names: set[str] = {"sales_daily"}
    for cte in tree.find_all(exp.CTE):
        if cte.alias_or_name:
            names.add(cte.alias_or_name.lower())
    for table in tree.find_all(exp.Table):
        if table.alias:
            names.add(table.alias.lower())
    for subquery in tree.find_all(exp.Subquery):
        if subquery.alias:
            names.add(subquery.alias.lower())
    return names


def inspect_sql_policy(
    sql: str,
    parameters: dict[str, Any] | None = None,
) -> PolicyCheckResult:
    """Parse and inspect a complete SQL query (including CTEs and nested subqueries)."""
    if not isinstance(sql, str) or not sql.strip():
        return _invalid("SQL query must be a non-empty string.", repairable=False)

    cleaned_sql = sql.strip()
    if cleaned_sql.endswith(";"):
        cleaned_sql = cleaned_sql[:-1].strip()
    if not cleaned_sql:
        return _invalid("SQL query cannot be empty.", repairable=False)

    if "--" in cleaned_sql or "/*" in cleaned_sql or "*/" in cleaned_sql:
        return _deny("SQL comments are not allowed.")

    try:
        statements = sqlglot.parse(cleaned_sql, read="postgres")
    except ParseError:
        return _invalid("SQL query could not be parsed as valid PostgreSQL syntax.")

    statements = [stmt for stmt in statements if stmt is not None]
    if len(statements) != 1:
        return _deny("Exactly one SQL statement is permitted per request.")

    statement = statements[0]
    if not isinstance(statement, exp.Select):
        return _deny("Only single SELECT queries are permitted.")

    # Walk the entire AST (including CTEs and nested queries).
    for node in statement.walk():
        if isinstance(node, _DISALLOWED_STATEMENT_TYPES):
            return _deny("Write, DDL, and session-control SQL statements are denied.")

        if isinstance(node, (exp.Union, exp.Intersect, exp.Except)):
            return _deny("Set operations such as UNION, INTERSECT, and EXCEPT are denied.")

        if isinstance(node, exp.Join):
            return _deny("JOINs are not permitted in Phase 2 queries.")

        if isinstance(node, exp.Star):
            return _deny("Wildcard SELECT * queries are denied.")

        if isinstance(node, exp.Anonymous):
            func_name = (node.name or "").lower()
            if func_name not in _ALLOWED_ANONYMOUS_FUNCS:
                return _deny(f"SQL function '{func_name or 'unknown'}' is not permitted.")
        elif isinstance(node, exp.Func) and not isinstance(node, _ALLOWED_FUNC_TYPES):
            return _deny(f"SQL function '{node.sql_name()}' is not permitted.")

    cte_names = {
        cte.alias_or_name.lower()
        for cte in statement.find_all(exp.CTE)
        if cte.alias_or_name
    }
    tables = list(statement.find_all(exp.Table))
    if not tables:
        return _deny(f"Query must reference the approved view {APPROVED_VIEW}.")

    for table in tables:
        table_name = (table.name or "").lower()
        db_name = (table.db or "").lower()
        catalog_name = (table.catalog or "").lower()

        if catalog_name:
            return _deny("Cross-database or catalog-qualified references are denied.")
        if not db_name and table_name in cte_names:
            continue
        full_name = f"{db_name}.{table_name}" if db_name else table_name
        if full_name != _APPROVED_VIEW_LOWER:
            return _deny(f"Access to relation '{full_name}' is denied.")

    defined_aliases = _collect_defined_aliases(statement)
    relation_aliases = _collect_relation_aliases(statement)

    for col in statement.find_all(exp.Column):
        if col.table and col.table.lower() not in relation_aliases:
            return _deny(f"Unapproved table qualifier '{col.table}' referenced.")
        col_name = (col.name or "").lower()
        if not col_name:
            continue
        if col_name not in _APPROVED_COLUMNS_LOWER and col_name not in defined_aliases:
            return _unknown_column(col.name)

    params = parameters or {}
    if not isinstance(params, dict):
        return _invalid("Query parameters must be a JSON object.", repairable=False)
    for key, val in params.items():
        if not isinstance(key, str) or not key.isidentifier():
            return _invalid("Parameter names must be valid identifiers.", repairable=False)
        if val is not None and not isinstance(val, (str, int, float, bool)):
            return _invalid(
                f"Parameter '{key}' must be a scalar value.",
                repairable=False,
            )

    placeholders = list(statement.find_all(exp.Placeholder))
    for placeholder in placeholders:
        pname = placeholder.name
        if not pname:
            return _deny("Unnamed positional placeholders are denied; use named %(param)s parameters.")
        if pname not in params:
            return _invalid(f"Missing bound parameter value for '{pname}'.")

    return PolicyCheckResult(allowed=True, normalized_sql=cleaned_sql)
