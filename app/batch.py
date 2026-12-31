"""Document parsing, background synthesis and temporary batch results."""
from __future__ import annotations
import hmac
import io
import json
import logging
import shutil
import threading
import time
import zipfile
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPSConnection
from http.client import HTTPException as HTTPTransportError
from pathlib import Path
from typing import BinaryIO, Literal, Protocol, TypeVar
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from xml.etree import ElementTree

import numpy as np

from .audio_formats import AudioFormat, audio_format_available, open_mono_pcm16_writer
from .backend import SAMPLE_RATE, Runtime, pcm16
from .metrics import METRICS
from .queue import LocalBatchQueue
from .storage import LocalStorage, local_result_url
from .text_proc import chunk_text, parse_srt_text

log = logging.getLogger("vieneu.app")
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
BATCH_TTL_SECONDS = 3600
CLEANUP_INTERVAL_SECONDS = 30
MAX_WAV_PCM_BYTES = (2**32 - 37) & ~1
BYTES_PER_MILLISECOND = SAMPLE_RATE * 2 // 1000
COPY_BYTES = 256 * 1024
WEBHOOK_ATTEMPTS = 3
BatchFormat = Literal["wav", "zip"]


class BatchError(Exception):
    pass


class BatchNotFound(BatchError):
    pass


class BatchConflict(BatchError):
    pass


class BatchBusy(BatchError):
    def __init__(self, detail: str, *, code: str | None = None):
        super().__init__(detail)
        self.code = code


class BatchUnavailable(BatchError):
    pass


class _Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Segment:
    index: int
    text: str
    start_ms: int | None = None
    end_ms: int | None = None


@dataclass(frozen=True)
class Document:
    format: str
    segments: list[Segment]


class _WordTree(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("DOCX must not contain a document type declaration")


def _docx_text(content: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive, archive.open("word/document.xml") as file:
            xml = file.read(MAX_DOCUMENT_BYTES + 1)
        if len(xml) > MAX_DOCUMENT_BYTES:
            raise ValueError("DOCX document.xml is too large")
        parser = ElementTree.XMLParser(target=_WordTree())
        root = ElementTree.fromstring(xml, parser=parser)
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, RuntimeError, NotImplementedError) as exc:
        raise ValueError("invalid DOCX document") from exc

    namespace, separator, name = root.tag.rpartition("}")
    if not separator or name != "document":
        raise ValueError("invalid DOCX document")
    prefix = namespace + separator
    body = root.find(prefix + "body")
    if body is None:
        raise ValueError("DOCX has no document body")
    paragraphs = []
    for paragraph in body.iter(prefix + "p"):
        parts = []
        for node in paragraph.iter():
            if node.tag == prefix + "t":
                parts.append(node.text or "")
            elif node.tag in (prefix + "tab", prefix + "br", prefix + "cr"):
                parts.append(" ")
        paragraphs.append("".join(parts))
    return "\n".join(paragraphs)


def parse_document(file: BinaryIO | None, filename: str | None, text: str | None) -> Document:
    if (file is None) == (text is None):
        raise ValueError("provide exactly one file or text field")
    if file is None:
        kind = "txt"
        contents = text
    else:
        kind = Path(filename or "").suffix.lower().removeprefix(".")
        if kind not in ("txt", "srt", "docx"):
            raise ValueError("supported document types are .txt, .srt and .docx")
        content = file.read(MAX_DOCUMENT_BYTES + 1)
        if len(content) > MAX_DOCUMENT_BYTES:
            raise ValueError("document is too large")
        try:
            contents = _docx_text(content) if kind == "docx" else content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("TXT and SRT files must use UTF-8") from exc

    if kind == "srt":
        segments = [Segment(**cue) for cue in parse_srt_text(contents)]
    else:
        segments = [Segment(index, part) for index, part in enumerate(chunk_text(contents), 1)]
    if not segments:
        raise ValueError("document has no readable text")
    return Document(kind, segments)


def _check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise _Cancelled


def _synthesize(runtime: Runtime, text: str, voice: str | dict, cancel: threading.Event):
    if runtime is None:
        raise RuntimeError("runtime is not initialized")
    for sentence in chunk_text(text):
        _check_cancel(cancel)
        with closing(runtime.iter_audio(sentence, voice, cancel)) as samples:
            for chunk in samples:
                _check_cancel(cancel)
                yield pcm16(chunk)
    _check_cancel(cancel)


def _write_pcm(write: Callable[[bytes], None], chunks: Iterable[bytes]) -> None:
    size = 0
    for block in chunks:
        size += len(block)
        if size > MAX_WAV_PCM_BYTES:
            raise ValueError("audio exceeds the WAV size limit")
        write(block)


def _place_cue(pcm: BinaryIO, segment: Segment, chunks) -> bool:
    """Place audio on the SRT timeline and detect overflow."""

    if segment.start_ms is None or segment.end_ms is None:
        raise ValueError("SRT segment is missing start_ms or end_ms")

    position = max(0, segment.start_ms) * BYTES_PER_MILLISECOND
    available = max(
        0,
        max(0, segment.end_ms) * BYTES_PER_MILLISECOND - position
    )

    for block in chunks:
        if not block:
            continue

        if available == 0:
            return True

        overflow = len(block) > available
        block = block[:available]

        pcm.seek(position)
        previous = pcm.read(len(block))

        mixed = np.frombuffer(previous, dtype="<i2").astype(np.int32)
        mixed += np.frombuffer(block, dtype="<i2")

        pcm.seek(position)
        pcm.write(mixed.clip(-32768, 32767).astype("<i2").tobytes())

        position += len(block)
        available -= len(block)

        if overflow:
            return True

    return False


@dataclass
class BatchJob:
    id: str
    output: BatchFormat
    total: int
    cancel: threading.Event = field(default_factory=threading.Event)
    state: str = "queued"
    completed: int = 0
    overflow_cues: int = 0
    error: str | None = None
    finished_at: float | None = None
    readers: int = 0
    audio_format: AudioFormat = "wav"
    webhook_url: str | None = field(default=None, repr=False)
    webhook_secret: str | None = field(default=None, repr=False)

    @property
    def result_name(self) -> str:
        extension = "zip" if self.output == "zip" else self.audio_format
        return f"result.{extension}"

    def snapshot(self) -> dict:
        status = {
            "id": self.id,
            "state": self.state,
            "completed": self.completed,
            "total": self.total,
            "overflow_cues": self.overflow_cues,
            "error": self.error,
            "cancel_requested": self.cancel.is_set(),
        }

        if self.state == "ready":
            status["result_url"] = local_result_url(self.id)

        return status


JobRecord = TypeVar("JobRecord", covariant=True)


class BatchJobStore(Protocol[JobRecord]):
    def get(self, job_id: str) -> JobRecord: ...


class MemoryBatchJobStore(BatchJobStore[BatchJob]):
    """Job state for local Batch. BatchManager serializes access."""

    def __init__(self):
        self.jobs: dict[str, BatchJob] = {}

    def get(self, job_id: str) -> BatchJob:
        job = self.jobs.get(job_id)
        if job is None:
            raise BatchNotFound("batch not found")
        return job

    def add(self, job: BatchJob) -> None:
        self.jobs[job.id] = job

    def remove(self, job_id: str) -> BatchJob:
        return self.jobs.pop(job_id)

    def values(self):
        return self.jobs.values()

    def __contains__(self, job_id: str) -> bool:
        return job_id in self.jobs


def validate_batch(document: Document, output: BatchFormat, audio_format: AudioFormat) -> None:
    if not audio_format_available(audio_format):
        raise ValueError(f"{audio_format} encoding is unavailable on this installation")
    if output == "wav" and document.format == "srt":
        end_times = [segment.end_ms for segment in document.segments if segment.end_ms is not None]
        if not end_times or len(end_times) != len(document.segments):
            raise ValueError("SRT cues must have valid end timestamps for WAV timeline export")
        if max(end_times) * BYTES_PER_MILLISECOND > MAX_WAV_PCM_BYTES:
            raise ValueError("subtitle timeline exceeds the WAV size limit")


def _webhook_message(
    status: dict, secret: str | None, *, timestamp: datetime | None = None,
) -> tuple[bytes, dict[str, str]]:
    payload = {
        "job_id": status["id"],
        "state": status["state"],
        "result_url": status.get("result_url"),
        "error": status["error"],
        "timestamp": (timestamp or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}

    if secret:
        digest = hmac.new(secret.encode("utf-8"), body, "sha256").hexdigest()
        headers["X-VieNeu-Signature"] = f"sha256={digest}"

    return body, headers


def post_webhook(
    url: str,
    body: bytes,
    headers: dict[str, str],
    timeout: float,
) -> int | None:
    target = urlsplit(url)
    path = target.path or "/"
    if target.query:
        path += f"?{target.query}"
    connect = HTTPSConnection if target.scheme == "https" else HTTPConnection
    try:
        with closing(connect(target.hostname, target.port, timeout=timeout)) as connection:
            connection.request("POST", path, body=body, headers=headers)
            with connection.getresponse() as response:
                return response.status
    except (OSError, HTTPTransportError):
        return None


def retry_webhook(status: int | None) -> bool:
    return status is None or status in (408, 429) or 500 <= status < 600


def _deliver_webhook(
    job_id: str,
    url: str,
    body: bytes,
    headers: dict[str, str],
    timeout: float,
    stop: threading.Event,
) -> None:
    for attempt in range(WEBHOOK_ATTEMPTS):
        if stop.is_set():
            if attempt:
                METRICS.record_webhook(success=False)
            return
        status = post_webhook(url, body, headers, timeout)
        if status is not None and 200 <= status < 300:
            METRICS.record_webhook(success=True)
            return
        if not retry_webhook(status):
            log.warning("Batch webhook for %s returned HTTP %d", job_id, status)
            METRICS.record_webhook(success=False)
            return
        if attempt + 1 < WEBHOOK_ATTEMPTS and stop.wait(0.25 * 2 ** attempt):
            METRICS.record_webhook(success=False)
            return
    log.warning("Batch webhook for %s failed after %d attempts", job_id, WEBHOOK_ATTEMPTS)
    METRICS.record_webhook(success=False)


class BatchManager:
    """One background worker and a bounded number of pending jobs."""

    def __init__(
        self, directory: Path, capacity: int, ttl: float = BATCH_TTL_SECONDS, *, webhook_timeout: float = 5,
    ):
        self.storage = LocalStorage(directory)
        self.directory = self.storage.directory
        self.capacity = capacity
        self.ttl = ttl
        self._jobs = MemoryBatchJobStore()
        self._cpu_releases: dict[str, Callable[[], None]] = {}
        self._pending = LocalBatchQueue[tuple[Runtime, Document, str | dict]]()
        self._changed = threading.Condition()
        self._closing = False
        self._webhook_timeout = webhook_timeout
        self._webhook_stop = threading.Event()
        self._webhook_slots = threading.BoundedSemaphore(capacity)
        self._webhooks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="batch-webhook")
        self._worker = threading.Thread(target=self._work, name="batch", daemon=True)
        self._worker.start()

    def start(
        self,
        runtime: Runtime,
        document: Document,
        voice: str | dict,
        output: BatchFormat,
        *,
        audio_format: AudioFormat = "wav",
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        release_cpu_slot: Callable[[], None] | None = None,
    ) -> dict:
        if runtime is None:
            raise RuntimeError("runtime is not ready")
        validate_batch(document, output, audio_format)
        with self._changed:
            active = sum(job.finished_at is None for job in self._jobs.values())
            if self._closing or active >= self.capacity:
                raise BatchBusy("batch queue is full")
            job = BatchJob(
                uuid4().hex, output, len(document.segments), audio_format=audio_format,
                webhook_url=webhook_url, webhook_secret=webhook_secret,
            )
            if webhook_url and not self._webhook_slots.acquire(blocking=False):
                raise BatchBusy("batch webhook queue is full")
            self._jobs.add(job)
            METRICS.record_batch_job_transition(None, job.state)
            if release_cpu_slot is not None:
                self._cpu_releases[job.id] = release_cpu_slot
            self._pending.enqueue(job.id, (runtime, document, voice))
            self._changed.notify()
            return job.snapshot()
    def _release_cpu_slot(self, job_id: str) -> None:
        release = self._cpu_releases.pop(job_id, None)
        if release is not None:
            release()
    def status(self, job_id: str) -> dict:
        with self._changed:
            return self._jobs.get(job_id).snapshot()

    def cancel(self, job_id: str) -> dict:
        with self._changed:
            job = self._jobs.get(job_id)
            if job.state in ("ready", "error"):
                raise BatchConflict("batch has already finished")
            job.cancel.set()
            if job.state == "queued":
                self._pending.discard(job_id)
                previous_state = job.state
                job.state = "cancelled"
                METRICS.record_batch_job_transition(previous_state, job.state)
                job.finished_at = time.monotonic()
                self._release_cpu_slot(job_id)
                if job.webhook_url:
                    self._webhook_slots.release()
                    job.webhook_url = job.webhook_secret = None
            return job.snapshot()

    def borrow_result(self, job_id: str):
        with self._changed:
            job = self._jobs.get(job_id)
            if job.state != "ready":
                raise BatchConflict("batch result is not ready")
            path = self.storage.path(f"job-{job.id}/{job.result_name}")
            job.readers += 1

        def release() -> None:
            with self._changed:
                job.readers -= 1

        return path, release

    def expire(self) -> None:
        cutoff = time.monotonic() - self.ttl
        with self._changed:
            expired = [
                job.id for job in self._jobs.values()
                if job.finished_at is not None and job.finished_at <= cutoff and not job.readers
            ]
            for job_id in expired:
                job = self._jobs.remove(job_id)
                METRICS.record_batch_job_transition(job.state, None)
        for job_id in expired:
            self._remove_folder(job_id)

        # A killed process can leave a job directory behind without any in-memory record.
        deadline = time.time() - self.ttl
        for path in self.directory.glob("job-*"):
            job_id = path.name[4:]
            try:
                if UUID(hex=job_id).hex != job_id or path.lstat().st_mtime > deadline:
                    continue
            except (ValueError, OSError):
                continue
            with self._changed:
                orphaned = job_id not in self._jobs
            if orphaned:
                self._remove_folder(job_id)

    def close(self) -> None:
        self._webhook_stop.set()
        with self._changed:
            self._closing = True
            for job in self._jobs.values():
                if job.finished_at is None:
                    job.cancel.set()
                    if job.state == "queued":
                        self._release_cpu_slot(job.id)
                    if job.state == "queued" and job.webhook_url:
                        self._webhook_slots.release()
                        job.webhook_url = job.webhook_secret = None
            self._pending.clear()
            self._changed.notify_all()
        self._worker.join()
        self._webhooks.shutdown(wait=True, cancel_futures=True)
        for job in self._jobs.values():
            self._remove_folder(job.id)

    def _folder(self, job_id: str) -> Path:
        return self.directory / f"job-{job_id}"

    def _remove_folder(self, job_id: str) -> None:
        path = self._folder(job_id)
        try:
            if path.resolve().parent == self.directory and not path.is_symlink():
                shutil.rmtree(path)
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("Could not clean batch directory %s", path, exc_info=True)

    def _work(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._closing or self._pending)
                if self._closing:
                    return
                job_id, (runtime, document, voice) = self._pending.dequeue()
                job = self._jobs.get(job_id)
                job.state = "running"
                METRICS.record_batch_job_transition("queued", job.state)

            state = "ready"
            error = None
            try:
                self._render(job, runtime, document, voice)
                _check_cancel(job.cancel)
            except _Cancelled:
                state = "cancelled"
            except Exception as exc:
                state = "error"
                error = f"{type(exc).__name__}: {exc}"
                log.exception("Batch %s failed", job_id)

            with self._changed:
                if job.cancel.is_set():
                    state, error = "cancelled", None
                previous_state = job.state
                job.state, job.error = state, error
                METRICS.record_batch_job_transition(previous_state, job.state)
                job.finished_at = time.monotonic()
                self._release_cpu_slot(job_id)
            if state != "ready":
                self._remove_folder(job_id)
            if url := job.webhook_url:
                self._finish_webhook(job, url)

    def _finish_webhook(self, job: BatchJob, url: str) -> None:
        secret = job.webhook_secret
        job.webhook_url = job.webhook_secret = None
        if job.state == "cancelled" or self._webhook_stop.is_set():
            self._webhook_slots.release()
            return
        body, headers = _webhook_message(job.snapshot(), secret)
        delivery = self._webhooks.submit(
            _deliver_webhook, job.id, url, body, headers, self._webhook_timeout, self._webhook_stop,
        )
        delivery.add_done_callback(self._webhook_done)

    def _webhook_done(self, delivery: Future[None]) -> None:
        self._webhook_slots.release()
        exception = None if delivery.cancelled() else delivery.exception()
        if exception is not None:
            METRICS.record_webhook(success=False)
            log.error("Batch webhook delivery failed unexpectedly")

    def _progress(self, job: BatchJob, completed: int, overflow: int) -> None:
        with self._changed:
            job.completed += completed
            job.overflow_cues += overflow

    def _render(self, job: BatchJob, runtime: Runtime, document: Document, voice: str | dict) -> None:
        render_batch(self._folder(job.id), job, runtime, document, voice, self._progress)


def render_batch(
    folder: Path,
    job: BatchJob,
    runtime: Runtime,
    document: Document,
    voice: str | dict,
    progress: Callable[[BatchJob, int, int], None],
) -> Path:
    def parts():
        for number, segment in enumerate(document.segments, 1):
            _check_cancel(job.cancel)
            log.info("Batch %s synthesizing segment %d/%d", job.id, number, job.total)
            with closing(_synthesize(runtime, segment.text, voice, job.cancel)) as chunks:
                yield segment, chunks
            progress(job, 1, 0)
            log.info("Batch %s completed segment %d/%d", job.id, number, job.total)

    folder.mkdir()
    result = folder / job.result_name
    with closing(parts()) as segments:
        if job.output == "zip":
            segment_path = folder / f"segment.{job.audio_format}"
            with zipfile.ZipFile(result, "w") as archive:
                for number, (_, chunks) in enumerate(segments, 1):
                    with open_mono_pcm16_writer(segment_path, job.audio_format, SAMPLE_RATE) as write:
                        _write_pcm(write, chunks)
                    _check_cancel(job.cancel)
                    archive.write(segment_path, f"{number:04d}.{job.audio_format}")
            segment_path.unlink()
        elif document.format == "srt":
            raw = folder / "timeline.pcm"
            with raw.open("w+b") as pcm:
                pcm.truncate(max(segment.end_ms for segment in document.segments) * BYTES_PER_MILLISECOND)
                for segment, chunks in segments:
                    if _place_cue(pcm, segment, chunks):
                        progress(job, 0, 1)
                pcm.seek(0)
                with open_mono_pcm16_writer(result, job.audio_format, SAMPLE_RATE) as write:
                    while block := pcm.read(COPY_BYTES):
                        _check_cancel(job.cancel)
                        write(block)
            raw.unlink()
        else:
            with open_mono_pcm16_writer(result, job.audio_format, SAMPLE_RATE) as write:
                _write_pcm(write, (block for _, chunks in segments for block in chunks))
    return result
