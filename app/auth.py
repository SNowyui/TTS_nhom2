from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal


KeyScope = Literal["tts", "batch", "voices:clone"]
DEFAULT_SCOPES: tuple[KeyScope, ...] = ("tts", "batch", "voices:clone")


class RevokedAPIKey(ValueError):
    """An explicitly revoked client cannot be rotated back into service."""


class APIKeyStoreUnavailable(RuntimeError):
    """The key store could not persist a change."""


@dataclass(frozen=True)
class ClientRecord:
    client_id: str
    project: str
    status: str  # "active" | "revoked"
    rate_limit_rpm: int
    created_at: str
    scopes: tuple[KeyScope, ...] = DEFAULT_SCOPES
    daily_char_quota: int | None = None
    monthly_char_quota: int | None = None
    plan_id: str | None = None
    allow_clone: bool = True
    max_batch_chars: int | None = None


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def validate_client_id(client_id: str) -> str:
    cid = client_id.strip()
    if not cid or len(cid) > 128 or not cid.isascii() or "\0" in cid:
        raise ValueError("client_id must be non-empty ASCII up to 128 chars")
    if cid == "legacy":
        raise ValueError("client_id 'legacy' is reserved")
    return cid


def validate_scopes(values: list[KeyScope] | None) -> list[KeyScope]:
    if values is None:
        return list(DEFAULT_SCOPES)
    if not isinstance(values, list) or any(scope not in DEFAULT_SCOPES for scope in values):
        raise ValueError("Invalid API key scopes")
    return list(dict.fromkeys(values))


def _quota(value: int | None) -> int | None:
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("Character quota must be a non-negative integer or null")
    return value


class APIKeyStore:
    def __init__(self, data_dir: Path, legacy_api_key: str = "", default_rpm: int = 60) -> None:
        self.path = Path(data_dir) / "api_keys.json"
        legacy_api_key = legacy_api_key.strip()
        self.legacy_hash = hash_api_key(legacy_api_key) if legacy_api_key else ""
        self.default_rpm = max(1, int(default_rpm))
        self._lock = threading.RLock()
        self._items: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._save({})
                return

            try:
                rows = json.loads(
                    self.path.read_text(encoding="utf-8")
                )

                if not isinstance(rows, list):
                    raise ValueError("Invalid API key store")

                items = {}
                client_ids = set()

                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError("Invalid API key record")

                    key_hash = row["key_hash"]
                    client_id = row["client_id"]
                    rpm = row["rate_limit_rpm"]

                    if (
                        not isinstance(key_hash, str)
                        or len(key_hash) != 64
                        or any(
                            c not in "0123456789abcdef"
                            for c in key_hash
                        )
                    ):
                        raise ValueError("Invalid API key hash")

                    if (
                        not isinstance(client_id, str)
                        or not client_id.strip()
                        or len(client_id) > 128
                        or not client_id.isascii()
                        or client_id == "legacy"
                    ):
                        raise ValueError("Invalid client ID")

                    if (
                        row["status"] not in ("active", "revoked")
                        or type(rpm) is not int
                        or rpm < 1
                        or not isinstance(row["project"], str)
                        or not isinstance(row["created_at"], str)
                    ):
                        raise ValueError("Invalid API key metadata")

                    if (
                        key_hash in items
                        or client_id in client_ids
                    ):
                        raise ValueError("Duplicate API key record")

                    items[key_hash] = {
                        **row,
                        "scopes": validate_scopes(row.get("scopes")),
                        "daily_char_quota": _quota(row.get("daily_char_quota")),
                        "monthly_char_quota": _quota(row.get("monthly_char_quota")),
                    }
                    client_ids.add(client_id)

                self._items = items

            except (OSError, ValueError, TypeError, KeyError) as exc:
                raise RuntimeError(
                    "Cannot load API key store. "
                    "Restore api_keys.json before restarting."
                ) from exc

    def _save(self, items: dict[str, dict]) -> None:
        """Commit the new store while the caller holds the lock."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(list(items.values()), indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            raise APIKeyStoreUnavailable("API key store unavailable") from exc
        self._items = items

    def has_any_auth(self) -> bool:
        """True nếu có ít nhất 1 key trong store hoặc có VIENEU_API_KEY."""
        with self._lock:
            return bool(self.legacy_hash or self._items)

    def create_key(
        self, client_id: str, project: str = "default", rate_limit_rpm: int | None = None,
        *, scopes: list[KeyScope] | None = None, daily_char_quota: int | None = None,
        monthly_char_quota: int | None = None,
    ) -> tuple[str, dict]:
        cid = validate_client_id(client_id)

        with self._lock:
            for item in self._items.values():
                if item["client_id"] == cid:
                    raise ValueError(f"client_id '{cid}' already exists")

            rpm = int(rate_limit_rpm) if rate_limit_rpm is not None else self.default_rpm
            if rpm <= 0:
                raise ValueError("rate_limit_rpm must be a positive integer")

            raw_key, key_hash = self._new_key()
            rec = {
                "key_hash": key_hash,
                "client_id": cid,
                "project": (project or "default").strip() or "default",
                "status": "active",
                "rate_limit_rpm": rpm,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "scopes": validate_scopes(scopes),
                "daily_char_quota": _quota(daily_char_quota),
                "monthly_char_quota": _quota(monthly_char_quota),
            }
            self._save({**self._items, key_hash: rec})
            return raw_key, self._public_view(rec)

    def _new_key(self) -> tuple[str, str]:
        while True:
            raw_key = f"vn_{secrets.token_urlsafe(32)}"
            key_hash = hash_api_key(raw_key)
            if key_hash != self.legacy_hash and key_hash not in self._items:
                return raw_key, key_hash

    def rotate_key(self, client_id: str) -> tuple[str, dict] | None:
        with self._lock:
            for old_hash, rec in self._items.items():
                if rec["client_id"] == client_id:
                    if rec["status"] != "active":
                        raise RevokedAPIKey("Client key is revoked")
                    raw_key, new_hash = self._new_key()
                    replacement = {**rec, "key_hash": new_hash}
                    items = self._items.copy()
                    del items[old_hash]
                    items[new_hash] = replacement
                    self._save(items)
                    return raw_key, self._public_view(replacement)
        return None

    def list_keys(self) -> list[dict]:
        with self._lock:
            out = [self._public_view(r) for r in self._items.values()]
            if self.legacy_hash:
                out.append({
                    "client_id": "legacy",
                    "project": "env",
                    "status": "active",
                    "rate_limit_rpm": self.default_rpm,
                    "created_at": "env",
                    "scopes": list(DEFAULT_SCOPES),
                    "daily_char_quota": None,
                    "monthly_char_quota": None,
                })
            return out

    def revoke_key(self, client_id: str) -> dict | None:
        with self._lock:
            for key_hash, rec in self._items.items():
                if rec["client_id"] == client_id:
                    revoked = {**rec, "status": "revoked"}
                    self._save({**self._items, key_hash: revoked})
                    return self._public_view(revoked)
            return None

    def authenticate(self, raw_key: str) -> ClientRecord | None:
        candidate = raw_key.strip()
        if not candidate:
            return None
        candidate_hash = hash_api_key(candidate)

        with self._lock:
            matched: dict | None = None
            for stored_hash, rec in self._items.items():
                if hmac.compare_digest(stored_hash, candidate_hash):
                    matched = rec

            if matched is not None:
                if matched.get("status") != "active":
                    return None
                return ClientRecord(
                    client_id=matched["client_id"],
                    project=matched["project"],
                    status=matched["status"],
                    rate_limit_rpm=int(matched["rate_limit_rpm"]),
                    created_at=matched["created_at"],
                    scopes=tuple(matched["scopes"]),
                    daily_char_quota=matched["daily_char_quota"],
                    monthly_char_quota=matched["monthly_char_quota"],
                )

            if self.legacy_hash and hmac.compare_digest(self.legacy_hash, candidate_hash):
                return ClientRecord(
                    client_id="legacy",
                    project="env",
                    status="active",
                    rate_limit_rpm=self.default_rpm,
                    created_at="env",
                )
        return None

    @staticmethod
    def _public_view(rec: dict) -> dict:
        return {
            "client_id": rec["client_id"],
            "project": rec["project"],
            "status": rec["status"],
            "rate_limit_rpm": rec["rate_limit_rpm"],
            "created_at": rec["created_at"],
            "scopes": list(rec["scopes"]),
            "daily_char_quota": rec["daily_char_quota"],
            "monthly_char_quota": rec["monthly_char_quota"],
        }
