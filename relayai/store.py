import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from relayai.schemas import DataSource

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id             INTEGER PRIMARY KEY,
    request_id     TEXT    NOT NULL UNIQUE,
    created_at     TEXT    NOT NULL,
    source         TEXT    NOT NULL CHECK (source IN ('mock', 'real', 'none')),
    provider       TEXT,
    model          TEXT,
    status_code    INTEGER NOT NULL,
    latency_ms     REAL    NOT NULL,
    input_tokens   INTEGER,
    output_tokens  INTEGER,
    retry_count    INTEGER NOT NULL,
    failover_from  TEXT,
    error_category TEXT
)
"""

SUMMARY_SQL = """
SELECT
    COUNT(*)                                                          AS total,
    COUNT(*) FILTER (WHERE error_category IS NULL)                    AS succeeded,
    COUNT(*) FILTER (WHERE error_category IS NOT NULL)                AS failed,
    COUNT(*) FILTER (WHERE source = 'none')                           AS rejected_by_gateway,
    AVG(latency_ms) FILTER (WHERE source != 'none')                   AS avg_latency_ms,
    COALESCE(SUM(retry_count), 0)                                     AS retries,
    COUNT(failover_from)                                              AS failovers,
    COUNT(*) FILTER (WHERE failover_from IS NOT NULL
                     AND error_category IS NULL)                      AS successful_failovers,
    SUM(input_tokens)                                                 AS input_tokens,
    SUM(output_tokens)                                                AS output_tokens,
    COUNT(*) FILTER (WHERE input_tokens IS NOT NULL
                     OR output_tokens IS NOT NULL)                    AS requests_with_usage
FROM requests
WHERE :source IS NULL OR source = :source
"""

PROVIDERS_SQL = """
SELECT
    provider,
    source,
    COUNT(*)                                           AS total,
    COUNT(*) FILTER (WHERE error_category IS NULL)     AS succeeded,
    COUNT(*) FILTER (WHERE error_category IS NOT NULL) AS failed,
    AVG(latency_ms)                                    AS avg_latency_ms
FROM requests
WHERE provider IS NOT NULL AND (:source IS NULL OR source = :source)
GROUP BY provider, source
ORDER BY provider
"""

ERRORS_SQL = """
SELECT error_category AS category, COUNT(*) AS total
FROM requests
WHERE error_category IS NOT NULL AND (:source IS NULL OR source = :source)
GROUP BY error_category
ORDER BY total DESC, category
"""

RECENT_SQL = """
SELECT request_id, created_at, source, provider, model, status_code, latency_ms,
       input_tokens, output_tokens, retry_count, failover_from, error_category
FROM requests
WHERE :source IS NULL OR source = :source
ORDER BY id DESC
LIMIT :limit
"""

INSERT_SQL = """
INSERT INTO requests (
    request_id, created_at, source, provider, model, status_code, latency_ms,
    input_tokens, output_tokens, retry_count, failover_from, error_category
) VALUES (
    :request_id, :created_at, :source, :provider, :model, :status_code, :latency_ms,
    :input_tokens, :output_tokens, :retry_count, :failover_from, :error_category
)
"""


class RequestEvent(BaseModel):
    """Request metadata. Prompt and response text must never be added here."""

    request_id: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    source: DataSource
    provider: str | None
    model: str | None
    status_code: int
    latency_ms: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    retry_count: int = 0
    failover_from: str | None = None
    error_category: str | None = None


class RequestStore:
    """Opens one short-lived connection per call, so it is safe to use from worker threads."""

    def __init__(self, path: str) -> None:
        self._path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(SCHEMA)

    def record(self, event: RequestEvent) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(INSERT_SQL, event.model_dump())

    def metrics(self, source: DataSource | None = None) -> dict[str, Any]:
        parameters = {"source": source}
        with closing(self._connect()) as connection, connection:
            # One read transaction, so the three results describe the same rows.
            connection.execute("BEGIN")
            summary = dict(connection.execute(SUMMARY_SQL, parameters).fetchone())
            providers = connection.execute(PROVIDERS_SQL, parameters).fetchall()
            errors = connection.execute(ERRORS_SQL, parameters).fetchall()

        total = summary["total"]
        return {
            **summary,
            "success_rate": summary["succeeded"] / total if total else None,
            "failure_rate": summary["failed"] / total if total else None,
            "providers": [dict(row) for row in providers],
            "errors": [dict(row) for row in errors],
        }

    def recent(self, limit: int, source: DataSource | None = None) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection:
            rows = connection.execute(RECENT_SQL, {"limit": limit, "source": source}).fetchall()
        return [{**row, "failover": row["failover_from"] is not None} for row in map(dict, rows)]

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection
