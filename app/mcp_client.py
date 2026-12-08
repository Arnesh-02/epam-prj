"""MCP client adapter for loading resources and executing guarded queries."""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from mcp import Client
from mcp.server.mcpserver import MCPServer

from app.schemas import McpErrorDetail, McpQueryResponse

logger = logging.getLogger(__name__)


class McpUnavailableError(RuntimeError):
    """Raised when the MCP data service cannot be reached."""


class McpDataGateway(Protocol):
    """Async interface for Phase 2 MCP resource and tool calls."""

    async def load_context(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Fetch db://schema/catalog and db://glossary/metrics."""

    async def execute_readonly_query(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
    ) -> McpQueryResponse:
        """Execute a guarded read-only SQL query via MCP."""


class McpDataClient:
    """Official MCP Client wrapper supporting Streamable HTTP URLs or in-process MCPServer."""

    def __init__(self, target: str | MCPServer) -> None:
        self._target = target

    @staticmethod
    def _extract_resource_json(read_result: Any, uri: str) -> dict[str, Any]:
        for item in getattr(read_result, "contents", []):
            text = getattr(item, "text", None)
            if isinstance(text, str) and text.strip():
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
        raise McpUnavailableError(f"MCP resource {uri} returned empty or invalid content.")

    async def load_context(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read schema catalog and metrics glossary resources from the MCP server."""
        try:
            async with Client(self._target) as client:
                schema_res = await client.read_resource("db://schema/catalog")
                glossary_res = await client.read_resource("db://glossary/metrics")
            return (
                self._extract_resource_json(schema_res, "db://schema/catalog"),
                self._extract_resource_json(glossary_res, "db://glossary/metrics"),
            )
        except McpUnavailableError:
            raise
        except Exception as exc:
            logger.error("Failed to load MCP context resources: %s", type(exc).__name__)
            raise McpUnavailableError("MCP data service is unavailable.") from exc

    async def execute_readonly_query(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
    ) -> McpQueryResponse:
        """Invoke execute_readonly_query over MCP."""
        try:
            async with Client(self._target) as client:
                call_result = await client.call_tool(
                    "execute_readonly_query",
                    {"sql": sql, "parameters": parameters or {}},
                )
        except Exception as exc:
            logger.error("MCP execute_readonly_query call failed: %s", type(exc).__name__)
            return McpQueryResponse(
                ok=False,
                result=None,
                error=McpErrorDetail(
                    code="DATA_SOURCE_UNAVAILABLE",
                    message="MCP data service is currently unavailable.",
                    repairable=False,
                ),
            )

        structured = getattr(call_result, "structured_content", None)
        if isinstance(structured, dict):
            return McpQueryResponse.model_validate(structured)

        for item in getattr(call_result, "content", []):
            text = getattr(item, "text", None)
            if isinstance(text, str) and text.strip():
                try:
                    return McpQueryResponse.model_validate_json(text)
                except Exception:
                    continue

        return McpQueryResponse(
            ok=False,
            result=None,
            error=McpErrorDetail(
                code="DATA_SOURCE_UNAVAILABLE",
                message="MCP tool returned an unreadable response.",
                repairable=False,
            ),
        )
