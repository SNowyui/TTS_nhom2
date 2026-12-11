"""Document parsing, background synthesis and temporary batch results."""
from __future__ import annotations

import io
import logging
import shutil
import threading
import time
import wave
import zipfile
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Literal
from uuid import UUID, uuid4
from xml.etree import ElementTree

import numpy as np

from .backend import SAMPLE_RATE, Runtime, pcm16
from .text_proc import chunk_text, parse_srt_text

log = logging.getLogger("vieneu.app")
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
BATCH_TTL_SECONDS = 3600
CLEANUP_INTERVAL_SECONDS = 30
MAX_WAV_PCM_BYTES = (2**32 - 37) & ~1
BYTES_PER_MILLISECOND = SAMPLE_RATE * 2 // 1000
COPY_BYTES = 256 * 1024
BatchFormat = Literal["wav", "zip"]


class BatchError(Exception):
    pass


class BatchNotFound(BatchError):
    pass


class BatchConflict(BatchError):
    pass


class BatchBusy(BatchError):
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


@contextmanager
def _wav(path: Path):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        yield wav


def _write_pcm(wav, chunks) -> None:
    size = 0
    for block in chunks:
        size += len(block)
        if size > MAX_WAV_PCM_BYTES:
            raise ValueError("audio exceeds the WAV size limit")
        wav.writeframesraw(block)


def _place_cue(pcm: BinaryIO, segment: Segment, chunks) -> None:
    if segment.start_ms is None or segment.end_ms is None:
        raise ValueError("SRT segment is missing start_ms or end_ms")
    position = max(0, segment.start_ms) * BYTES_PER_MILLISECOND
    available = max(0, segment.end_ms) * BYTES_PER_MILLISECOND - position
    for block in chunks:
        block = block[:available]
        if not block:
            return
        pcm.seek(position)
        previous = pcm.read(len(block))
        mixed = np.frombuffer(previous, dtype="<i2").astype(np.int32)
        mixed += np.frombuffer(block, dtype="<i2")
        pcm.seek(position)
        pcm.write(mixed.clip(-32768, 32767).astype("<i2").tobytes())
        position += len(block)
        available -= len(block)
        if not available:
            return


@dataclass
class _Job:
    id: str
    output: BatchFormat
    total: int
    cancel: threading.Event = field(default_factory=threading.Event)
    state: str = "queued"
    completed: int = 0
    error: str | None = None
    finished_at: float | None = None
    readers: int = 0

    def snapshot(self) -> dict:
        status = {
            "id": self.id, "state": self.state, "completed": self.completed, "total": self.total,
            "error": self.error, "cancel_requested": self.cancel.is_set(),
        }
        if self.state == "ready":
            status["result_url"] = f"/api/batch/{self.id}/result"
        return status


class BatchManager:
    """One background worker and a bounded number of pending jobs."""

    def __init__(self, directory: Path, capacity: int, ttl: float = BATCH_TTL_SECONDS):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.capacity = capacity
        self.ttl = ttl
        self._jobs: dict[str, _Job] = {}
        self._pending: dict[str, tuple[Runtime, Document, str | dict]] = {}
        self._changed = threading.Condition()
        self._closing = False
        self._worker = threading.Thread(target=self._work, name="batch", daemon=True)
        self._worker.start()

    def start(self, runtime: Runtime, document: Document, voice: str | dict, output: BatchFormat) -> dict:
        if runtime is None:
            raise RuntimeError("runtime is not ready")
        if output == "wav" and document.format == "srt":
            end_times = [segment.end_ms for segment in document.segments if segment.end_ms is not None]
            if not end_times or len(end_times) != len(document.segments):
                raise ValueError("SRT cues must have valid end timestamps for WAV timeline export")
            if max(end_times) * BYTES_PER_MILLISECOND > MAX_WAV_PCM_BYTES:
                raise ValueError("subtitle timeline exceeds the WAV size limit")
        with self._changed:
            active = sum(job.finished_at is None for job in self._jobs.values())
            if self._closing or active >= self.capacity:
                raise BatchBusy("batch queue is full")
            job = _Job(uuid4().hex, output, len(document.segments))
            self._jobs[job.id] = job
            self._pending[job.id] = (runtime, document, voice)
            self._changed.notify()
            return job.snapshot()

    def status(self, job_id: str) -> dict:
        with self._changed:
            return self._get(job_id).snapshot()

    def cancel(self, job_id: str) -> dict:
        with self._changed:
            job = self._get(job_id)
            if job.state in ("ready", "error"):
                raise BatchConflict("batch has already finished")
            job.cancel.set()
            if job.state == "queued":
                del self._pending[job_id]
                job.state = "cancelled"
                job.finished_at = time.monotonic()
            return job.snapshot()

    def borrow_result(self, job_id: str):
        with self._changed:
            job = self._get(job_id)
            if job.state != "ready":
                raise BatchConflict("batch result is not ready")
            job.readers += 1

        def release() -> None:
            with self._changed:
                job.readers -= 1

        return self._folder(job.id) / f"result.{job.output}", release

    def expire(self) -> None:
        cutoff = time.monotonic() - self.ttl
        with self._changed:
            expired = [
                job_id for job_id, job in self._jobs.items()
                if job.finished_at is not None and job.finished_at <= cutoff and not job.readers
            ]
            for job_id in expired:
                del self._jobs[job_id]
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
        with self._changed:
            self._closing = True
            for job in self._jobs.values():
                if job.finished_at is None:
                    job.cancel.set()
            self._pending.clear()
            self._changed.notify_all()
        self._worker.join()
        for job_id in self._jobs:
            self._remove_folder(job_id)

    def _get(self, job_id: str) -> _Job:
        job = self._jobs.get(job_id)
        if job is None:
            raise BatchNotFound("batch not found")
        return job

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
                job_id = next(iter(self._pending))
                runtime, document, voice = self._pending.pop(job_id)
                job = self._jobs[job_id]
                job.state = "running"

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
                job.state, job.error = state, error
                job.finished_at = time.monotonic()
            if state != "ready":
                self._remove_folder(job_id)

    def _parts(self, job: _Job, runtime: Runtime, document: Document, voice: str | dict):
        total = len(document.segments)
        for idx, segment in enumerate(document.segments, 1):
            _check_cancel(job.cancel)
            log.info("Batch %s synthesizing segment %d/%d", job.id, idx, total)
            with closing(_synthesize(runtime, segment.text, voice, job.cancel)) as chunks:
                yield segment, chunks
            with self._changed:
                job.completed += 1
                done = job.completed
            log.info("Batch %s completed segment %d/%d", job.id, done, total)

    def _render(self, job: _Job, runtime: Runtime, document: Document, voice: str | dict) -> None:
        folder = self._folder(job.id)
        folder.mkdir()
        parts = self._parts(job, runtime, document, voice)
        with closing(parts):
            if job.output == "zip":
                with zipfile.ZipFile(folder / "result.zip", "w") as archive:
                    segment_wav = folder / "segment.wav"
                    for number, (_, chunks) in enumerate(parts, 1):
                        with _wav(segment_wav) as wav:
                            _write_pcm(wav, chunks)
                        _check_cancel(job.cancel)
                        archive.write(segment_wav, f"{number:04d}.wav")
                    segment_wav.unlink()
            elif document.format == "srt":
                raw = folder / "timeline.pcm"
                with raw.open("w+b") as pcm:
                    pcm.truncate(max(segment.end_ms for segment in document.segments) * BYTES_PER_MILLISECOND)
                    for segment, chunks in parts:
                        _place_cue(pcm, segment, chunks)
                    pcm.seek(0)
                    with _wav(folder / "result.wav") as wav:
                        while block := pcm.read(COPY_BYTES):
                            _check_cancel(job.cancel)
                            wav.writeframesraw(block)
                raw.unlink()
            else:
                with _wav(folder / "result.wav") as wav:
                    _write_pcm(wav, (block for _, chunks in parts for block in chunks))