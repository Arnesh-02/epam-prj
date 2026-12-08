"""Gemini structured planning client for Phase 1."""

from __future__ import annotations

from datetime import date
import logging
import re
from typing import Any, Protocol

from google import genai
from google.genai import types

from app.config import Settings
from app.schemas import GeminiPlanOutput, GeminiSqlRepairOutput, QueryExecutionResult
from app.semantic_context import (
    SUPPORTED_METRIC_ID,
    build_gemini_prompt_context,
    build_gemini_repair_context,
)

logger = logging.getLogger(__name__)

_SYSTEM_INSTRUCTION = (
    "You are a cautious Business Intelligence SQL planner for Phase 1. "
    "You must strictly follow the provided synthetic schema and rules. "
    "Never invent schema tables, columns, metrics, currency, timezone, or query results. "
    "You do NOT have database access and cannot execute SQL or call tools.\n\n"
    f"{build_gemini_prompt_context()}"
)

_SENSITIVE_QUERY_PARAM_RE = re.compile(r"(key|api_key)=([^&\s]+)", re.IGNORECASE)


class GeminiConfigurationError(RuntimeError):
    """Raised when GEMINI_API_KEY is missing."""


class GeminiUpstreamError(RuntimeError):
    """Raised when the Gemini SDK call fails."""


class GeminiInvalidOutputError(ValueError):
    """Raised when Gemini output violates the expected contract or SQL rules."""


class PlanGenerator(Protocol):
    """Protocol for dependency-injectable Phase 2 plan generation and bounded repair."""

    def generate_plan(
        self,
        question: str,
        schema_catalog: dict[str, Any] | None = None,
        metrics_glossary: dict[str, Any] | None = None,
    ) -> GeminiPlanOutput:
        """Turn a validated natural-language question into a validated plan."""

    def repair_sql(
        self,
        *,
        question: str,
        failed_sql: str,
        safe_error: str,
        parameters: dict[str, Any],
        schema_catalog: dict[str, Any] | None = None,
        metrics_glossary: dict[str, Any] | None = None,
    ) -> GeminiSqlRepairOutput:
        """Produce one revised SQL draft given a safe database/policy error."""


def redact_secrets(text: str, api_key: str | None = None) -> str:
    """Remove any occurrence of the configured API key or key query params."""
    sanitized = text
    if api_key:
        sanitized = sanitized.replace(api_key, "[REDACTED]")
    sanitized = _SENSITIVE_QUERY_PARAM_RE.sub(r"\1=[REDACTED]", sanitized)
    return sanitized


def _parse_iso_date(value: str | None, field_name: str) -> date:
    if not value:
        raise GeminiInvalidOutputError(f"Missing required date field: {field_name}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise GeminiInvalidOutputError(
            f"Invalid ISO date for {field_name}: {value}"
        ) from exc


def validate_gemini_plan_output(output: GeminiPlanOutput) -> GeminiPlanOutput:
    """Validate semantic, date, and SQL rules on Gemini's structured response."""
    if output.status == "planned":
        if output.intent != "analytics":
            raise GeminiInvalidOutputError(
                "Planned outcome must have intent='analytics'."
            )
        if output.metric_id != SUPPORTED_METRIC_ID:
            raise GeminiInvalidOutputError(
                f"Phase 1 planned outcome supports only metric_id='{SUPPORTED_METRIC_ID}'."
            )
        start = _parse_iso_date(output.start_date, "start_date")
        end_exclusive = _parse_iso_date(
            output.end_date_exclusive, "end_date_exclusive"
        )
        if start >= end_exclusive:
            raise GeminiInvalidOutputError(
                "start_date must be strictly before end_date_exclusive."
            )
        normalized_group_by = [g.strip().lower() for g in output.group_by]
        if normalized_group_by != ["month"]:
            raise GeminiInvalidOutputError(
                "Phase 1 planned outcome supports only group_by=['month']."
            )
        if output.parameters is None:
            raise GeminiInvalidOutputError(
                "Planned outcome must include parameters."
            )
        params_dict = {
            "start_date": output.parameters.start_date,
            "end_date_exclusive": output.parameters.end_date_exclusive,
        }
        if (
            params_dict["start_date"] != output.start_date
            or params_dict["end_date_exclusive"] != output.end_date_exclusive
        ):
            raise GeminiInvalidOutputError(
                "SQL parameters must match plan start_date and end_date_exclusive."
            )
        if not (output.sql_draft or "").strip():
            raise GeminiInvalidOutputError(
                "Planned outcome must include a non-empty sql_draft."
            )

        return output.model_copy(
            update={
                "group_by": ["month"],
                "clarification_question": None,
                "unsupported_reason": None,
                "sql_draft": output.sql_draft.strip(),
            }
        )

    if output.status == "needs_clarification":
        if output.intent != "clarification":
            raise GeminiInvalidOutputError(
                "needs_clarification outcome must have intent='clarification'."
            )
        question_text = (output.clarification_question or "").strip()
        if not question_text:
            raise GeminiInvalidOutputError(
                "needs_clarification outcome must include clarification_question."
            )
        return output.model_copy(
            update={
                "clarification_question": question_text,
                "unsupported_reason": None,
                "sql_draft": None,
                "parameters": None,
            }
        )

    if output.status == "unsupported":
        if output.intent != "unsupported":
            raise GeminiInvalidOutputError(
                "unsupported outcome must have intent='unsupported'."
            )
        reason = (output.unsupported_reason or "").strip()
        if not reason:
            raise GeminiInvalidOutputError(
                "unsupported outcome must include unsupported_reason."
            )
        return output.model_copy(
            update={
                "unsupported_reason": reason,
                "clarification_question": None,
                "sql_draft": None,
                "parameters": None,
            }
        )

    raise GeminiInvalidOutputError(f"Unsupported status value: {output.status}")


def format_answer_from_rows(
    plan_output: GeminiPlanOutput,
    result: QueryExecutionResult,
) -> str:
    """Construct a factual answer strictly from MCP-returned rows without inventing currency/timezone."""
    metric = plan_output.metric_id or SUPPORTED_METRIC_ID
    period = f"{plan_output.start_date} to {plan_output.end_date_exclusive} (end-exclusive)"
    if not result.rows:
        return f"No {metric} rows were returned for {period}."

    parts: list[str] = []
    numeric_total = 0.0
    has_numeric_metric = False

    for row in result.rows:
        month_val = row.get("month") or row.get("business_date") or "period"
        metric_val = row.get(metric)
        if metric_val is None:
            # Fallback to the second column if the alias differs.
            other_vals = [v for k, v in row.items() if k not in ("month", "business_date")]
            metric_val = other_vals[0] if other_vals else None
        if isinstance(metric_val, (int, float)):
            numeric_total += float(metric_val)
            has_numeric_metric = True
            parts.append(f"{month_val}: {metric_val:.2f}")
        else:
            parts.append(f"{month_val}: {metric_val}")

    summary = f"Net sales (metric: {metric}) for {period}: " + "; ".join(parts) + "."
    if has_numeric_metric and len(result.rows) > 1:
        summary += f" Total across returned periods: {numeric_total:.2f}."
    if result.truncated:
        summary += " (Result truncated at the configured row limit.)"
    return summary


class GeminiPlanService:
    """Calls google-genai with schema-constrained output and no automatic retries."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @staticmethod
    def _build_system_instruction(
        schema_catalog: dict[str, Any] | None = None,
        metrics_glossary: dict[str, Any] | None = None,
    ) -> str:
        context_text = build_gemini_prompt_context(schema_catalog, metrics_glossary)
        return (
            "You are a cautious Business Intelligence SQL planner. "
            "You must strictly follow the provided synthetic schema and rules. "
            "Never invent schema tables, columns, metrics, currency, timezone, or query results. "
            "You do NOT have database credentials and cannot execute SQL directly.\n\n"
            f"{context_text}"
        )

    def generate_plan(
        self,
        question: str,
        schema_catalog: dict[str, Any] | None = None,
        metrics_glossary: dict[str, Any] | None = None,
    ) -> GeminiPlanOutput:
        """Generate and validate a Phase 2 analysis plan from Gemini."""
        if not self._settings.gemini_configured:
            raise GeminiConfigurationError(
                "GEMINI_API_KEY is not configured in the environment."
            )

        client = genai.Client(api_key=self._settings.gemini_api_key)
        try:
            response = client.models.generate_content(
                model=self._settings.gemini_model,
                contents=f"User question: {question}",
                config=types.GenerateContentConfig(
                    system_instruction=self._build_system_instruction(
                        schema_catalog, metrics_glossary
                    ),
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=GeminiPlanOutput,
                ),
            )
        except Exception as exc:
            safe_detail = redact_secrets(
                f"{type(exc).__name__}: {exc}",
                self._settings.gemini_api_key,
            )
            logger.error(
                "Gemini API call failed for model=%s: %s",
                self._settings.gemini_model,
                safe_detail,
            )
            raise GeminiUpstreamError("Gemini request failed.") from exc

        try:
            if isinstance(response.parsed, GeminiPlanOutput):
                raw_output = response.parsed
            elif response.parsed is not None:
                raw_output = GeminiPlanOutput.model_validate(response.parsed)
            elif response.text:
                raw_output = GeminiPlanOutput.model_validate_json(response.text)
            else:
                raise GeminiInvalidOutputError("Gemini returned an empty response.")

            return validate_gemini_plan_output(raw_output)
        except GeminiInvalidOutputError as exc:
            logger.warning("Gemini structured output failed validation: %s", exc)
            raise
        except Exception as exc:
            safe_detail = redact_secrets(
                f"{type(exc).__name__}: {exc}",
                self._settings.gemini_api_key,
            )
            logger.warning("Failed to parse Gemini structured output: %s", safe_detail)
            raise GeminiInvalidOutputError(
                "Gemini returned invalid structured output."
            ) from exc

    def repair_sql(
        self,
        *,
        question: str,
        failed_sql: str,
        safe_error: str,
        parameters: dict[str, Any],
        schema_catalog: dict[str, Any] | None = None,
        metrics_glossary: dict[str, Any] | None = None,
    ) -> GeminiSqlRepairOutput:
        """Request one revised SQL draft from Gemini given a safe error message."""
        if not self._settings.gemini_configured:
            raise GeminiConfigurationError(
                "GEMINI_API_KEY is not configured in the environment."
            )

        client = genai.Client(api_key=self._settings.gemini_api_key)
        repair_prompt = (
            f"Original question: {question}\n"
            f"Failed SQL draft:\n{failed_sql}\n\n"
            f"Safe error reported:\n{safe_error}\n\n"
            f"Expected parameters: {parameters}\n"
            "Provide a corrected parameterized PostgreSQL SELECT draft."
        )
        try:
            response = client.models.generate_content(
                model=self._settings.gemini_model,
                contents=repair_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=build_gemini_repair_context(
                        schema_catalog, metrics_glossary
                    ),
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=GeminiSqlRepairOutput,
                ),
            )
        except Exception as exc:
            safe_detail = redact_secrets(
                f"{type(exc).__name__}: {exc}",
                self._settings.gemini_api_key,
            )
            logger.error(
                "Gemini repair call failed for model=%s: %s",
                self._settings.gemini_model,
                safe_detail,
            )
            raise GeminiUpstreamError("Gemini repair request failed.") from exc

        try:
            if isinstance(response.parsed, GeminiSqlRepairOutput):
                repaired = response.parsed
            elif response.parsed is not None:
                repaired = GeminiSqlRepairOutput.model_validate(response.parsed)
            elif response.text:
                repaired = GeminiSqlRepairOutput.model_validate_json(response.text)
            else:
                raise GeminiInvalidOutputError("Gemini repair returned an empty response.")

            if not repaired.sql_draft.strip():
                raise GeminiInvalidOutputError("Gemini repair returned an empty SQL draft.")
            return repaired.model_copy(update={"sql_draft": repaired.sql_draft.strip()})
        except GeminiInvalidOutputError:
            raise
        except Exception as exc:
            safe_detail = redact_secrets(
                f"{type(exc).__name__}: {exc}",
                self._settings.gemini_api_key,
            )
            logger.warning("Failed to parse Gemini repair output: %s", safe_detail)
            raise GeminiInvalidOutputError(
                "Gemini returned invalid structured repair output."
            ) from exc
