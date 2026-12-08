"""Phase 3 tests for analysis persistence, Tableau embed sessions, and UI serving."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import jwt

from app.analysis_store import AnalysisRecord, AnalysisStore
from app.api import app, get_analysis_store, get_mcp_client
from app.schemas import GeminiPlanOutput, GeminiSqlParameters
from tests.test_api import StubSuccessExecutor
from app.mcp_client import McpDataClient
from app.mcp_server import create_mcp_server

client = TestClient(app)

_SIGNING_SECRET = "test-only-tableau-connected-app-signing-secret"


def _set_tableau_env(monkeypatch) -> None:
    monkeypatch.setenv("TABLEAU_SERVER_URL", "https://tableau.example.com")
    monkeypatch.setenv(
        "TABLEAU_VIEW_MONTHLY_NET_SALES_URL",
        "https://tableau.example.com/t/demo/views/SalesWorkbook/MonthlyNetSales",
    )
    monkeypatch.setenv("TABLEAU_CONNECTED_APP_CLIENT_ID", "ca-client-id-1")
    monkeypatch.setenv("TABLEAU_CONNECTED_APP_SECRET_ID", "ca-secret-id-1")
    monkeypatch.setenv("TABLEAU_CONNECTED_APP_SECRET_VALUE", _SIGNING_SECRET)
    monkeypatch.setenv("TABLEAU_DEMO_USER", "analyst@example.com")
    monkeypatch.setenv("TABLEAU_TOKEN_TTL_SECONDS", "300")
    monkeypatch.setenv("TABLEAU_DATE_FILTER_FIELD", "business_date")


def _clear_tableau_env(monkeypatch) -> None:
    for var in (
        "TABLEAU_SERVER_URL",
        "TABLEAU_EMBED_SCRIPT_URL",
        "TABLEAU_VIEW_MONTHLY_NET_SALES_URL",
        "TABLEAU_CONNECTED_APP_CLIENT_ID",
        "TABLEAU_CONNECTED_APP_SECRET_ID",
        "TABLEAU_CONNECTED_APP_SECRET_VALUE",
        "TABLEAU_DEMO_USER",
    ):
        monkeypatch.delenv(var, raising=False)


def _setup_store_and_mcp(tmp_path: Path) -> AnalysisStore:
    store = AnalysisStore(str(tmp_path / "analysis_store.db"))
    mcp_server = create_mcp_server(executor=StubSuccessExecutor())
    mcp_client = McpDataClient(mcp_server)
    app.dependency_overrides[get_analysis_store] = lambda: store
    app.dependency_overrides[get_mcp_client] = lambda: mcp_client
    return store


def _mock_valid_gemini(monkeypatch) -> None:
    plan = GeminiPlanOutput(
        status="planned",
        intent="analytics",
        metric_id="net_sales",
        start_date="2026-10-01",
        end_date_exclusive="2026-12-01",
        group_by=["month"],
        sql_draft=(
            "SELECT DATE_TRUNC('month', business_date)::date AS month, "
            "SUM(net_sales) AS net_sales "
            "FROM analytics.sales_daily "
            "WHERE business_date >= %(start_date)s "
            "AND business_date < %(end_date_exclusive)s "
            "GROUP BY 1 ORDER BY 1"
        ),
        parameters=GeminiSqlParameters(
            start_date="2026-10-01",
            end_date_exclusive="2026-12-01",
        ),
    )
    mock_models = MagicMock()
    mock_models.generate_content.return_value = SimpleNamespace(parsed=plan, text=None)
    monkeypatch.setattr(
        "app.gemini_service.genai.Client",
        MagicMock(return_value=SimpleNamespace(models=mock_models)),
    )


def test_completed_analysis_persists_and_creates_signed_tableau_session(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _set_tableau_env(monkeypatch)
    _setup_store_and_mcp(tmp_path)
    _mock_valid_gemini(monkeypatch)

    try:
        analyze_resp = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert analyze_resp.status_code == 200
        analyze_body = analyze_resp.json()
        analysis_id = analyze_body["analysis_id"]
        assert analysis_id == analyze_body["request_id"]
        assert analyze_body["visualization"] == {
            "provider": "tableau",
            "status": "available",
            "view_key": "monthly_net_sales",
            "filters": {
                "business_date": {
                    "start": "2026-10-01",
                    "end_exclusive": "2026-12-01",
                }
            },
        }

        viz_resp = client.post(
            f"/api/v1/analyses/{analysis_id}/visualization-session",
            json={},
        )
        assert viz_resp.status_code == 200
        assert _SIGNING_SECRET not in viz_resp.text

        viz_body = viz_resp.json()
        assert viz_body["provider"] == "tableau"
        assert viz_body["status"] == "ready"
        assert viz_body["view_key"] == "monthly_net_sales"
        assert (
            viz_body["view_url"]
            == "https://tableau.example.com/t/demo/views/SalesWorkbook/MonthlyNetSales"
        )
        assert (
            viz_body["embed_script_url"]
            == "https://tableau.example.com/javascripts/api/tableau.embedding.3.latest.min.js"
        )
        assert viz_body["filter_field"] == "business_date"
        assert viz_body["filters"] == {
            "business_date": {
                "start": "2026-10-01",
                "end_exclusive": "2026-12-01",
            }
        }

        header = jwt.get_unverified_header(viz_body["token"])
        assert header["kid"] == "ca-secret-id-1"
        assert header["iss"] == "ca-client-id-1"
        claims = jwt.decode(
            viz_body["token"],
            _SIGNING_SECRET,
            algorithms=["HS256"],
            audience="tableau",
            issuer="ca-client-id-1",
        )
        assert claims["sub"] == "analyst@example.com"
        assert claims["scp"] == ["tableau:views:embed"]
        assert "jti" in claims
        assert claims["exp"] - int(datetime.now(timezone.utc).timestamp()) <= 305
    finally:
        app.dependency_overrides.clear()


def test_visualization_session_rejects_browser_supplied_urls_or_filters(
    monkeypatch, tmp_path: Path
) -> None:
    _set_tableau_env(monkeypatch)
    store = _setup_store_and_mcp(tmp_path)
    store.save_record(
        AnalysisRecord(
            analysis_id="analysis-1",
            conversation_id=None,
            owner_user="analyst@example.com",
            status="completed",
            metric_id="net_sales",
            start_date="2026-10-01",
            end_date_exclusive="2026-12-01",
            group_by=["month"],
            answer="ok",
            result=None,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    try:
        resp = client.post(
            "/api/v1/analyses/analysis-1/visualization-session",
            json={
                "view_url": "https://evil.example.com/views/Hack",
                "filters": {"business_date": {"start": "2020-01-01"}},
            },
        )
        assert resp.status_code == 422
        assert resp.json()["error"] == "invalid_request"
    finally:
        app.dependency_overrides.clear()


def test_visualization_session_returns_404_for_missing_analysis(tmp_path: Path) -> None:
    _setup_store_and_mcp(tmp_path)
    try:
        resp = client.post(
            "/api/v1/analyses/does-not-exist/visualization-session",
            json={},
        )
        assert resp.status_code == 404
        assert resp.json()["error"] == "analysis_not_found"
    finally:
        app.dependency_overrides.clear()


def test_visualization_session_returns_409_for_incomplete_or_unsupported_metric(
    monkeypatch, tmp_path: Path
) -> None:
    _set_tableau_env(monkeypatch)
    store = _setup_store_and_mcp(tmp_path)
    store.save_record(
        AnalysisRecord(
            analysis_id="clarify-1",
            conversation_id=None,
            owner_user="analyst@example.com",
            status="needs_clarification",
            metric_id=None,
            start_date=None,
            end_date_exclusive=None,
            group_by=[],
            answer="Which metric?",
            result=None,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    store.save_record(
        AnalysisRecord(
            analysis_id="unsupported-metric-1",
            conversation_id=None,
            owner_user="analyst@example.com",
            status="completed",
            metric_id="gross_sales",
            start_date="2026-10-01",
            end_date_exclusive="2026-12-01",
            group_by=["month"],
            answer="done",
            result=None,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    try:
        r1 = client.post("/api/v1/analyses/clarify-1/visualization-session", json={})
        assert r1.status_code == 409
        assert r1.json()["error"] == "visualization_not_supported"

        r2 = client.post(
            "/api/v1/analyses/unsupported-metric-1/visualization-session", json={}
        )
        assert r2.status_code == 409
        assert r2.json()["error"] == "visualization_not_supported"
    finally:
        app.dependency_overrides.clear()


def test_visualization_session_returns_503_when_tableau_unconfigured(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    _clear_tableau_env(monkeypatch)
    _setup_store_and_mcp(tmp_path)
    _mock_valid_gemini(monkeypatch)

    try:
        # Analysis still succeeds and returns rows even without Tableau config.
        analyze_resp = client.post(
            "/api/v1/analyze",
            json={"question": "What were net sales in October and November 2026?"},
        )
        assert analyze_resp.status_code == 200
        body = analyze_resp.json()
        assert body["status"] == "completed"
        assert body["execution"]["executed"] is True
        assert body["visualization"]["status"] == "unavailable"
        assert body["visualization"]["view_key"] == "monthly_net_sales"

        viz_resp = client.post(
            f"/api/v1/analyses/{body['analysis_id']}/visualization-session",
            json={},
        )
        assert viz_resp.status_code == 503
        viz_body = viz_resp.json()
        assert viz_body["error"] == "tableau_not_configured"
        assert "token" not in viz_body
    finally:
        app.dependency_overrides.clear()


def test_visualization_session_enforces_owner_access_check(
    monkeypatch, tmp_path: Path
) -> None:
    _set_tableau_env(monkeypatch)
    store = _setup_store_and_mcp(tmp_path)
    store.save_record(
        AnalysisRecord(
            analysis_id="other-user-1",
            conversation_id=None,
            owner_user="other-user@example.com",
            status="completed",
            metric_id="net_sales",
            start_date="2026-10-01",
            end_date_exclusive="2026-12-01",
            group_by=["month"],
            answer="done",
            result=None,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    try:
        resp = client.post(
            "/api/v1/analyses/other-user-1/visualization-session", json={}
        )
        assert resp.status_code == 403
        assert resp.json()["error"] == "forbidden"
    finally:
        app.dependency_overrides.clear()


def test_ui_serves_html_and_js_without_secrets() -> None:
    home = client.get("/")
    assert home.status_code == 200
    assert "MCP-Based BI Analyst" in home.text
    assert "View in Tableau" in home.text

    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "/api/v1/analyze" in js.text
    assert "/visualization-session" in js.text
    assert "applyRangeFilterAsync" in js.text
    assert "TABLEAU_CONNECTED_APP_SECRET_VALUE" not in js.text
