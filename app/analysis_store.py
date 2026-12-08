"""Persistent server-side metadata store for completed and non-completed analyses.

Kept strictly separate from the read-only PostgreSQL analytics connection.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from app.schemas import QueryExecutionResult


@dataclass(frozen=True)
class AnalysisRecord:
    """Server-side persisted analysis state used to authorize and build embed sessions."""

    analysis_id: str
    conversation_id: str | None
    owner_user: str
    status: str
    metric_id: str | None
    start_date: str | None
    end_date_exclusive: str | None
    group_by: list[str]
    answer: str | None
    result: QueryExecutionResult | None
    created_at: str


class AnalysisStore:
    """SQLite-backed metadata store for trusted server-side analysis state."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS analysis_records (
                    analysis_id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    owner_user TEXT NOT NULL,
                    status TEXT NOT NULL,
                    metric_id TEXT,
                    start_date TEXT,
                    end_date_exclusive TEXT,
                    group_by_json TEXT NOT NULL,
                    answer TEXT,
                    result_json TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def save_record(self, record: AnalysisRecord) -> None:
        """Persist an analysis record by analysis_id."""
        created = record.created_at or datetime.now(timezone.utc).isoformat()
        result_json = (
            record.result.model_dump_json() if record.result is not None else None
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO analysis_records (
                    analysis_id,
                    conversation_id,
                    owner_user,
                    status,
                    metric_id,
                    start_date,
                    end_date_exclusive,
                    group_by_json,
                    answer,
                    result_json,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(analysis_id) DO UPDATE SET
                    conversation_id = excluded.conversation_id,
                    owner_user = excluded.owner_user,
                    status = excluded.status,
                    metric_id = excluded.metric_id,
                    start_date = excluded.start_date,
                    end_date_exclusive = excluded.end_date_exclusive,
                    group_by_json = excluded.group_by_json,
                    answer = excluded.answer,
                    result_json = excluded.result_json
                """,
                (
                    record.analysis_id,
                    record.conversation_id,
                    record.owner_user,
                    record.status,
                    record.metric_id,
                    record.start_date,
                    record.end_date_exclusive,
                    json.dumps(record.group_by),
                    record.answer,
                    result_json,
                    created,
                ),
            )
            conn.commit()

    def get_record(self, analysis_id: str) -> AnalysisRecord | None:
        """Load a persisted analysis record by ID."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM analysis_records WHERE analysis_id = ?",
                (analysis_id,),
            ).fetchone()
        if row is None:
            return None

        result = (
            QueryExecutionResult.model_validate_json(row["result_json"])
            if row["result_json"]
            else None
        )
        return AnalysisRecord(
            analysis_id=row["analysis_id"],
            conversation_id=row["conversation_id"],
            owner_user=row["owner_user"],
            status=row["status"],
            metric_id=row["metric_id"],
            start_date=row["start_date"],
            end_date_exclusive=row["end_date_exclusive"],
            group_by=json.loads(row["group_by_json"]),
            answer=row["answer"],
            result=result,
            created_at=row["created_at"],
        )
