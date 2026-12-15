"""Server-side usage accounting. Never persist request bodies or credentials."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("vieneu.app.usage")
RETENTION_SECONDS = 90 * 86400


@dataclass
class Usage:
    text_chars: int = 0
    voice: str | None = None
    lang: str | None = None


class UsageStore:
    """Each operation owns its connection. SQLite also serializes other processes."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._initialized = False
        self._next_cleanup = 0.0

    def _connect(self) -> sqlite3.Connection:
        if not self._initialized:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path)) as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS usage (
                        timestamp REAL NOT NULL,
                        client_id TEXT NOT NULL,
                        endpoint TEXT NOT NULL,
                        status_code INTEGER NOT NULL,
                        latency_ms REAL NOT NULL,
                        text_chars INTEGER NOT NULL,
                        voice TEXT, lang TEXT
                    );
                    CREATE INDEX IF NOT EXISTS usage_time ON usage(timestamp);
                    CREATE INDEX IF NOT EXISTS usage_client_time ON usage(client_id, timestamp);
                """)
            self._initialized = True
        return sqlite3.connect(self.path)

    def record(self, timestamp: float, client_id: str, endpoint: str,
               status_code: int, latency_ms: float, usage: Usage) -> None:
        # Use the final response status, including failed or interrupted streams.
        chars = usage.text_chars if 200 <= status_code < 300 else 0
        with self._lock, closing(self._connect()) as db, db:
            db.execute(
                """INSERT INTO usage
                   (timestamp, client_id, endpoint, status_code, latency_ms, text_chars, voice, lang)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (timestamp, client_id, endpoint, status_code, latency_ms,
                 chars, usage.voice, usage.lang),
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

    def __init__(self, app: ASGIApp, store: UsageStore):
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
        usage = state["usage"] = Usage()
        timestamp = time.time()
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
            try:
                await asyncio.to_thread(
                    self.store.record, timestamp, state.get("client_id", "anonymous"),
                    endpoint, status, elapsed, usage,
                )
            except (OSError, sqlite3.Error):
                log.exception("Could not record API usage")
