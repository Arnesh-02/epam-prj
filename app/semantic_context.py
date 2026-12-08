"""Approved synthetic semantic context and prototype assumptions for Phase 1."""

from __future__ import annotations

from dataclasses import dataclass


APPROVED_VIEW = "analytics.sales_daily"
APPROVED_COLUMNS: tuple[str, ...] = (
    "business_date",
    "category",
    "gross_sales",
    "refund_amount",
    "net_sales",
)
SUPPORTED_METRIC_ID = "net_sales"
SUPPORTED_GROUP_BY: tuple[str, ...] = ("month",)


@dataclass(frozen=True)
class Phase1SemanticContext:
    """Minimal approved synthetic schema and metric rules for Phase 1 planning."""

    view_name: str = APPROVED_VIEW
    columns: tuple[str, ...] = APPROVED_COLUMNS
    row_grain: str = "One row per business_date and product category."
    metric_id: str = SUPPORTED_METRIC_ID
    metric_definition: str = (
        "gross_sales minus refund_amount according to the documented date basis."
    )
    date_range_rule: str = "Start-inclusive (business_date >= start_date) and end-exclusive (business_date < end_date_exclusive)."
    supported_grouping: str = "Calendar month (DATE_TRUNC('month', business_date)::date)."
    prototype_assumptions: tuple[str, ...] = (
        "Phase 1 supports only one synthetic dataset view: analytics.sales_daily.",
        "Phase 1 supports only one metric: net_sales.",
        "Phase 1 supports only one question type: comparing net sales across explicit calendar months.",
        "Reporting timezone, refund date basis, and cancellation details are not yet confirmed in prj-desc.txt and must not be invented.",
        "Currency is shown as INR in a sample payload in prj-desc.txt but is not yet formally documented in the metric glossary; do not invent currency or timezone in answers.",
    )


SEMANTIC_CONTEXT = Phase1SemanticContext()


def get_schema_catalog() -> dict[str, object]:
    """Return structured schema catalog metadata for the MCP db://schema/catalog resource."""
    return {
        "view_name": SEMANTIC_CONTEXT.view_name,
        "row_grain": SEMANTIC_CONTEXT.row_grain,
        "columns": [
            {"name": "business_date", "type": "date", "description": "Business transaction date (reporting date)."},
            {"name": "category", "type": "text", "description": "Product category."},
            {"name": "gross_sales", "type": "numeric", "description": "Completed sales amount before refunds."},
            {"name": "refund_amount", "type": "numeric", "description": "Refunded amount on business_date."},
            {"name": "net_sales", "type": "numeric", "description": "Gross sales minus refunds."},
        ],
        "supported_groupings": list(SUPPORTED_GROUP_BY),
        "date_range_rule": SEMANTIC_CONTEXT.date_range_rule,
    }


def get_metrics_glossary() -> dict[str, object]:
    """Return structured metric definitions for the MCP db://glossary/metrics resource."""
    return {
        "metrics": [
            {
                "metric_id": SEMANTIC_CONTEXT.metric_id,
                "name": "Net Sales",
                "formula": "SUM(net_sales) (equivalent to gross_sales - refund_amount per daily category row)",
                "date_basis": "business_date (start-inclusive, end-exclusive)",
                "allowed_groupings": list(SUPPORTED_GROUP_BY),
                "currency": None,
                "currency_note": (
                    "Currency is not formally confirmed in the metric glossary yet "
                    "(INR appears only in a sample payload in prj-desc.txt); do not invent currency in answers."
                ),
            }
        ],
        "ambiguous_terms": {
            "sales": "Clarify whether the user means net sales or gross sales before querying.",
        },
        "prototype_assumptions": list(SEMANTIC_CONTEXT.prototype_assumptions),
    }


def build_gemini_prompt_context(
    schema_catalog: dict[str, object] | None = None,
    metrics_glossary: dict[str, object] | None = None,
) -> str:
    """Return the minimal approved synthetic schema and metric context for Gemini."""
    catalog = schema_catalog or get_schema_catalog()
    glossary = metrics_glossary or get_metrics_glossary()
    view_name = catalog.get("view_name", SEMANTIC_CONTEXT.view_name)
    raw_cols = catalog.get("columns", [])
    if isinstance(raw_cols, list) and raw_cols and isinstance(raw_cols[0], dict):
        columns_csv = ", ".join(
            f"{col['name']} ({col['type']})" for col in raw_cols
        )
    else:
        columns_csv = ", ".join(SEMANTIC_CONTEXT.columns)

    metrics_list = glossary.get("metrics", [])
    metric_line = SEMANTIC_CONTEXT.metric_definition
    if isinstance(metrics_list, list) and metrics_list:
        first = metrics_list[0]
        if isinstance(first, dict):
            metric_line = (
                f"{first.get('formula', SEMANTIC_CONTEXT.metric_definition)} "
                f"[date_basis: {first.get('date_basis', SEMANTIC_CONTEXT.date_range_rule)}]"
            )

    return (
        "Approved Synthetic Schema & Metric Context (Phase 2):\n"
        f"- Approved view: {view_name}\n"
        f"- Row grain: {catalog.get('row_grain', SEMANTIC_CONTEXT.row_grain)}\n"
        f"- Approved columns: {columns_csv}\n"
        f"- Supported metric_id: {SEMANTIC_CONTEXT.metric_id}\n"
        f"- Metric definition: {metric_line}\n"
        "- Ambiguous 'sales' rule: If the user asks about 'sales' without specifying net sales vs gross sales, return status 'needs_clarification' with a short question asking whether they mean net sales or gross sales.\n"
        f"- Supported question type: Comparing {SEMANTIC_CONTEXT.metric_id} across explicit calendar months (at least one explicit month with year, or explicit unambiguous months).\n"
        f"- Date range convention: {catalog.get('date_range_rule', SEMANTIC_CONTEXT.date_range_rule)}\n"
        f"- Grouping convention: {SEMANTIC_CONTEXT.supported_grouping}\n"
        "- SQL dialect: PostgreSQL parameterized SELECT query.\n"
        "- SQL constraints:\n"
        f"  1. Query ONLY {view_name} using ONLY approved columns.\n"
        "  2. Never use SELECT *.\n"
        "  3. Always use named parameters %(start_date)s and %(end_date_exclusive)s in the WHERE clause; never inline date literals.\n"
        "  4. Single SELECT statement only; no writes, DDL, or multiple statements.\n"
        "- Outcomes:\n"
        "  - 'planned': Question asks for net sales across explicit month(s) with determinable start_date and end_date_exclusive. "
        "Set status='planned', intent='analytics', metric_id='net_sales', group_by=['month'], start_date, end_date_exclusive, "
        "sql_draft, and parameters={start_date, end_date_exclusive}.\n"
        "  - 'needs_clarification': Question is materially ambiguous on metric (e.g. 'sales' without net/gross) or dates (e.g. missing month/year). Return a short clarification_question and sql_draft=null.\n"
        "  - 'unsupported': Request asks for unsupported metrics (e.g. gross_sales, profit), unsupported groupings (e.g. by category, week, day), non-analytics requests, writes/DDL, or out-of-scope features. Return a clear unsupported_reason and sql_draft=null.\n"
        "- Do not invent currency, timezone, or database execution results."
    )


def build_gemini_repair_context(
    schema_catalog: dict[str, object] | None = None,
    metrics_glossary: dict[str, object] | None = None,
) -> str:
    """Return minimal context for single-attempt SQL repair."""
    return (
        "You are repairing a single failed PostgreSQL SELECT draft.\n"
        "Fix ONLY the reported SQL issue using the approved schema and metric definition below.\n"
        "Keep the same parameters %(start_date)s and %(end_date_exclusive)s, "
        "query only analytics.sales_daily, never use SELECT *, and return a single SELECT query.\n\n"
        f"{build_gemini_prompt_context(schema_catalog, metrics_glossary)}"
    )
