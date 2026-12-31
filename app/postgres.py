"""Optional server stores. Connections belong to one operation and close on exit."""
from __future__ import annotations

import hmac
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .auth import (
    APIKeyStoreUnavailable, ClientRecord, DEFAULT_SCOPES, KeyScope, RevokedAPIKey,
    hash_api_key, validate_client_id, validate_scopes,
)
from .usage import QuotaReservations, RETENTION_SECONDS, Usage

if TYPE_CHECKING:
    from .redis_limit import RedisQuota


@contextmanager
def _connection(url: str, error: type[Exception]):
    try:
        with psycopg.connect(url, connect_timeout=3, row_factory=dict_row) as db:
            db.execute("SET LOCAL statement_timeout = '5s'")
            yield db
    except psycopg.Error:
        # Driver diagnostics can contain connection parameters or a failing row.
        raise error("PostgreSQL storage unavailable") from None


def _public(row: dict) -> dict:
    return {
        "client_id": row["client_id"], "project": row["project"], "status": row["status"],
        "plan_id": row["plan_id"], "scopes": row["scopes"],
        "rate_limit_rpm": row["rate_limit_rpm"],
        "daily_char_quota": row["daily_char_quota"],
        "monthly_char_quota": row["monthly_char_quota"],
        "created_at": row["created_at"].astimezone(timezone.utc).isoformat(),
    }


_KEY_QUERY = """
    SELECT k.client_id, k.project, k.status, k.plan_id, k.scopes, k.created_at,
           p.rate_limit_rpm, p.daily_char_quota, p.monthly_char_quota,
           p.allow_clone, p.max_batch_chars
      FROM api_keys k JOIN plans p ON p.id = k.plan_id
"""


class PostgresAPIKeyStore:
    def __init__(self, database_url: str, legacy_api_key: str = "", default_rpm: int = 60):
        self._url = database_url
        legacy = legacy_api_key.strip()
        self.legacy_hash = hash_api_key(legacy) if legacy else ""
        self.default_rpm = default_rpm

    def has_any_auth(self) -> bool:
        if self.legacy_hash:
            return True
        with _connection(self._url, APIKeyStoreUnavailable) as db:
            return db.execute("SELECT EXISTS (SELECT FROM api_keys) AS present").fetchone()["present"]

    @staticmethod
    def _get(db, cid: str) -> dict | None:
        row = db.execute(_KEY_QUERY + " WHERE k.client_id = %s", (cid,)).fetchone()
        return _public(row) if row else None

    def create_key(
        self, client_id: str, project: str = "default", rate_limit_rpm: int | None = None,
        *, scopes: list[KeyScope] | None = None, daily_char_quota: int | None = None,
        monthly_char_quota: int | None = None, plan_id: str = "free",
    ) -> tuple[str, dict]:
        cid = validate_client_id(client_id)
        if any(v is not None for v in (rate_limit_rpm, daily_char_quota, monthly_char_quota)):
            raise ValueError("Use plan_id instead of per-key limits in SaaS mode")
        if plan_id not in ("free", "pro"):
            raise ValueError("Unknown plan")
        permissions = validate_scopes(scopes)
        raw = "vn_" + secrets.token_urlsafe(32)
        with _connection(self._url, APIKeyStoreUnavailable) as db:
            inserted = db.execute(
                """INSERT INTO api_keys (key_hash, client_id, project, plan_id, scopes)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (client_id) DO NOTHING RETURNING client_id""",
                (hash_api_key(raw), cid, project.strip() or "default", plan_id, Jsonb(permissions)),
            ).fetchone()
            if not inserted:
                raise ValueError("client_id already exists")
            return raw, self._get(db, cid)

    def authenticate(self, raw_key: str) -> ClientRecord | None:
        if not raw_key.strip():
            return None
        digest = hash_api_key(raw_key.strip())
        if self.legacy_hash and hmac.compare_digest(digest, self.legacy_hash):
            return ClientRecord("legacy", "env", "active", self.default_rpm, "env")
        with _connection(self._url, APIKeyStoreUnavailable) as db:
            row = db.execute(
                _KEY_QUERY + " WHERE k.key_hash = %s AND k.status = 'active'", (digest,),
            ).fetchone()
        if not row:
            return None
        values = _public(row)
        values["scopes"] = tuple(values["scopes"])
        return ClientRecord(**values, allow_clone=row["allow_clone"], max_batch_chars=row["max_batch_chars"])

    def list_keys(self) -> list[dict]:
        with _connection(self._url, APIKeyStoreUnavailable) as db:
            rows = db.execute(_KEY_QUERY + " ORDER BY k.created_at, k.client_id")
            result = [_public(row) for row in rows]
        if self.legacy_hash:
            result.append(dict(
                client_id="legacy", project="env", status="active", plan_id=None,
                created_at="env", scopes=list(DEFAULT_SCOPES), rate_limit_rpm=self.default_rpm,
                daily_char_quota=None, monthly_char_quota=None,
            ))
        return result

    @staticmethod
    def _lock_active_key(db, client_id: str) -> bool:
        row = db.execute(
            "SELECT status FROM api_keys WHERE client_id = %s FOR UPDATE", (client_id,),
        ).fetchone()
        if row is None:
            return False
        if row["status"] != "active":
            raise RevokedAPIKey("Client key is revoked")
        return True

    def change_plan(self, client_id: str, plan_id: str) -> dict | None:
        if plan_id not in ("free", "pro"):
            raise ValueError("Unknown plan")
        with _connection(self._url, APIKeyStoreUnavailable) as db:
            if not self._lock_active_key(db, client_id):
                return None
            db.execute("UPDATE api_keys SET plan_id = %s WHERE client_id = %s", (plan_id, client_id))
            return self._get(db, client_id)

    def rotate_key(self, client_id: str) -> tuple[str, dict] | None:
        with _connection(self._url, APIKeyStoreUnavailable) as db:
            if not self._lock_active_key(db, client_id):
                return None
            raw = "vn_" + secrets.token_urlsafe(32)
            db.execute(
                "UPDATE api_keys SET key_hash = %s, rotated_at = now() WHERE client_id = %s",
                (hash_api_key(raw), client_id),
            )
            return raw, self._get(db, client_id)

    def revoke_key(self, client_id: str) -> dict | None:
        with _connection(self._url, APIKeyStoreUnavailable) as db:
            db.execute("UPDATE api_keys SET status = 'revoked' WHERE client_id = %s", (client_id,))
            return self._get(db, client_id)


class PostgresUsageStore(QuotaReservations):
    def __init__(self, database_url: str, shared_quota: RedisQuota | None = None):
        super().__init__(shared_quota)
        self._url = database_url
        self._next_cleanup = 0.0

    def _used_chars(self, client_id: str, lower: float, upper: float) -> int:
        with _connection(self._url, OSError) as db:
            return db.execute(
                """SELECT COALESCE(SUM(text_chars), 0) AS used FROM usage_events
                   WHERE client_id = %s AND created_at >= to_timestamp(%s)
                   AND created_at < to_timestamp(%s) AND status_code BETWEEN 200 AND 299""",
                (client_id, lower, upper),
            ).fetchone()["used"]

    def record(self, timestamp: float, client_id: str, endpoint: str,
               status_code: int, latency_ms: float, usage: Usage) -> None:
        chars = usage.text_chars if 200 <= status_code < 300 else 0
        with self._recording(client_id, usage, status_code), _connection(self._url, OSError) as db:
            db.execute(
                """INSERT INTO usage_events
                   (created_at, client_id, endpoint, status_code, latency_ms, text_chars, voice, lang, request_id)
                   VALUES (to_timestamp(%s), %s, %s, %s, %s, %s, %s, %s, %s)""",
                (timestamp, client_id, endpoint, status_code, latency_ms, chars,
                 usage.voice, usage.lang, usage.request_id),
            )
            now = time.time()
            if now >= self._next_cleanup:
                db.execute("DELETE FROM usage_events WHERE created_at < to_timestamp(%s)",
                           (now - RETENTION_SECONDS,))
                self._next_cleanup = now + 3600

    def summary(self, client_id: str | None, start: float | None, end: float | None) -> dict:
        cutoff = time.time() - RETENTION_SECONDS
        conditions = ["created_at >= to_timestamp(%s)"]
        params: list[float | str] = [max(start, cutoff) if start is not None else cutoff]
        if end is not None:
            conditions.append("created_at < to_timestamp(%s)")
            params.append(end)
        if client_id is not None:
            conditions.append("client_id = %s")
            params.append(client_id)
        with _connection(self._url, OSError) as db:
            row = db.execute(
                """SELECT COUNT(*) AS calls, COUNT(*) FILTER (WHERE status_code >= 400) AS errors,
                          COALESCE(SUM(text_chars) FILTER (WHERE status_code BETWEEN 200 AND 299), 0) AS chars
                   FROM usage_events WHERE """ + " AND ".join(conditions), params,
            ).fetchone()
        return {"total_calls": row["calls"], "total_chars": row["chars"],
                "error_rate": row["errors"] / row["calls"] if row["calls"] else 0.0}
