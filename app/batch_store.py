"""PostgreSQL state, worker leases, and webhook delivery state for SaaS Batch."""
from __future__ import annotations

from dataclasses import dataclass, field

from .batch import (
    BATCH_TTL_SECONDS, WEBHOOK_ATTEMPTS, BatchBusy, BatchConflict, BatchJobStore,
    BatchNotFound, BatchUnavailable,
)


LEASE_SECONDS = 30


@dataclass(frozen=True)
class NewBatch:
    id: str
    client_id: str
    total: int
    audio_format: str
    output: str
    input_object_key: str
    webhook_url: str | None = field(repr=False)
    webhook_secret: bytes | None = field(repr=False)


class PostgresBatchJobStore(BatchJobStore[dict]):
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        from .postgres import _connection

        return _connection(self.url, BatchUnavailable)

    def add(self, job: NewBatch, capacity: int) -> dict:
        with self._connect() as db:
            # Serialize admission across API replicas. Terminal transitions free slots in PostgreSQL.
            db.execute("SELECT pg_advisory_xact_lock(1129870403)")
            active = db.execute(
                "SELECT count(*) AS count FROM batch_jobs WHERE state IN ('queued', 'running')"
            ).fetchone()["count"]
            if active >= capacity:
                raise BatchBusy("batch queue is full", code="queue_full")
            return db.execute(
                """
                INSERT INTO batch_jobs
                    (id, client_id, total, audio_format, output, input_object_key, webhook_url, webhook_secret)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (job.id, job.client_id, job.total, job.audio_format, job.output,
                 job.input_object_key, job.webhook_url, job.webhook_secret),
            ).fetchone()

    def get(self, job_id: str, *, client_id: str | None = None) -> dict:
        with self._connect() as db:
            row = db.execute(
                """
                SELECT * FROM batch_jobs
                WHERE id = %s AND client_id = COALESCE(%s, client_id)
                  AND (finished_at IS NULL OR finished_at > now() - %s * interval '1 second')
                """,
                (job_id, client_id, BATCH_TTL_SECONDS),
            ).fetchone()
            if row is None:
                raise BatchNotFound("batch not found")
            return row

    def cancel(self, job_id: str, client_id: str) -> dict:
        with self._connect() as db:
            row = db.execute(
                """
                SELECT state FROM batch_jobs
                WHERE id = %s AND client_id = %s
                  AND (finished_at IS NULL OR finished_at > now() - %s * interval '1 second')
                FOR UPDATE
                """,
                (job_id, client_id, BATCH_TTL_SECONDS),
            ).fetchone()
            if row is None:
                raise BatchNotFound("batch not found")
            if row["state"] in ("ready", "error"):
                raise BatchConflict("batch has already finished")
            return db.execute(
                """
                UPDATE batch_jobs SET cancel_requested = true,
                    state = CASE WHEN state = 'queued' THEN 'cancelled' ELSE state END,
                    finished_at = CASE WHEN state = 'queued' THEN now() ELSE finished_at END,
                    webhook_url = CASE WHEN state = 'queued' THEN NULL ELSE webhook_url END,
                    webhook_secret = CASE WHEN state = 'queued' THEN NULL ELSE webhook_secret END,
                    updated_at = now()
                WHERE id = %s RETURNING *
                """, (job_id,),
            ).fetchone()

    def mark_dispatched(self, job_id: str) -> None:
        with self._connect() as db:
            db.execute(
                """
                UPDATE batch_jobs SET dispatch_after = now() + interval '60 seconds'
                WHERE id = %s AND state = 'queued'
                """,
                (job_id,),
            )

    def due_for_dispatch(self) -> list[str]:
        with self._connect() as db:
            rows = db.execute(
                """
                UPDATE batch_jobs SET dispatch_after = now() + interval '5 seconds'
                WHERE id IN (
                    SELECT id FROM batch_jobs
                    WHERE (state = 'queued' AND dispatch_after <= now())
                       OR (state = 'running' AND lease_until <= now() AND dispatch_after <= now())
                    ORDER BY dispatch_after LIMIT 16 FOR UPDATE SKIP LOCKED
                ) RETURNING id
                """
            ).fetchall()
            return [row["id"] for row in rows]

    def claim(self, job_id: str, lease_id: str) -> dict | None:
        with self._connect() as db:
            return db.execute(
                """
                UPDATE batch_jobs SET state = 'running', lease_id = %s,
                    lease_until = now() + %s * interval '1 second',
                    dispatch_after = now(), completed = 0, overflow_cues = 0, updated_at = now()
                WHERE id = %s AND (state = 'queued' OR (state = 'running' AND lease_until <= now()))
                RETURNING *
                """, (lease_id, LEASE_SECONDS, job_id),
            ).fetchone()

    def renew(self, job_id: str, lease_id: str) -> bool | None:
        with self._connect() as db:
            row = db.execute(
                """
                UPDATE batch_jobs SET lease_until = now() + %s * interval '1 second'
                WHERE id = %s AND lease_id = %s AND lease_until > now()
                RETURNING cancel_requested
                """, (LEASE_SECONDS, job_id, lease_id),
            ).fetchone()
            return None if row is None else row["cancel_requested"]

    def progress(self, job_id: str, lease_id: str, completed: int, overflow: int) -> bool:
        with self._connect() as db:
            return bool(db.execute(
                """
                UPDATE batch_jobs SET completed = %s, overflow_cues = %s, updated_at = now()
                WHERE id = %s AND lease_id = %s AND lease_until > now() AND NOT cancel_requested
                """, (completed, overflow, job_id, lease_id),
            ).rowcount)

    def finish(self, job_id: str, lease_id: str, state: str, key: str | None, error: str | None) -> str | None:
        with self._connect() as db:
            row = db.execute(
                """
                UPDATE batch_jobs SET
                    state = CASE WHEN cancel_requested THEN 'cancelled' ELSE %s END,
                    object_key = CASE WHEN cancel_requested THEN NULL ELSE %s END,
                    error = CASE WHEN cancel_requested THEN NULL ELSE %s END,
                    finished_at = now(), updated_at = now(), lease_id = NULL, lease_until = NULL,
                    webhook_due = CASE WHEN NOT cancel_requested AND webhook_url IS NOT NULL THEN now() END,
                    webhook_secret = CASE WHEN cancel_requested THEN NULL ELSE webhook_secret END,
                    webhook_url = CASE WHEN cancel_requested THEN NULL ELSE webhook_url END
                WHERE id = %s AND lease_id = %s AND lease_until > now()
                RETURNING state
                """, (state, key, error, job_id, lease_id),
            ).fetchone()
            return None if row is None else row["state"]

    def next_webhook(self, lease_seconds: float) -> dict | None:
        with self._connect() as db:
            return db.execute(
                """
                UPDATE batch_jobs SET webhook_attempts = webhook_attempts + 1,
                    webhook_due = now() + %s * interval '1 second'
                WHERE id = (
                    SELECT id FROM batch_jobs
                    WHERE webhook_due <= now() AND webhook_attempts < %s
                      AND finished_at > now() - %s * interval '1 second'
                    ORDER BY webhook_due LIMIT 1 FOR UPDATE SKIP LOCKED
                ) RETURNING *
                """, (lease_seconds, WEBHOOK_ATTEMPTS, BATCH_TTL_SECONDS),
            ).fetchone()

    def finish_webhook(self, job_id: str, attempt: int, retry_in: float | None) -> None:
        with self._connect() as db:
            if retry_in is None:
                db.execute(
                    """
                    UPDATE batch_jobs SET webhook_due = NULL, webhook_url = NULL, webhook_secret = NULL
                    WHERE id = %s AND webhook_attempts = %s
                    """, (job_id, attempt),
                )
            else:
                db.execute(
                    """
                    UPDATE batch_jobs SET webhook_due = now() + %s * interval '1 second'
                    WHERE id = %s AND webhook_attempts = %s
                    """, (retry_in, job_id, attempt),
                )

    def expired(self) -> list[dict]:
        with self._connect() as db:
            return db.execute(
                """
                SELECT id, input_object_key, object_key FROM batch_jobs
                WHERE finished_at <= now() - %s * interval '1 second'
                ORDER BY finished_at LIMIT 64
                """, (BATCH_TTL_SECONDS,),
            ).fetchall()

    def remove(self, job_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM batch_jobs WHERE id = %s", (job_id,))

    def state_counts(self) -> dict[str, int]:
        with self._connect() as db:
            rows = db.execute("SELECT state, count(*) AS count FROM batch_jobs GROUP BY state").fetchall()
            return {row["state"]: row["count"] for row in rows}
