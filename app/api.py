"""FastAPI application and Phase 1 HTTP routes."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import Body, Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.analysis_store import AnalysisRecord, AnalysisStore
from app.config import Settings, load_settings
from app.gemini_service import (
    GeminiConfigurationError,
    GeminiInvalidOutputError,
    GeminiPlanService,
    GeminiUpstreamError,
    PlanGenerator,
    format_answer_from_rows,
)
from app.mcp_client import McpDataClient, McpDataGateway, McpUnavailableError
from app.schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    ErrorResponse,
    ExecutionStatus,
    GeminiPlanOutput,
    HealthResponse,
    PlanDetails,
    QueryExecutionResult,
    TraceStep,
    VisualizationSessionRequest,
    VisualizationSessionResponse,
    VisualizationStatus,
)
from app.tableau_service import (
    TableauAccessDeniedError,
    TableauEmbedService,
    TableauNotConfiguredError,
    TableauUnsupportedViewError,
    resolve_visualization_status,
)

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


def get_settings() -> Settings:
    """Dependency returning current environment settings."""
    return load_settings()


def get_plan_generator(settings: Settings = Depends(get_settings)) -> PlanGenerator:
    """Dependency returning the Gemini plan generator."""
    return GeminiPlanService(settings)


def get_mcp_client(settings: Settings = Depends(get_settings)) -> McpDataGateway:
    """Dependency returning the MCP data client."""
    return McpDataClient(settings.mcp_server_url)


def get_analysis_store(settings: Settings = Depends(get_settings)) -> AnalysisStore:
    """Dependency returning the persistent metadata store for analysis records."""
    return AnalysisStore(settings.analysis_store_path)


def get_tableau_service(
    settings: Settings = Depends(get_settings),
) -> TableauEmbedService:
    """Dependency returning the server-side Tableau embed session service."""
    return TableauEmbedService(settings)


def _extract_parameters(plan_output: GeminiPlanOutput) -> dict[str, Any]:
    if plan_output.parameters is None:
        return {}
    return {
        "start_date": plan_output.parameters.start_date,
        "end_date_exclusive": plan_output.parameters.end_date_exclusive,
    }


def _build_non_executed_response(
    *,
    request_id: str,
    conversation_id: str | None,
    plan_output: GeminiPlanOutput,
    response_status: str,
    answer: str | None,
    execution_status: ExecutionStatus,
    trace: list[TraceStep],
) -> AnalyzeResponse:
    """Map clarification, unsupported, or blocked outcomes to AnalyzeResponse."""
    return AnalyzeResponse(
        request_id=request_id,
        analysis_id=request_id,
        conversation_id=conversation_id,
        status=response_status,  # type: ignore[arg-type]
        answer=answer,
        plan=PlanDetails(
            intent=plan_output.intent,
            metric_id=plan_output.metric_id,
            start_date=plan_output.start_date,
            end_date_exclusive=plan_output.end_date_exclusive,
            group_by=plan_output.group_by,
            clarification_question=plan_output.clarification_question,
        ),
        sql_draft=plan_output.sql_draft,
        executed_sql=None,
        parameters=_extract_parameters(plan_output)
        if plan_output.status == "planned"
        else {},
        execution=execution_status,
        visualization=VisualizationStatus(provider="tableau", status="not_ready"),
        trace=trace,
    )


def _build_completed_response(
    *,
    settings: Settings,
    request_id: str,
    conversation_id: str | None,
    plan_output: GeminiPlanOutput,
    initial_sql: str,
    executed_sql: str,
    parameters: dict[str, Any],
    query_result: QueryExecutionResult,
    trace: list[TraceStep],
) -> AnalyzeResponse:
    """Map successful MCP execution to a completed AnalyzeResponse."""
    answer = format_answer_from_rows(plan_output, query_result)
    viz_status = resolve_visualization_status(
        settings=settings,
        analysis_status="completed",
        metric_id=plan_output.metric_id,
        group_by=plan_output.group_by,
        start_date=plan_output.start_date,
        end_date_exclusive=plan_output.end_date_exclusive,
    )
    return AnalyzeResponse(
        request_id=request_id,
        analysis_id=request_id,
        conversation_id=conversation_id,
        status="completed",
        answer=answer,
        plan=PlanDetails(
            intent=plan_output.intent,
            metric_id=plan_output.metric_id,
            start_date=plan_output.start_date,
            end_date_exclusive=plan_output.end_date_exclusive,
            group_by=plan_output.group_by,
            clarification_question=None,
        ),
        sql_draft=initial_sql,
        executed_sql=executed_sql,
        parameters=parameters,
        execution=ExecutionStatus(
            executed=True,
            status="executed",
            message="Executed read-only query via MCP.",
            result=query_result,
        ),
        visualization=viz_status,
        trace=trace,
    )


def _persist_analysis(
    *,
    store: AnalysisStore,
    owner_user: str,
    response: AnalyzeResponse,
) -> None:
    """Persist analysis metadata server-side for subsequent visualization sessions."""
    store.save_record(
        AnalysisRecord(
            analysis_id=response.analysis_id or response.request_id,
            conversation_id=response.conversation_id,
            owner_user=owner_user,
            status=response.status,
            metric_id=response.plan.metric_id,
            start_date=response.plan.start_date,
            end_date_exclusive=response.plan.end_date_exclusive,
            group_by=list(response.plan.group_by),
            answer=response.answer,
            result=response.execution.result,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )


def create_app() -> FastAPI:
    """Create and configure the Phase 1 FastAPI application."""
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    app = FastAPI(
        title="Self-Correcting MCP-Based BI Analyst API",
        version="0.3.0",
        description="Phase 3 API with guarded MCP execution, analysis persistence, and Tableau embed sessions.",
    )

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        first_msg = errors[0].get("msg", "Invalid request payload.") if errors else "Invalid request payload."
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=ErrorResponse(
                error="invalid_request",
                message=first_msg,
            ).model_dump(),
        )

    @app.get("/health", response_model=HealthResponse)
    async def health(current_settings: Settings = Depends(get_settings)) -> HealthResponse:
        return HealthResponse(
            phase=3,
            gemini_configured=current_settings.gemini_configured,
            database_configured=current_settings.database_configured,
            tableau_configured=current_settings.tableau_configured,
            mcp_server_url=current_settings.mcp_server_url,
            model=current_settings.gemini_model,
        )

    @app.post(
        "/api/v1/analyses/{analysis_id}/visualization-session",
        response_model=VisualizationSessionResponse,
        responses={
            403: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
        },
    )
    async def create_visualization_session(
        analysis_id: str,
        payload: VisualizationSessionRequest | None = Body(default=None),
        current_settings: Settings = Depends(get_settings),
        store: AnalysisStore = Depends(get_analysis_store),
        tableau_service: TableauEmbedService = Depends(get_tableau_service),
    ) -> VisualizationSessionResponse | JSONResponse:
        _ = payload
        record = store.get_record(analysis_id)
        if record is None:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=ErrorResponse(
                    error="analysis_not_found",
                    message="Requested analysis record was not found.",
                    request_id=analysis_id,
                ).model_dump(),
            )

        try:
            return tableau_service.create_embed_session(
                record,
                current_user=current_settings.current_app_user,
            )
        except TableauAccessDeniedError:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content=ErrorResponse(
                    error="forbidden",
                    message="You do not have access to this analysis visualization.",
                    request_id=analysis_id,
                ).model_dump(),
            )
        except TableauUnsupportedViewError as exc:
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content=ErrorResponse(
                    error="visualization_not_supported",
                    message=str(exc),
                    request_id=analysis_id,
                ).model_dump(),
            )
        except TableauNotConfiguredError:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=ErrorResponse(
                    error="tableau_not_configured",
                    message="Tableau embedding is not configured or unavailable on this server.",
                    request_id=analysis_id,
                ).model_dump(),
            )

    @app.post(
        "/api/v1/analyze",
        response_model=AnalyzeResponse,
        responses={
            422: {"model": ErrorResponse},
            502: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
            504: {"model": ErrorResponse},
        },
    )
    async def analyze(
        payload: AnalyzeRequest,
        current_settings: Settings = Depends(get_settings),
        planner: PlanGenerator = Depends(get_plan_generator),
        mcp_client: McpDataGateway = Depends(get_mcp_client),
        store: AnalysisStore = Depends(get_analysis_store),
    ) -> AnalyzeResponse | JSONResponse:
        request_id = str(uuid4())
        trace: list[TraceStep] = [
            TraceStep(step="request_validation", status="completed")
        ]

        try:
            schema_catalog, metrics_glossary = await mcp_client.load_context()
            trace.append(TraceStep(step="context_loading", status="completed"))
        except McpUnavailableError:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=ErrorResponse(
                    error="data_source_unavailable",
                    message="MCP data service is currently unavailable.",
                    request_id=request_id,
                ).model_dump(),
            )

        try:
            plan_output = planner.generate_plan(
                payload.question,
                schema_catalog=schema_catalog,
                metrics_glossary=metrics_glossary,
            )
            trace.append(TraceStep(step="planning", status="completed", attempt=1))
        except GeminiConfigurationError:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=ErrorResponse(
                    error="gemini_not_configured",
                    message="Gemini service is not configured. Set GEMINI_API_KEY to enable analysis planning.",
                    request_id=request_id,
                ).model_dump(),
            )
        except GeminiInvalidOutputError:
            return JSONResponse(
                status_code=status.HTTP_502_BAD_GATEWAY,
                content=ErrorResponse(
                    error="invalid_model_response",
                    message="The model returned an invalid or unsafe analysis plan.",
                    request_id=request_id,
                ).model_dump(),
            )
        except GeminiUpstreamError:
            return JSONResponse(
                status_code=status.HTTP_502_BAD_GATEWAY,
                content=ErrorResponse(
                    error="gemini_upstream_error",
                    message="Unable to generate an analysis plan from Gemini right now.",
                    request_id=request_id,
                ).model_dump(),
            )

        if plan_output.status == "needs_clarification":
            resp = _build_non_executed_response(
                request_id=request_id,
                conversation_id=payload.conversation_id,
                plan_output=plan_output,
                response_status="needs_clarification",
                answer=plan_output.clarification_question,
                execution_status=ExecutionStatus(
                    executed=False,
                    status="draft_not_executed",
                    message="Clarification requested before generating or executing SQL.",
                    result=None,
                ),
                trace=trace,
            )
            _persist_analysis(
                store=store,
                owner_user=current_settings.current_app_user,
                response=resp,
            )
            return resp

        if plan_output.status == "unsupported":
            resp = _build_non_executed_response(
                request_id=request_id,
                conversation_id=payload.conversation_id,
                plan_output=plan_output,
                response_status="unsupported",
                answer=plan_output.unsupported_reason,
                execution_status=ExecutionStatus(
                    executed=False,
                    status="draft_not_executed",
                    message="Unsupported request; no SQL executed.",
                    result=None,
                ),
                trace=trace,
            )
            _persist_analysis(
                store=store,
                owner_user=current_settings.current_app_user,
                response=resp,
            )
            return resp

        initial_sql = plan_output.sql_draft or ""
        params = _extract_parameters(plan_output)

        # Attempt 1: validate and execute through MCP.
        mcp_response = await mcp_client.execute_readonly_query(initial_sql, params)
        if mcp_response.ok and mcp_response.result is not None:
            trace.append(
                TraceStep(
                    step="validation_and_execution",
                    status="completed",
                    attempt=1,
                )
            )
            trace.append(TraceStep(step="answer_generation", status="completed"))
            resp = _build_completed_response(
                settings=current_settings,
                request_id=request_id,
                conversation_id=payload.conversation_id,
                plan_output=plan_output,
                initial_sql=initial_sql,
                executed_sql=initial_sql,
                parameters=params,
                query_result=mcp_response.result,
                trace=trace,
            )
            _persist_analysis(
                store=store,
                owner_user=current_settings.current_app_user,
                response=resp,
            )
            return resp

        first_err = mcp_response.error
        if first_err is None:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=ErrorResponse(
                    error="data_source_unavailable",
                    message="Analytics data service returned an unexpected response.",
                    request_id=request_id,
                ).model_dump(),
            )

        trace.append(
            TraceStep(
                step="validation_and_execution",
                status="blocked" if first_err.code == "POLICY_DENIED" else "failed",
                attempt=1,
                error_code=first_err.code,
                detail=first_err.message,
            )
        )

        if first_err.code == "DATA_SOURCE_UNAVAILABLE":
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=ErrorResponse(
                    error="data_source_unavailable",
                    message=first_err.message,
                    request_id=request_id,
                ).model_dump(),
            )

        if first_err.code == "QUERY_TIMEOUT":
            return JSONResponse(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                content=ErrorResponse(
                    error="query_timeout",
                    message=first_err.message,
                    request_id=request_id,
                ).model_dump(),
            )

        if first_err.code == "POLICY_DENIED" or not first_err.repairable:
            resp = _build_non_executed_response(
                request_id=request_id,
                conversation_id=payload.conversation_id,
                plan_output=plan_output,
                response_status="blocked",
                answer="The generated query was blocked by the read-only data policy and was not executed.",
                execution_status=ExecutionStatus(
                    executed=False,
                    status="blocked",
                    message=first_err.message,
                    result=None,
                ),
                trace=trace,
            )
            _persist_analysis(
                store=store,
                owner_user=current_settings.current_app_user,
                response=resp,
            )
            return resp

        # Bounded single repair attempt for repairable errors (e.g., UNKNOWN_COLUMN).
        try:
            repaired = planner.repair_sql(
                question=payload.question,
                failed_sql=initial_sql,
                safe_error=f"{first_err.code}: {first_err.message}",
                parameters=params,
                schema_catalog=schema_catalog,
                metrics_glossary=metrics_glossary,
            )
        except GeminiConfigurationError:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=ErrorResponse(
                    error="gemini_not_configured",
                    message="Gemini service is not configured.",
                    request_id=request_id,
                ).model_dump(),
            )
        except (GeminiInvalidOutputError, GeminiUpstreamError):
            return JSONResponse(
                status_code=status.HTTP_502_BAD_GATEWAY,
                content=ErrorResponse(
                    error="query_repair_failed",
                    message="Unable to repair the failed SQL draft.",
                    request_id=request_id,
                ).model_dump(),
            )

        repaired_sql = repaired.sql_draft
        if repaired_sql.strip().rstrip(";") == initial_sql.strip().rstrip(";"):
            trace.append(
                TraceStep(
                    step="sql_repair",
                    status="skipped",
                    attempt=1,
                    error_code=first_err.code,
                    detail="Model produced identical SQL; stopping without re-execution.",
                )
            )
            return JSONResponse(
                status_code=status.HTTP_502_BAD_GATEWAY,
                content=ErrorResponse(
                    error="query_repair_failed",
                    message="SQL repair did not change the failing query.",
                    request_id=request_id,
                ).model_dump(),
            )

        trace.append(TraceStep(step="sql_repair", status="completed", attempt=1))
        repaired_params = (
            {
                "start_date": repaired.parameters.start_date,
                "end_date_exclusive": repaired.parameters.end_date_exclusive,
            }
            if repaired.parameters is not None
            else params
        )

        # Attempt 2 (final): re-run entire MCP validation and execution path.
        mcp_response_2 = await mcp_client.execute_readonly_query(
            repaired_sql, repaired_params
        )
        if mcp_response_2.ok and mcp_response_2.result is not None:
            trace.append(
                TraceStep(
                    step="validation_and_execution",
                    status="completed",
                    attempt=2,
                )
            )
            trace.append(TraceStep(step="answer_generation", status="completed"))
            resp = _build_completed_response(
                settings=current_settings,
                request_id=request_id,
                conversation_id=payload.conversation_id,
                plan_output=plan_output,
                initial_sql=initial_sql,
                executed_sql=repaired_sql,
                parameters=repaired_params,
                query_result=mcp_response_2.result,
                trace=trace,
            )
            _persist_analysis(
                store=store,
                owner_user=current_settings.current_app_user,
                response=resp,
            )
            return resp

        second_err = mcp_response_2.error
        if second_err is not None:
            trace.append(
                TraceStep(
                    step="validation_and_execution",
                    status="blocked" if second_err.code == "POLICY_DENIED" else "failed",
                    attempt=2,
                    error_code=second_err.code,
                    detail=second_err.message,
                )
            )
            if second_err.code == "DATA_SOURCE_UNAVAILABLE":
                return JSONResponse(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    content=ErrorResponse(
                        error="data_source_unavailable",
                        message=second_err.message,
                        request_id=request_id,
                    ).model_dump(),
                )
            if second_err.code == "POLICY_DENIED":
                resp = _build_non_executed_response(
                    request_id=request_id,
                    conversation_id=payload.conversation_id,
                    plan_output=plan_output,
                    response_status="blocked",
                    answer="The repaired query was blocked by the read-only data policy and was not executed.",
                    execution_status=ExecutionStatus(
                        executed=False,
                        status="blocked",
                        message=second_err.message,
                        result=None,
                    ),
                    trace=trace,
                )
                _persist_analysis(
                    store=store,
                    owner_user=current_settings.current_app_user,
                    response=resp,
                )
                return resp

        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content=ErrorResponse(
                error="query_execution_failed",
                message="Query failed validation or execution after one repair attempt.",
                request_id=request_id,
            ).model_dump(),
        )

    return app


app = create_app()
