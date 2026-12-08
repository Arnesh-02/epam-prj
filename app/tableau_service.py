"""Server-side Tableau Connected Apps authentication and approved view resolution."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt

from app.analysis_store import AnalysisRecord
from app.config import Settings
from app.schemas import VisualizationSessionResponse, VisualizationStatus

# Approved mapping from (metric_id, normalized_group_by) -> view_key.
APPROVED_VIEW_MAPPINGS: dict[tuple[str, tuple[str, ...]], str] = {
    ("net_sales", ("month",)): "monthly_net_sales",
}


class TableauAccessDeniedError(PermissionError):
    """Raised when the requesting user does not own the analysis."""


class TableauUnsupportedViewError(ValueError):
    """Raised when the analysis is incomplete or lacks an approved Tableau view."""


class TableauNotConfiguredError(RuntimeError):
    """Raised when Tableau embedding URL or Connected App credentials are absent."""


def resolve_view_key(metric_id: str | None, group_by: list[str]) -> str | None:
    """Return the approved Tableau view_key for a metric and grouping, or None."""
    if not metric_id:
        return None
    normalized_group_by = tuple(item.strip().lower() for item in group_by if item.strip())
    return APPROVED_VIEW_MAPPINGS.get((metric_id.strip().lower(), normalized_group_by))


def build_date_filters(start_date: str, end_date_exclusive: str) -> dict[str, dict[str, str]]:
    """Build typed server-derived date filters from the stored analysis period."""
    return {
        "business_date": {
            "start": start_date,
            "end_exclusive": end_date_exclusive,
        }
    }


def resolve_visualization_status(
    *,
    settings: Settings,
    analysis_status: str,
    metric_id: str | None,
    group_by: list[str],
    start_date: str | None,
    end_date_exclusive: str | None,
) -> VisualizationStatus:
    """Compute visualization metadata for POST /api/v1/analyze responses."""
    if analysis_status != "completed" or not start_date or not end_date_exclusive:
        return VisualizationStatus(provider="tableau", status="not_ready")

    view_key = resolve_view_key(metric_id, group_by)
    if view_key is None:
        return VisualizationStatus(provider="tableau", status="not_ready")

    filters = build_date_filters(start_date, end_date_exclusive)
    if not settings.tableau_configured or resolve_view_url(settings, view_key) is None:
        return VisualizationStatus(
            provider="tableau",
            status="unavailable",
            view_key=view_key,
            filters=filters,
        )

    return VisualizationStatus(
        provider="tableau",
        status="available",
        view_key=view_key,
        filters=filters,
    )


def resolve_view_url(settings: Settings, view_key: str) -> str | None:
    """Resolve an approved Tableau view URL strictly from server configuration."""
    if view_key == "monthly_net_sales":
        url = settings.tableau_view_monthly_net_sales_url
        if url and url.lower().startswith(("https://", "http://")):
            return url
    return None


class TableauEmbedService:
    """Creates short-lived server-signed Tableau embed sessions from stored analyses."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def create_embed_session(
        self,
        record: AnalysisRecord,
        *,
        current_user: str,
    ) -> VisualizationSessionResponse:
        """Validate ownership and view support, then sign a short-lived Connected App JWT."""
        if record.owner_user != current_user:
            raise TableauAccessDeniedError("Access to this analysis is denied.")

        if record.status != "completed":
            raise TableauUnsupportedViewError(
                "Visualization is available only for completed analyses."
            )

        view_key = resolve_view_key(record.metric_id, record.group_by)
        if view_key is None or not record.start_date or not record.end_date_exclusive:
            raise TableauUnsupportedViewError(
                "This analysis has no approved Tableau view mapping."
            )

        view_url = resolve_view_url(self._settings, view_key)
        if not self._settings.tableau_configured or view_url is None:
            raise TableauNotConfiguredError(
                "Tableau embedding is not configured on the server."
            )

        assert self._settings.tableau_embed_script_url is not None
        assert self._settings.tableau_connected_app_client_id is not None
        assert self._settings.tableau_connected_app_secret_id is not None
        assert self._settings.tableau_connected_app_secret_value is not None
        assert self._settings.tableau_demo_user is not None

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=self._settings.tableau_token_ttl_seconds)

        payload = {
            "iss": self._settings.tableau_connected_app_client_id,
            "sub": self._settings.tableau_demo_user,
            "aud": "tableau",
            "exp": int(expires_at.timestamp()),
            "jti": str(uuid4()),
            "scp": ["tableau:views:embed"],
        }
        headers = {
            "kid": self._settings.tableau_connected_app_secret_id,
            "iss": self._settings.tableau_connected_app_client_id,
        }
        token = jwt.encode(
            payload,
            self._settings.tableau_connected_app_secret_value,
            algorithm="HS256",
            headers=headers,
        )

        return VisualizationSessionResponse(
            provider="tableau",
            status="ready",
            view_key=view_key,
            view_url=view_url,
            embed_script_url=self._settings.tableau_embed_script_url,
            token=token,
            filter_field=self._settings.tableau_date_filter_field,
            filters=build_date_filters(record.start_date, record.end_date_exclusive),
            expires_at=expires_at.isoformat(),
        )
