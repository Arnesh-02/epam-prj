"""Official MCP Python SDK server exposing read-only analytics schema, glossary, and query tool."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from app.config import load_settings
from app.db import PostgresReadOnlyExecutor
from app.schemas import McpQueryResponse
from app.semantic_context import get_metrics_glossary, get_schema_catalog


def create_mcp_server(
    executor: PostgresReadOnlyExecutor | None = None,
) -> MCPServer:
    """Build the Phase 2 MCPServer instance with guarded database access."""
    mcp = MCPServer(
        "bi-analyst-data-service",
        instructions=(
            "Private read-only BI data service exposing approved schema catalog, "
            "metric glossary, and guarded PostgreSQL query execution."
        ),
    )

    @mcp.resource(
        "db://schema/catalog",
        name="schema_catalog",
        description="Approved view name, columns, types, and supported groupings.",
        mime_type="application/json",
    )
    def schema_catalog() -> str:
        return json.dumps(get_schema_catalog(), indent=2)

    @mcp.resource(
        "db://glossary/metrics",
        name="metrics_glossary",
        description="Confirmed net_sales metric definition, date basis, and allowed groupings.",
        mime_type="application/json",
    )
    def metrics_glossary() -> str:
        return json.dumps(get_metrics_glossary(), indent=2)

    @mcp.tool(
        name="execute_readonly_query",
        description=(
            "Validate SQL policy with SQLGlot and execute one read-only "
            "parameterized SELECT query over analytics.sales_daily."
        ),
    )
    def execute_readonly_query(
        sql: str,
        parameters: dict[str, Any] | None = None,
    ) -> McpQueryResponse:
        active_executor = executor or PostgresReadOnlyExecutor(load_settings())
        return active_executor.execute_readonly_query(sql, parameters)

    return mcp


mcp_server = create_mcp_server()


if __name__ == "__main__":
    settings = load_settings()
    mcp_server.run(
        transport="streamable-http",
        host=settings.mcp_host,
        port=settings.mcp_port,
        streamable_http_path=settings.mcp_path,
    )
