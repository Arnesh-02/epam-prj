"""Lightweight Phase 1 structural validation for generated SQL drafts."""

from __future__ import annotations

import re
from typing import Any

from app.semantic_context import APPROVED_COLUMNS, APPROVED_VIEW

_FORBIDDEN_KEYWORDS = {
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "create",
    "truncate",
    "grant",
    "revoke",
    "merge",
    "call",
    "execute",
    "copy",
    "vacuum",
    "set",
    "show",
    "into",
    "join",
    "union",
    "intersect",
    "except",
}

_ALLOWED_SQL_WORDS = {
    "select",
    "from",
    "where",
    "and",
    "or",
    "not",
    "in",
    "is",
    "null",
    "group",
    "by",
    "order",
    "asc",
    "desc",
    "as",
    "distinct",
    "date_trunc",
    "to_char",
    "extract",
    "year",
    "month",
    "sum",
    "coalesce",
    "cast",
    "date",
    "text",
    "varchar",
    "numeric",
    "decimal",
    "int",
    "integer",
    "round",
    "nulls",
    "first",
    "last",
    "case",
    "when",
    "then",
    "else",
    "end",
}

_APPROVED_COLUMN_SET = set(APPROVED_COLUMNS)
_ISO_DATE_LITERAL_RE = re.compile(r"'\d{4}-\d{2}-\d{2}'")
_STRING_LITERAL_RE = re.compile(r"'[^']*'")
_PARAM_PLACEHOLDER_RE = re.compile(r"%\([a-zA-Z_][a-zA-Z0-9_]*\)s")
_COMMENT_RE = re.compile(r"(--|/\*|\*/)")
_SELECT_STAR_RE = re.compile(r"\bselect\s+(?:[a-zA-Z_][a-zA-Z0-9_]*\.)?\*", re.IGNORECASE)
_ALIAS_RE = re.compile(r"\bas\s+([a-zA-Z_][a-zA-Z0-9_]*)\b", re.IGNORECASE)
_QUALIFIED_IDENT_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*)\b")
_WORD_RE = re.compile(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b")


class SqlDraftValidationError(ValueError):
    """Raised when a model-generated SQL draft fails Phase 1 safety/schema rules."""


def validate_draft_sql(sql_draft: str, parameters: dict[str, Any]) -> str:
    """Validate that sql_draft is a safe, parameterized Phase 1 SELECT draft."""
    if not isinstance(sql_draft, str) or not sql_draft.strip():
        raise SqlDraftValidationError("sql_draft must be a non-empty SQL string.")

    normalized = sql_draft.strip()
    if normalized.endswith(";"):
        normalized = normalized[:-1].strip()

    if not normalized:
        raise SqlDraftValidationError("sql_draft cannot be empty.")

    if ";" in normalized:
        raise SqlDraftValidationError("Multiple SQL statements are not allowed.")

    if _COMMENT_RE.search(normalized):
        raise SqlDraftValidationError("SQL comments are not allowed in draft queries.")

    if not re.match(r"^select\b", normalized, re.IGNORECASE):
        raise SqlDraftValidationError("Only SELECT statements are permitted.")

    if _SELECT_STAR_RE.search(normalized):
        raise SqlDraftValidationError("SELECT * is not permitted.")

    if _ISO_DATE_LITERAL_RE.search(normalized):
        raise SqlDraftValidationError(
            "Date values must be parameterized instead of hardcoded literals."
        )

    if "%(start_date)s" not in normalized or "%(end_date_exclusive)s" not in normalized:
        raise SqlDraftValidationError(
            "SQL draft must use %(start_date)s and %(end_date_exclusive)s parameters."
        )

    if "start_date" not in parameters or "end_date_exclusive" not in parameters:
        raise SqlDraftValidationError(
            "Parameters must include start_date and end_date_exclusive."
        )

    # Ensure only the approved view is referenced as a schema-qualified object.
    qualified_names = {
        match.group(1).lower() for match in _QUALIFIED_IDENT_RE.finditer(normalized)
    }
    if APPROVED_VIEW.lower() not in qualified_names:
        raise SqlDraftValidationError(
            f"SQL draft must reference the approved view {APPROVED_VIEW}."
        )
    disallowed_qualified = {
        name
        for name in qualified_names
        if name != APPROVED_VIEW.lower()
        and not name.startswith("sales_daily.")
    }
    if disallowed_qualified:
        raise SqlDraftValidationError(
            f"Unapproved relation or qualifier referenced: {sorted(disallowed_qualified)}"
        )

    # Inspect words outside string literals and parameter placeholders.
    stripped = _PARAM_PLACEHOLDER_RE.sub(" ", normalized)
    stripped = _STRING_LITERAL_RE.sub(" ", stripped)
    stripped = re.sub(
        r"\banalytics\.sales_daily\b", " ", stripped, flags=re.IGNORECASE
    )

    aliases = {match.group(1).lower() for match in _ALIAS_RE.finditer(stripped)}
    words = {match.group(0).lower() for match in _WORD_RE.finditer(stripped)}

    forbidden_found = words & _FORBIDDEN_KEYWORDS
    if forbidden_found:
        raise SqlDraftValidationError(
            f"Disallowed SQL keyword(s): {sorted(forbidden_found)}"
        )

    allowed_words = _ALLOWED_SQL_WORDS | _APPROVED_COLUMN_SET | aliases
    unknown_words = words - allowed_words
    if unknown_words:
        raise SqlDraftValidationError(
            f"Unapproved SQL identifier(s): {sorted(unknown_words)}"
        )

    return normalized + ";"
