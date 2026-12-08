"""Environment-based configuration for Phase 1."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_DB_QUERY_TIMEOUT_SECONDS = 5.0
DEFAULT_DB_MAX_ROWS = 200
DEFAULT_MCP_HOST = "127.0.0.1"
DEFAULT_MCP_PORT = 8001
DEFAULT_MCP_PATH = "/mcp"
DEFAULT_MCP_SERVER_URL = "http://127.0.0.1:8001/mcp"
DEFAULT_ANALYSIS_STORE_PATH = str(PROJECT_ROOT / "data" / "analysis_store.db")
DEFAULT_TABLEAU_TOKEN_TTL_SECONDS = 300
MAX_TABLEAU_TOKEN_TTL_SECONDS = 600
DEFAULT_TABLEAU_DATE_FILTER_FIELD = "business_date"
DEFAULT_APP_USER = "demo-user"
MAX_QUESTION_LENGTH = 1000
MAX_CONVERSATION_ID_LENGTH = 128


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables."""

    gemini_api_key: str | None
    gemini_model: str
    app_host: str
    app_port: int
    log_level: str
    database_url: str | None = None
    db_query_timeout_seconds: float = DEFAULT_DB_QUERY_TIMEOUT_SECONDS
    db_max_rows: int = DEFAULT_DB_MAX_ROWS
    mcp_host: str = DEFAULT_MCP_HOST
    mcp_port: int = DEFAULT_MCP_PORT
    mcp_path: str = DEFAULT_MCP_PATH
    mcp_server_url: str = DEFAULT_MCP_SERVER_URL
    analysis_store_path: str = DEFAULT_ANALYSIS_STORE_PATH
    tableau_server_url: str | None = None
    tableau_site_id: str | None = None
    tableau_embed_script_url: str | None = None
    tableau_view_monthly_net_sales_url: str | None = None
    tableau_connected_app_client_id: str | None = None
    tableau_connected_app_secret_id: str | None = None
    tableau_connected_app_secret_value: str | None = None
    tableau_demo_user: str | None = None
    tableau_token_ttl_seconds: int = DEFAULT_TABLEAU_TOKEN_TTL_SECONDS
    tableau_date_filter_field: str = DEFAULT_TABLEAU_DATE_FILTER_FIELD
    max_question_length: int = MAX_QUESTION_LENGTH
    max_conversation_id_length: int = MAX_CONVERSATION_ID_LENGTH

    @property
    def gemini_configured(self) -> bool:
        """Return True when a non-empty Gemini API key is present."""
        return bool(self.gemini_api_key)

    @property
    def database_configured(self) -> bool:
        """Return True when a non-empty runtime database DSN is present."""
        return bool(self.database_url)

    @property
    def current_app_user(self) -> str:
        """Return the server-configured prototype user identity."""
        return self.tableau_demo_user or DEFAULT_APP_USER

    @property
    def tableau_configured(self) -> bool:
        """Return True when approved Tableau view URL and Connected App settings are present."""
        required = (
            self.tableau_view_monthly_net_sales_url,
            self.tableau_embed_script_url,
            self.tableau_connected_app_client_id,
            self.tableau_connected_app_secret_id,
            self.tableau_connected_app_secret_value,
            self.tableau_demo_user,
        )
        if not all(required):
            return False
        view_url = (self.tableau_view_monthly_net_sales_url or "").lower()
        script_url = (self.tableau_embed_script_url or "").lower()
        return view_url.startswith(("https://", "http://")) and script_url.startswith(
            ("https://", "http://")
        )


def _parse_int(raw: str, default: int) -> int:
    try:
        value = int(raw)
        return value if value > 0 else default
    except ValueError:
        return default


def _parse_float(raw: str, default: float) -> float:
    try:
        value = float(raw)
        return value if value > 0 else default
    except ValueError:
        return default


def load_settings() -> Settings:
    """Load fresh settings from process environment variables."""
    raw_key = os.getenv("GEMINI_API_KEY", "").strip()
    raw_model = os.getenv("GEMINI_MODEL", "").strip()
    raw_host = os.getenv("APP_HOST", "127.0.0.1").strip() or "127.0.0.1"
    raw_port = os.getenv("APP_PORT", "8000").strip() or "8000"
    raw_log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"
    raw_db_url = os.getenv("DATABASE_URL", "").strip()
    raw_timeout = os.getenv(
        "DB_QUERY_TIMEOUT_SECONDS", str(DEFAULT_DB_QUERY_TIMEOUT_SECONDS)
    ).strip()
    raw_max_rows = os.getenv("DB_MAX_ROWS", str(DEFAULT_DB_MAX_ROWS)).strip()
    raw_mcp_host = os.getenv("MCP_HOST", DEFAULT_MCP_HOST).strip() or DEFAULT_MCP_HOST
    raw_mcp_port = os.getenv("MCP_PORT", str(DEFAULT_MCP_PORT)).strip()
    raw_mcp_path = os.getenv("MCP_PATH", DEFAULT_MCP_PATH).strip() or DEFAULT_MCP_PATH
    raw_mcp_url = os.getenv("MCP_SERVER_URL", "").strip()
    raw_store_path = (
        os.getenv("ANALYSIS_STORE_PATH", "").strip() or DEFAULT_ANALYSIS_STORE_PATH
    )
    raw_tableau_server = os.getenv("TABLEAU_SERVER_URL", "").strip() or None
    raw_tableau_site = os.getenv("TABLEAU_SITE_ID", "").strip() or None
    raw_tableau_script = os.getenv("TABLEAU_EMBED_SCRIPT_URL", "").strip() or None
    if raw_tableau_script is None and raw_tableau_server:
        raw_tableau_script = (
            f"{raw_tableau_server.rstrip('/')}/javascripts/api/tableau.embedding.3.latest.min.js"
        )
    raw_tableau_view_url = (
        os.getenv("TABLEAU_VIEW_MONTHLY_NET_SALES_URL", "").strip() or None
    )
    raw_tableau_client_id = (
        os.getenv("TABLEAU_CONNECTED_APP_CLIENT_ID", "").strip() or None
    )
    raw_tableau_secret_id = (
        os.getenv("TABLEAU_CONNECTED_APP_SECRET_ID", "").strip() or None
    )
    raw_tableau_secret_val = (
        os.getenv("TABLEAU_CONNECTED_APP_SECRET_VALUE", "").strip() or None
    )
    raw_tableau_user = os.getenv("TABLEAU_DEMO_USER", "").strip() or None
    raw_tableau_ttl = os.getenv(
        "TABLEAU_TOKEN_TTL_SECONDS", str(DEFAULT_TABLEAU_TOKEN_TTL_SECONDS)
    ).strip()
    raw_tableau_filter_field = (
        os.getenv("TABLEAU_DATE_FILTER_FIELD", DEFAULT_TABLEAU_DATE_FILTER_FIELD).strip()
        or DEFAULT_TABLEAU_DATE_FILTER_FIELD
    )

    port = _parse_int(raw_port, 8000)
    mcp_port = _parse_int(raw_mcp_port, DEFAULT_MCP_PORT)
    if not raw_mcp_path.startswith("/"):
        raw_mcp_path = f"/{raw_mcp_path}"
    mcp_server_url = raw_mcp_url or f"http://{raw_mcp_host}:{mcp_port}{raw_mcp_path}"
    tableau_ttl = max(
        60,
        min(_parse_int(raw_tableau_ttl, DEFAULT_TABLEAU_TOKEN_TTL_SECONDS), MAX_TABLEAU_TOKEN_TTL_SECONDS),
    )

    return Settings(
        gemini_api_key=raw_key or None,
        gemini_model=raw_model or DEFAULT_GEMINI_MODEL,
        app_host=raw_host,
        app_port=port,
        log_level=raw_log_level,
        database_url=raw_db_url or None,
        db_query_timeout_seconds=min(
            _parse_float(raw_timeout, DEFAULT_DB_QUERY_TIMEOUT_SECONDS),
            DEFAULT_DB_QUERY_TIMEOUT_SECONDS,
        ),
        db_max_rows=min(_parse_int(raw_max_rows, DEFAULT_DB_MAX_ROWS), DEFAULT_DB_MAX_ROWS),
        mcp_host=raw_mcp_host,
        mcp_port=mcp_port,
        mcp_path=raw_mcp_path,
        mcp_server_url=mcp_server_url,
        analysis_store_path=raw_store_path,
        tableau_server_url=raw_tableau_server,
        tableau_site_id=raw_tableau_site,
        tableau_embed_script_url=raw_tableau_script,
        tableau_view_monthly_net_sales_url=raw_tableau_view_url,
        tableau_connected_app_client_id=raw_tableau_client_id,
        tableau_connected_app_secret_id=raw_tableau_secret_id,
        tableau_connected_app_secret_value=raw_tableau_secret_val,
        tableau_demo_user=raw_tableau_user,
        tableau_token_ttl_seconds=tableau_ttl,
        tableau_date_filter_field=raw_tableau_filter_field,
    )
