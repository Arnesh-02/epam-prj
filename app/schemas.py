"""Pydantic v2 schemas for Phase 1 API and Gemini structured output."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import MAX_CONVERSATION_ID_LENGTH, MAX_QUESTION_LENGTH


class AnalyzeRequest(BaseModel):
    """Incoming Phase 1 natural-language analytics request."""

    question: str = Field(..., description="Natural-language sales analytics question.")
    conversation_id: str | None = Field(
        default=None,
        description="Optional conversation identifier for continuity.",
    )

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        """Ensure question is non-empty after trimming and within length limits."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("question must be a non-empty string.")
        if len(cleaned) > MAX_QUESTION_LENGTH:
            raise ValueError(
                f"question must not exceed {MAX_QUESTION_LENGTH} characters."
            )
        return cleaned

    @field_validator("conversation_id")
    @classmethod
    def validate_conversation_id(cls, value: str | None) -> str | None:
        """Normalize empty conversation_id to None and enforce length cap."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > MAX_CONVERSATION_ID_LENGTH:
            raise ValueError(
                f"conversation_id must not exceed {MAX_CONVERSATION_ID_LENGTH} characters."
            )
        return cleaned


class GeminiSqlParameters(BaseModel):
    """Typed parameter bag returned by Gemini for Phase 1 monthly range queries."""

    start_date: str | None = Field(
        default=None,
        description="Inclusive start date in YYYY-MM-DD format.",
    )
    end_date_exclusive: str | None = Field(
        default=None,
        description="Exclusive end date in YYYY-MM-DD format.",
    )


class GeminiPlanOutput(BaseModel):
    """Schema-constrained structured output expected from Gemini."""

    status: Literal["planned", "needs_clarification", "unsupported"]
    intent: Literal["analytics", "clarification", "unsupported"]
    metric_id: str | None = Field(
        default=None,
        description="Set to 'net_sales' when status is 'planned', else null.",
    )
    start_date: str | None = Field(
        default=None,
        description="Inclusive start date YYYY-MM-DD when status is 'planned'.",
    )
    end_date_exclusive: str | None = Field(
        default=None,
        description="Exclusive end date YYYY-MM-DD when status is 'planned'.",
    )
    group_by: list[str] = Field(
        default_factory=list,
        description="Must be ['month'] when status is 'planned', else [].",
    )
    clarification_question: str | None = None
    unsupported_reason: str | None = None
    sql_draft: str | None = Field(
        default=None,
        description="Parameterized PostgreSQL SELECT query when status is 'planned', else null.",
    )
    parameters: GeminiSqlParameters | None = None


class GeminiSqlRepairOutput(BaseModel):
    """Schema-constrained output for a single bounded SQL repair attempt."""

    sql_draft: str = Field(..., description="Revised parameterized PostgreSQL SELECT query.")
    parameters: GeminiSqlParameters | None = None


class PlanDetails(BaseModel):
    """Public analysis plan returned by POST /api/v1/analyze."""

    intent: Literal["analytics", "clarification", "unsupported"]
    metric_id: str | None = None
    start_date: str | None = None
    end_date_exclusive: str | None = None
    group_by: list[str] = Field(default_factory=list)
    clarification_question: str | None = None


class QueryColumn(BaseModel):
    """Typed column metadata returned from MCP query execution."""

    name: str
    type: str


class QueryExecutionResult(BaseModel):
    """Structured read-only query result returned by MCP execute_readonly_query."""

    columns: list[QueryColumn] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    returned_row_count: int = 0
    truncated: bool = False


class McpErrorDetail(BaseModel):
    """Structured safe error returned from MCP to the analysis workflow."""

    code: Literal[
        "INVALID_QUERY",
        "POLICY_DENIED",
        "UNKNOWN_COLUMN",
        "QUERY_TIMEOUT",
        "RESULT_LIMIT",
        "DATA_SOURCE_UNAVAILABLE",
    ]
    message: str
    repairable: bool


class McpQueryResponse(BaseModel):
    """Guarded tool response from MCP execute_readonly_query."""

    ok: bool
    result: QueryExecutionResult | None = None
    error: McpErrorDetail | None = None


class ExecutionStatus(BaseModel):
    """Execution status and result payload in POST /api/v1/analyze."""

    executed: bool = False
    status: Literal["executed", "draft_not_executed", "blocked", "failed"] = (
        "draft_not_executed"
    )
    message: str = (
        "SQL is an unexecuted draft; database execution is not enabled."
    )
    result: QueryExecutionResult | None = None


class VisualizationStatus(BaseModel):
    """Tableau visualization availability returned with POST /api/v1/analyze."""

    provider: Literal["tableau"] = "tableau"
    status: Literal["available", "unavailable", "not_ready"] = "not_ready"
    view_key: str | None = None
    filters: dict[str, Any] = Field(default_factory=dict)


class VisualizationSessionRequest(BaseModel):
    """Optional empty request body; rejects browser-supplied URLs, workbooks, or filters."""

    model_config = ConfigDict(extra="forbid")


class VisualizationSessionResponse(BaseModel):
    """Server-signed Tableau embed session derived from stored analysis state."""

    provider: Literal["tableau"] = "tableau"
    status: Literal["ready"] = "ready"
    view_key: str
    view_url: str
    embed_script_url: str
    token: str
    filter_field: str
    filters: dict[str, Any]
    expires_at: str


class TraceStep(BaseModel):
    """Execution trace item for observability."""

    step: str
    status: Literal["completed", "skipped", "failed", "blocked"]
    attempt: int | None = None
    error_code: str | None = None
    detail: str | None = None


class AnalyzeResponse(BaseModel):
    """Response payload for POST /api/v1/analyze."""

    request_id: str
    analysis_id: str | None = None
    conversation_id: str | None = None
    status: Literal["completed", "needs_clarification", "unsupported", "blocked", "planned"]
    answer: str | None = None
    plan: PlanDetails
    sql_draft: str | None = None
    executed_sql: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    execution: ExecutionStatus = Field(default_factory=ExecutionStatus)
    visualization: VisualizationStatus = Field(default_factory=VisualizationStatus)
    trace: list[TraceStep] = Field(default_factory=list)


class HealthResponse(BaseModel):
    """Response payload for GET /health."""

    status: Literal["ok"] = "ok"
    service: str = "bi-analyst-api"
    phase: int = 2
    gemini_configured: bool
    database_configured: bool = False
    tableau_configured: bool = False
    mcp_server_url: str = ""
    model: str


class ErrorResponse(BaseModel):
    """Safe client/server error response."""

    error: str
    message: str
    request_id: str | None = None
