"""API-side Batch operations for a PostgreSQL, Redis and S3 deployment."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .audio_formats import AudioFormat
from .backend import _voice_from_data
from .batch import BatchBusy, BatchConflict, BatchFormat, BatchNotFound, BatchUnavailable, Document, Segment, validate_batch
from .batch_store import NewBatch, PostgresBatchJobStore
from .queue import QueueUnavailable, RedisBatchQueue
from .storage import S3Storage

log = logging.getLogger("vieneu.batch")


@dataclass(frozen=True)
class BatchSaaSConfig:
    database_url: str = field(repr=False)
    redis_url: str = field(repr=False)
    storage_endpoint: str
    public_endpoint: str | None
    bucket: str
    expires_seconds: int
    webhook_key: str | None = field(repr=False)

    @classmethod
    def from_env(cls) -> BatchSaaSConfig:
        names = ("VIENEU_DATABASE_URL", "VIENEU_REDIS_URL", "VIENEU_S3_ENDPOINT")
        values = [os.getenv(name, "").strip() for name in names]
        if not all(values):
            raise ValueError(f"SaaS Batch requires {', '.join(names)}")
        expires = int(os.getenv("VIENEU_S3_PRESIGN_SECONDS", "300"))
        if not 1 <= expires <= 604800:
            raise ValueError("VIENEU_S3_PRESIGN_SECONDS must be between 1 and 604800")
        return cls(
            *values,
            public_endpoint=os.getenv("VIENEU_S3_PUBLIC_ENDPOINT", "").strip() or None,
            bucket=os.getenv("VIENEU_S3_BUCKET", "vieneu-audio").strip(),
            expires_seconds=expires,
            webhook_key=os.getenv("VIENEU_BATCH_WEBHOOK_KEY", "").strip() or None,
        )

    def storage(self) -> S3Storage:
        return S3Storage(self.storage_endpoint, self.bucket, public_endpoint=self.public_endpoint)

    def cipher(self):
        if self.webhook_key is None:
            return None
        from cryptography.fernet import Fernet

        return Fernet(self.webhook_key.encode("ascii"))


@dataclass(frozen=True)
class BatchInput:
    document: Document
    voice: str | dict
    japanese: bool

    def save(self, path: Path) -> None:
        voice = self.voice
        if isinstance(voice, dict):
            voice = {
                name: None if value is None else value.tolist()
                for name, value in voice.items()
            }
        payload = {"document": asdict(self.document), "voice": voice, "japanese": self.japanese}
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> BatchInput:
        payload = json.loads(path.read_text(encoding="utf-8"))
        raw = payload["document"]
        document = Document(raw["format"], [Segment(**segment) for segment in raw["segments"]])
        voice = payload["voice"]
        return cls(document, _voice_from_data(voice) if isinstance(voice, dict) else voice, payload["japanese"])


def batch_status(row: dict) -> dict:
    return {
        key: row[key]
        for key in ("id", "state", "completed", "total", "overflow_cues", "error", "cancel_requested")
    }


class SaaSBatchManager:
    def __init__(self, directory: Path, capacity: int, config: BatchSaaSConfig):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.capacity = capacity
        self.expires_seconds = config.expires_seconds
        self.cipher = config.cipher()
        self.storage = config.storage()
        self.store = PostgresBatchJobStore(config.database_url)
        self.queue = RedisBatchQueue(config.redis_url)

    def start(
        self,
        client_id: str,
        document: Document,
        voice: str | dict,
        output: BatchFormat,
        *,
        audio_format: AudioFormat,
        japanese: bool,
        webhook_url: str | None,
        webhook_secret: str | None,
    ) -> dict:
        validate_batch(document, output, audio_format)
        secret = None
        if webhook_secret:
            if self.cipher is None:
                raise ValueError("Signed SaaS batch webhooks require VIENEU_BATCH_WEBHOOK_KEY")
            secret = self.cipher.encrypt(webhook_secret.encode("utf-8"))
        job_id = uuid4().hex
        key = f"batch/{job_id}/input.json"
        with TemporaryDirectory(dir=self.directory, prefix="upload-") as directory:
            path = Path(directory) / "input.json"
            BatchInput(document, voice, japanese).save(path)
            self.storage.put_file(key, path, "application/json")
        job = NewBatch(job_id, client_id, len(document.segments), audio_format, output, key, webhook_url, secret)
        try:
            row = self.store.add(job, self.capacity)
        except BatchBusy:
            try:
                self.storage.delete(key)
            except OSError:
                log.warning("Could not remove unadmitted Batch input %s", job_id)
            raise
        try:
            self.queue.enqueue(job_id)
            self.store.mark_dispatched(job_id)
        except (QueueUnavailable, BatchUnavailable):
            log.warning("Batch %s will be redispatched from PostgreSQL", job_id)
        return batch_status(row)

    def status(self, job_id: str, client_id: str) -> dict:
        row = self.store.get(job_id, client_id=client_id)
        status = batch_status(row)
        if row["state"] == "ready":
            try:
                self.storage.require_file(row["object_key"])
            except FileNotFoundError:
                raise BatchNotFound("batch result not found") from None
            status["result_url"] = self.storage.presign_get(row["object_key"], self.expires_seconds)
            status["expires_in"] = self.expires_seconds
        return status

    def cancel(self, job_id: str, client_id: str) -> dict:
        return batch_status(self.store.cancel(job_id, client_id))

    def borrow_result(self, job_id: str, client_id: str):
        row = self.store.get(job_id, client_id=client_id)
        if row["state"] != "ready":
            raise BatchConflict("batch result is not ready")
        directory = TemporaryDirectory(dir=self.directory, prefix="download-")
        path = Path(directory.name) / Path(row["object_key"]).name
        try:
            self.storage.download_file(row["object_key"], path)
        except FileNotFoundError:
            directory.cleanup()
            raise BatchNotFound("batch result not found") from None
        except Exception:
            directory.cleanup()
            raise
        return path, directory.cleanup

    def close(self) -> None:
        self.queue.close()
