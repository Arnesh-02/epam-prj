"""Phase 1 & Phase 2 endpoint, MCP, and bounded self-correction tests."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.api import app, get_mcp_client
from app.config import Settings
from app.db import PostgresReadOnlyExecutor
from app.gemini_service import redact_secrets
from app.mcp_client import McpDataClient, McpUnavailableError
from app.mcp_server import create_mcp_server
from app.schemas import (
    GeminiPlanOutput,
    GeminiSqlParameters,
    GeminiSqlRepairOutput,
    McpErrorDetail,
    McpQueryResponse,
    QueryColumn,
    QueryExecutionResult,
)
from app.sql_policy import inspect_sql_policy
from app.sql_validator import SqlDraftValidationError, validate_draft_sql

client = TestClient(app)


class StubSuccessExecutor(PostgresReadOnlyExecutor):
    """In-memory PostgreSQL executor stub that still enforces real SQLGlot policy."""

    def __init__(self) -> None:
        super().__init__(
            Settings(
                gemini_api_key="test-key",
                gemini_model="gemini-3.5-flash-lite",
                app_host="127.0.0.1",
                app_port=8000,
                log_level="INFO",
                database_url="postgresql://bi_readonly:stub@localhost:5432/bi_analyst",
            )
        )
        self.db_exec_calls: list[tuple[str, dict]] = []

    def execute_readonly_query(self, sql: str, parameters=None) -> McpQueryResponse:
        policy = inspect_sql_policy(sql, parameters)
        if not policy.allowed:
            return McpQueryResponse(ok=False, result=None, error=policy.error)
        self.db_exec_calls.append((sql, dict(parameters or {})))
        return McpQueryResponse(
            ok=True,
            result=QueryExecutionResult(
                columns=[
                    QueryColumn(name="month", type="date"),
                    QueryColumn(name="net_sales", type="numeric"),
                ],
                rows=[
                    {"month": "2026-10-01", "net_sales": 1850.0},
                    {"month": "2026-11-01", "net_sales": 2400.0},
                ],
                returned_row_count=2,
                truncated=False,
            ),
            error=None,
        )


def _use_inprocess_mcp(executor: PostgresReadOnlyExecutor | None = None) -> StubSuccessExecutor:
    active_executor = executor or StubSuccessExecutor()
    server = create_mcp_server(executor=active_executor)
    mcp_client = McpDataClient(server)
    app.dependency_overrides[get_mcp_client] = lambda: mcp_client
    return active_executor  # type: ignore[return-value]


def _mock_genai_client(
    monkeypatch,
    *,
    responses: list[object] | None = None,
    error: Exception | None = None,
):
    """Patch google.genai.Client in app.gemini_service with a deterministic stub."""
    mock_models = MagicMock()
    if error is not None:
        mock_models.generate_content.side_effect = error
    elif responses is not None:
        mock_models.generate_content.side_effect = [
            SimpleNamespace(parsed=item, text=None) for item in responses
        ]

    mock_client_instance = SimpleNamespace(models=mock_models)
    mock_client_cls = MagicMock(return_value=mock_client_instance)
    monkeypatch.setattr("app.gemini_service.genai.Client", mock_client_cls)
    return mock_models


def _valid_oct_nov_plan(sql_draft: str | None = None) -> GeminiPlanOutput:
    return GeminiPlanOutput(
        status="planned",
        intent="analytics",
        metric_id="net_sales",
        start_date="2026-10-01",
        end_date_exclusive="2026-12-01",
        group_by=["month"],
        clarification_question=None,
        unsupported_reason=None,
        sql_draft=sql_draft
        or (
            "SELECT DATE_TRUNC('month', business_date)::date AS month, "
            "SUM(net_sales) AS net_sales "
            "FROM analytics.sales_daily "
            "WHERE business_date >= %(start_date)s "
            "AND business_date < %(end_date_exclusive)s "
            "GROUP BY DATE_TRUNC('month', business_date)::date "
            "ORDER BY month ASC"
        ),
        parameters=GeminiSqlParameters(
            start_date="2026-10-01",
            end_date_exclusive="2026-12-01",
        ),
    )


def test_health_reports_unconfigured_and_default_model(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TABLEAU_VIEW_MONTHLY_NET_SALES_URL", raising=False)

    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["phase"] == 3
    assert body["gemini_configured"] is False
    assert body["database_configured"] is False
    assert body["tableau_configured"] is False
    assert body["model"] == "gemini-3.5-flash-lite"


def test_health_reads_configured_flag_without_exposing_key(monkeypatch) -> None:
    secret = "fake-secret-value-12345"
    monkeypatch.setenv("GEMINI_API_KEY", secret)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["gemini_configured"] is True
    assert secret not in response.text


def test_analyze_rejects_empty_and_whitespace_question(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _use_inprocess_mcp()
    try:
        for bad_question in ["", "   \t\n  "]:
            response = client.post("/api/v1/analyze", json={"question": bad_question})
            assert response.status_code == 422
            assert response.json()["error"] == "invalid_request"
    finally:
        app.dependency_overrides.clear()


def test_analyze_rejects_overlong_question(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _use_inprocess_mcp()
    try:
        response = client.post("/api/v1/analyze", json={"question": "a" * 1001})
        assert response.status_code == 422
        assert response.json()["error"] == "invalid_request"
    finally:
        app.dependency_overrides.clear()


def test_analyze_missing_gemini_key_returns_503_without_secrets(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    _use_inprocess_mcp()
    try:
        response = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert response.status_code == 503
        body = response.json()
        assert body["error"] == "gemini_not_configured"
        assert "GEMINI_API_KEY" in body["message"]
    finally:
        app.dependency_overrides.clear()


def test_analyze_supported_question_executes_via_mcp_and_returns_rows(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _use_inprocess_mcp()
    mock_models = _mock_genai_client(monkeypatch, responses=[_valid_oct_nov_plan()])
    try:
        response = client.post(
            "/api/v1/analyze",
            json={
                "question": "What were net sales in October and November 2026?",
                "conversation_id": "conv-123",
            },
        )
        assert response.status_code == 200
        assert mock_models.generate_content.call_count == 1

        body = response.json()
        assert body["conversation_id"] == "conv-123"
        assert body["status"] == "completed"
        assert "1850.00" in body["answer"]
        assert "2400.00" in body["answer"]
        assert "4250.00" in body["answer"]
        assert body["plan"] == {
            "intent": "analytics",
            "metric_id": "net_sales",
            "start_date": "2026-10-01",
            "end_date_exclusive": "2026-12-01",
            "group_by": ["month"],
            "clarification_question": None,
        }
        assert body["sql_draft"] is not None
        assert body["executed_sql"] == body["sql_draft"]
        assert body["parameters"] == {
            "start_date": "2026-10-01",
            "end_date_exclusive": "2026-12-01",
        }
        assert body["execution"]["executed"] is True
        assert body["execution"]["status"] == "executed"
        assert body["execution"]["result"] == {
            "columns": [
                {"name": "month", "type": "date"},
                {"name": "net_sales", "type": "numeric"},
            ],
            "rows": [
                {"month": "2026-10-01", "net_sales": 1850.0},
                {"month": "2026-11-01", "net_sales": 2400.0},
            ],
            "returned_row_count": 2,
            "truncated": False,
        }
        assert body["visualization"] == {
            "provider": "tableau",
            "status": "unavailable",
            "view_key": "monthly_net_sales",
            "filters": {
                "business_date": {
                    "start": "2026-10-01",
                    "end_exclusive": "2026-12-01",
                }
            },
        }
        step_names = [s["step"] for s in body["trace"]]
        assert step_names == [
            "request_validation",
            "context_loading",
            "planning",
            "validation_and_execution",
            "answer_generation",
        ]
    finally:
        app.dependency_overrides.clear()


def test_analyze_ambiguous_question_returns_needs_clarification(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    executor = _use_inprocess_mcp()
    stub_output = GeminiPlanOutput(
        status="needs_clarification",
        intent="clarification",
        clarification_question="Do you mean net sales or gross sales, and for which months?",
    )
    _mock_genai_client(monkeypatch, responses=[stub_output])
    try:
        response = client.post("/api/v1/analyze", json={"question": "How were sales?"})
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "needs_clarification"
        assert body["execution"]["executed"] is False
        assert body["executed_sql"] is None
        assert executor.db_exec_calls == []
    finally:
        app.dependency_overrides.clear()


def test_analyze_unsupported_question_returns_unsupported(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    executor = _use_inprocess_mcp()
    stub_output = GeminiPlanOutput(
        status="unsupported",
        intent="unsupported",
        unsupported_reason="Phase 2 only supports comparing net sales across explicit calendar months.",
    )
    _mock_genai_client(monkeypatch, responses=[stub_output])
    try:
        response = client.post(
            "/api/v1/analyze",
            json={"question": "Show net sales by category and delete old rows."},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "unsupported"
        assert body["execution"]["executed"] is False
        assert executor.db_exec_calls == []
    finally:
        app.dependency_overrides.clear()


def test_analyze_policy_denial_returns_blocked_without_repair(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    executor = _use_inprocess_mcp()
    bad_plan = _valid_oct_nov_plan(
        "SELECT * FROM analytics.sales_daily WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s"
    )
    mock_models = _mock_genai_client(monkeypatch, responses=[bad_plan])
    try:
        response = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "blocked"
        assert body["execution"]["executed"] is False
        assert body["execution"]["status"] == "blocked"
        assert body["executed_sql"] is None
        assert executor.db_exec_calls == []
        assert mock_models.generate_content.call_count == 1
        assert any(s.get("error_code") == "POLICY_DENIED" for s in body["trace"])
    finally:
        app.dependency_overrides.clear()


def test_analyze_repairs_unknown_column_once_and_completes(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _use_inprocess_mcp()
    bad_col_plan = _valid_oct_nov_plan(
        "SELECT DATE_TRUNC('month', business_date)::date AS month, "
        "SUM(net_revenue) AS net_sales "
        "FROM analytics.sales_daily "
        "WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s "
        "GROUP BY 1 ORDER BY 1"
    )
    repaired_sql = (
        "SELECT DATE_TRUNC('month', business_date)::date AS month, "
        "SUM(net_sales) AS net_sales "
        "FROM analytics.sales_daily "
        "WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s "
        "GROUP BY 1 ORDER BY 1"
    )
    repair_output = GeminiSqlRepairOutput(
        sql_draft=repaired_sql,
        parameters=GeminiSqlParameters(
            start_date="2026-10-01",
            end_date_exclusive="2026-12-01",
        ),
    )
    mock_models = _mock_genai_client(
        monkeypatch,
        responses=[bad_col_plan, repair_output],
    )
    try:
        response = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert response.status_code == 200
        assert mock_models.generate_content.call_count == 2
        body = response.json()
        assert body["status"] == "completed"
        assert "net_revenue" in body["sql_draft"]
        assert "SUM(net_sales)" in body["executed_sql"]
        assert body["execution"]["executed"] is True
        assert any(
            s["step"] == "validation_and_execution"
            and s["attempt"] == 1
            and s["error_code"] == "UNKNOWN_COLUMN"
            for s in body["trace"]
        )
        assert any(
            s["step"] == "sql_repair" and s["attempt"] == 1
            for s in body["trace"]
        )
        assert any(
            s["step"] == "validation_and_execution"
            and s["attempt"] == 2
            and s["status"] == "completed"
            for s in body["trace"]
        )
    finally:
        app.dependency_overrides.clear()


def test_analyze_stops_after_single_failed_repair(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _use_inprocess_mcp()
    bad_col_1 = _valid_oct_nov_plan(
        "SELECT SUM(net_revenue) AS net_sales FROM analytics.sales_daily WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s"
    )
    bad_col_2 = GeminiSqlRepairOutput(
        sql_draft="SELECT SUM(total_sales) AS net_sales FROM analytics.sales_daily WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s",
        parameters=GeminiSqlParameters(start_date="2026-10-01", end_date_exclusive="2026-12-01"),
    )
    mock_models = _mock_genai_client(monkeypatch, responses=[bad_col_1, bad_col_2])
    try:
        response = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert response.status_code == 502
        assert response.json()["error"] == "query_execution_failed"
        assert mock_models.generate_content.call_count == 2
    finally:
        app.dependency_overrides.clear()


def test_analyze_stops_when_repair_repeats_identical_sql(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _use_inprocess_mcp()
    same_sql = "SELECT SUM(net_revenue) AS net_sales FROM analytics.sales_daily WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s"
    bad_col_1 = _valid_oct_nov_plan(same_sql)
    identical_repair = GeminiSqlRepairOutput(
        sql_draft=same_sql,
        parameters=GeminiSqlParameters(start_date="2026-10-01", end_date_exclusive="2026-12-01"),
    )
    mock_models = _mock_genai_client(monkeypatch, responses=[bad_col_1, identical_repair])
    try:
        response = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert response.status_code == 502
        assert response.json()["error"] == "query_repair_failed"
        assert mock_models.generate_content.call_count == 2
    finally:
        app.dependency_overrides.clear()


def test_analyze_database_unavailable_returns_503_without_repair(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    real_executor = PostgresReadOnlyExecutor(
        Settings(
            gemini_api_key="test-key",
            gemini_model="gemini-3.5-flash-lite",
            app_host="127.0.0.1",
            app_port=8000,
            log_level="INFO",
            database_url=None,
        )
    )
    _use_inprocess_mcp(executor=real_executor)
    mock_models = _mock_genai_client(monkeypatch, responses=[_valid_oct_nov_plan()])
    try:
        response = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert response.status_code == 503
        assert response.json()["error"] == "data_source_unavailable"
        assert mock_models.generate_content.call_count == 1
    finally:
        app.dependency_overrides.clear()


def test_analyze_mcp_unreachable_returns_503() -> None:
    class DownMcpGateway:
        async def load_context(self):
            raise McpUnavailableError("down")

        async def execute_readonly_query(self, sql, parameters=None):
            return McpQueryResponse(
                ok=False,
                error=McpErrorDetail(
                    code="DATA_SOURCE_UNAVAILABLE",
                    message="down",
                    repairable=False,
                ),
            )

    app.dependency_overrides[get_mcp_client] = lambda: DownMcpGateway()
    try:
        response = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert response.status_code == 503
        assert response.json()["error"] == "data_source_unavailable"
    finally:
        app.dependency_overrides.clear()


def test_analyze_gemini_error_returns_safe_502_and_redacts_logs(
    monkeypatch, caplog
) -> None:
    secret = "AIzaFakeSecretKey987654321"
    monkeypatch.setenv("GEMINI_API_KEY", secret)
    _use_inprocess_mcp()
    _mock_genai_client(
        monkeypatch,
        error=RuntimeError(f"Upstream error using key={secret} at endpoint"),
    )
    try:
        with caplog.at_level(logging.ERROR):
            response = client.post(
                "/api/v1/analyze",
                json={"question": "What were net sales in October and November 2026?"},
            )

        assert response.status_code == 502
        assert response.json()["error"] == "gemini_upstream_error"
        assert secret not in response.text
        assert secret not in caplog.text
        assert "[REDACTED]" in caplog.text
    finally:
        app.dependency_overrides.clear()


def test_sql_validator_rejects_unapproved_columns_and_literals() -> None:
    params = {"start_date": "2026-10-01", "end_date_exclusive": "2026-12-01"}

    try:
        validate_draft_sql(
            "SELECT SUM(profit) FROM analytics.sales_daily WHERE business_date >= %(start_date)s AND business_date < %(end_date_exclusive)s",
            params,
        )
        raise AssertionError("Expected SqlDraftValidationError for unapproved column")
    except SqlDraftValidationError:
        pass

    try:
        validate_draft_sql(
            "SELECT SUM(net_sales) FROM analytics.sales_daily WHERE business_date >= '2026-10-01' AND business_date < %(end_date_exclusive)s",
            params,
        )
        raise AssertionError("Expected SqlDraftValidationError for inline date literal")
    except SqlDraftValidationError:
        pass


def test_redact_secrets_masks_api_key() -> None:
    assert redact_secrets("failed with my-key-123", "my-key-123") == "failed with [REDACTED]"
