"""Server-side usage accounting. Never persist request bodies or credentials."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .auth import ClientRecord

if TYPE_CHECKING:
    from .postgres import PostgresUsageStore
    from .redis_limit import RedisQuota

log = logging.getLogger("vieneu.app.usage")
RETENTION_SECONDS = 90 * 86400


@dataclass
class Usage:
    text_chars: int = 0
    voice: str | None = None
    lang: str | None = None
    started_at: float | None = None
    reserved_keys: tuple[str, ...] = ()
    request_id: str | None = None


class CharacterQuotaExceeded(Exception):
    def __init__(self, period: str, reset_at: float):
        super().__init__("Character quota exceeded")
        self.period = period
        self.reset_at = reset_at


class QuotaReservations:
    """Share UTC windows across storage backends, with optional Redis admission."""

    def __init__(self, shared_quota: RedisQuota | None = None) -> None:
        self._shared_quota = shared_quota
        self._lock = threading.Lock()
        self._pending: dict[str, dict[int, tuple[float, int]]] = {}

    def _used_chars(self, client_id: str, lower: float, upper: float) -> int:
        raise NotImplementedError

    def reserve_quota(self, client: ClientRecord, usage: Usage) -> None:
        """Count in-flight work alongside committed usage in the same UTC periods."""
        monthly = client.monthly_char_quota
        daily = client.daily_char_quota
        if not usage.text_chars or (monthly is None and daily is None):
            return

        timestamp = usage.started_at if usage.started_at is not None else time.time()
        day = datetime.fromtimestamp(timestamp, timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0,
        )
        month = day.replace(day=1)
        windows = (
            ("monthly", monthly, month, (month + timedelta(days=32)).replace(day=1)),
            ("daily", daily, day, day + timedelta(days=1)),
        )
        if self._shared_quota is not None:
            self._shared_quota.reserve(client.client_id, usage, windows, self._used_chars)
            return
        with self._lock:
            pending = self._pending.get(client.client_id, {})
            for period, limit, start, end in windows:
                if limit is None:
                    continue
                lower, upper = start.timestamp(), end.timestamp()
                used = self._used_chars(client.client_id, lower, upper)
                reserved = sum(chars for at, chars in pending.values() if lower <= at < upper)
                if used + reserved + usage.text_chars > limit:
                    raise CharacterQuotaExceeded(period, upper)
            self._pending.setdefault(client.client_id, {})[id(usage)] = (timestamp, usage.text_chars)

    @contextmanager
    def _recording(self, client_id: str, usage: Usage, status_code: int):
        if self._shared_quota is not None:
            try:
                yield
            finally:
                if not 200 <= status_code < 300:
                    self._shared_quota.refund(usage)
            return
        with self._lock:
            try:
                yield
            finally:
                pending = self._pending.get(client_id)
                if pending is not None:
                    pending.pop(id(usage), None)
                    if not pending:
                        del self._pending[client_id]


class UsageStore(QuotaReservations):
    """Each operation owns its connection. SQLite also serializes other processes."""

    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        self._initialized = False
        self._next_cleanup = 0.0

    def _connect(self) -> sqlite3.Connection:
        if not self._initialized:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS usage (
                        timestamp REAL NOT NULL,
                        client_id TEXT NOT NULL,
                        endpoint TEXT NOT NULL,
                        status_code INTEGER NOT NULL,
                        latency_ms REAL NOT NULL,
                        text_chars INTEGER NOT NULL,
                        voice TEXT, lang TEXT, request_id TEXT
                    );
                    CREATE INDEX IF NOT EXISTS usage_time ON usage(timestamp);
                    CREATE INDEX IF NOT EXISTS usage_client_time ON usage(client_id, timestamp);
                """)
                if "request_id" not in {row[1] for row in db.execute("PRAGMA table_info(usage)")}:
                    db.execute("ALTER TABLE usage ADD COLUMN request_id TEXT")
            self._initialized = True
        return sqlite3.connect(self.path)

    def _used_chars(self, client_id: str, lower: float, upper: float) -> int:
        with closing(self._connect()) as db:
            return db.execute(
                """SELECT COALESCE(SUM(text_chars), 0) FROM usage
                   WHERE client_id = ? AND timestamp >= ? AND timestamp < ?
                   AND status_code BETWEEN 200 AND 299""",
                (client_id, lower, upper),
            ).fetchone()[0]

    def record(self, timestamp: float, client_id: str, endpoint: str,
               status_code: int, latency_ms: float, usage: Usage) -> None:
        # Use the final response status, including failed or interrupted streams.
        chars = usage.text_chars if 200 <= status_code < 300 else 0
        with self._recording(client_id, usage, status_code), closing(self._connect()) as db, db:
            db.execute(
                """INSERT INTO usage
                   (timestamp, client_id, endpoint, status_code, latency_ms, text_chars, voice, lang, request_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (timestamp, client_id, endpoint, status_code, latency_ms,
                 chars, usage.voice, usage.lang, usage.request_id),
            )
            now = time.time()
            if now >= self._next_cleanup:
                db.execute("DELETE FROM usage WHERE timestamp < ?", (now - RETENTION_SECONDS,))
                self._next_cleanup = now + 3600

    def summary(self, client_id: str | None, start: float | None, end: float | None) -> dict:
        cutoff = time.time() - RETENTION_SECONDS
        conditions = ["timestamp >= ?"]
        params: list[float | str] = [max(start, cutoff) if start is not None else cutoff]
        if end is not None:
            conditions.append("timestamp < ?")
            params.append(end)
        if client_id is not None:
            conditions.append("client_id = ?")
            params.append(client_id)
        with self._lock, closing(self._connect()) as db:
            # Older databases can contain nonzero character counts on errors.
            calls, chars, errors = db.execute(
                """SELECT COUNT(*),
                          COALESCE(SUM(CASE WHEN status_code BETWEEN 200 AND 299 THEN text_chars END), 0),
                          COUNT(CASE WHEN status_code >= 400 THEN 1 END)
                   FROM usage WHERE """ + " AND ".join(conditions), params,
            ).fetchone()
        return {"total_calls": calls, "total_chars": chars,
                "error_rate": errors / calls if calls else 0.0}


class UsageMiddleware:
    """Measure through the last response frame, including auth and queue failures."""

    def __init__(self, app: ASGIApp, store: UsageStore | PostgresUsageStore):
        self.app = app
        self.store = store

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "").removeprefix(scope.get("root_path", "").rstrip("/"))
        if (scope["type"] != "http" or scope["method"] == "OPTIONS"
                or not path.startswith("/api/") or path == "/api/health"
                or path.startswith("/api/admin/")):
            await self.app(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        timestamp = time.time()
        usage = state["usage"] = Usage(started_at=timestamp, request_id=state.get("request_id"))
        started = time.perf_counter()
        status = 500
        complete = False

        async def track(message: Message) -> None:
            nonlocal status, complete
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] in {"http.response.body", "http.response.pathsend"}:
                complete = not message.get("more_body", False)

        try:
            await self.app(scope, receive, track)
            if not complete:
                status = 499  # Client disconnected before the last frame.
        except (asyncio.CancelledError, ClientDisconnect):
            status = 499
            raise
        except Exception:
            status = 500
            raise
        finally:
            elapsed = (time.perf_counter() - started) * 1000
            endpoint = getattr(scope.get("route"), "path", path)
            await asyncio.shield(self._record(
                timestamp, state.get("client_id", "anonymous"), endpoint, status, elapsed, usage,
            ))

    async def _record(self, timestamp: float, client_id: str, endpoint: str,
                      status: int, elapsed: float, usage: Usage) -> None:
        try:
            await asyncio.to_thread(
                self.store.record, timestamp, client_id, endpoint, status, elapsed, usage,
            )
        except (OSError, sqlite3.Error):
            log.exception("Could not record API usage request_id=%s", usage.request_id)
