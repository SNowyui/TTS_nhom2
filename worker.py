"""Run the Mini-SaaS Batch worker independently of the HTTP API."""
from __future__ import annotations

import argparse
import logging
import math
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Callable
from uuid import uuid4

from app.audio_formats import AUDIO_MEDIA_TYPES
from app.backend import Runtime, detect_backend
from app.batch import (
    WEBHOOK_ATTEMPTS, BatchJob, BatchUnavailable, _Cancelled, _check_cancel, _webhook_message,
    post_webhook, render_batch, retry_webhook,
)
from app.batch_saas import BatchInput, BatchSaaSConfig, batch_status
from app.batch_store import LEASE_SECONDS, PostgresBatchJobStore
from app.download import bundle_ready
from app.japanese import JapaneseRuntime
from app.metrics import METRICS
from app.queue import QueueUnavailable, RedisBatchQueue
from app.storage import StorageBackend, StorageUnavailable, local_result_url

log = logging.getLogger("vieneu.worker")


class BatchWorker:
    def __init__(
        self, directory: Path, store: PostgresBatchJobStore, queue: RedisBatchQueue,
        storage: StorageBackend, runtime_for: Callable[[bool], Runtime | JapaneseRuntime],
        *, cipher=None, webhook_timeout: float = 5,
    ):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.store = store
        self.queue = queue
        self.storage = storage
        self.runtime_for = runtime_for
        self.cipher = cipher
        self.webhook_timeout = webhook_timeout
        self.stop = threading.Event()
        self.ready = threading.Event()

    def run(self) -> None:
        maintenance = threading.Thread(target=self._maintain, name="batch-maintenance", daemon=True)
        maintenance.start()
        prepared = False
        try:
            while not self.stop.is_set():
                try:
                    if not prepared:
                        self.store.state_counts()
                        self.queue.prepare()
                        prepared = True
                    message = self.queue.dequeue(reclaim_after_ms=LEASE_SECONDS * 1000)
                    self.ready.set()
                    if message is not None and not self.stop.is_set():
                        self._process(message.job_id)
                        if not self.stop.is_set():
                            self.queue.acknowledge(message)
                except QueueUnavailable:
                    self.ready.clear()
                    prepared = False
                    log.warning("Redis Batch queue unavailable")
                    self.stop.wait(1)
                except (BatchUnavailable, StorageUnavailable):
                    self.ready.clear()
                    log.warning("Batch state or object storage unavailable")
                    self.stop.wait(1)
        finally:
            self.ready.clear()
            self.stop.set()
            maintenance.join()

    def _process(self, job_id: str) -> None:
        lease_id = uuid4().hex
        row = self.store.claim(job_id, lease_id)
        if row is None:
            return
        job = BatchJob(job_id, row["output"], row["total"], audio_format=row["audio_format"])
        done = threading.Event()
        lease_lost = threading.Event()
        if row["cancel_requested"]:
            job.cancel.set()

        def renew_lease():
            while not done.wait(1):
                if self.stop.is_set():
                    job.cancel.set()
                    return
                try:
                    cancelled = self.store.renew(job_id, lease_id)
                except BatchUnavailable:
                    # An unconfirmed lease cannot publish. Another worker can reclaim it.
                    cancelled = None
                if cancelled is None:
                    lease_lost.set()
                    job.cancel.set()
                    return
                if cancelled:
                    job.cancel.set()

        def progress(current: BatchJob, completed: int, overflow: int) -> None:
            current.completed += completed
            current.overflow_cues += overflow
            if not self.store.progress(job_id, lease_id, current.completed, current.overflow_cues):
                current.cancel.set()
            _check_cancel(current.cancel)

        heartbeat = threading.Thread(target=renew_lease, name="batch-lease", daemon=True)
        heartbeat.start()
        key = None
        try:
            error = None
            state = "ready"
            try:
                _check_cancel(job.cancel)
                with TemporaryDirectory(prefix="render-", dir=self.directory) as directory:
                    folder = Path(directory)
                    source = folder / "input.json"
                    self.storage.download_file(row["input_object_key"], source)
                    inputs = BatchInput.load(source)
                    runtime = self.runtime_for(inputs.japanese)
                    _check_cancel(job.cancel)
                    result = render_batch(folder / "output", job, runtime, inputs.document, inputs.voice, progress)
                    _check_cancel(job.cancel)
                    extension = result.suffix[1:]
                    media = "application/zip" if extension == "zip" else AUDIO_MEDIA_TYPES[extension]
                    key = f"batch/{job_id}/{lease_id}/{result.name}"
                    self.storage.put_file(key, result, media)
            except _Cancelled:
                # The final write also checks the stored user cancellation and the worker lease.
                state = "cancelled"
            except (BatchUnavailable, StorageUnavailable):
                self._discard_result(key, job_id)
                raise
            except Exception as exc:
                state, error = "error", "Batch synthesis failed"
                log.error("Batch %s failed (%s)", job_id, type(exc).__name__)

            published = None
            if not self.stop.is_set() and not lease_lost.is_set():
                # A database disconnect during commit may leave the result published.
                # Preserve the object if the committed outcome cannot be determined.
                published = self.store.finish(job_id, lease_id, state, key if state == "ready" else None, error)
            if key and published != "ready":
                self._discard_result(key, job_id)
            if published is None and not self.stop.is_set():
                raise BatchUnavailable("Batch lease could not be confirmed")
        finally:
            done.set()
            heartbeat.join()

    def _discard_result(self, key: str | None, job_id: str) -> None:
        if key is not None:
            try:
                self.storage.delete(key)
            except OSError:
                log.warning("Could not delete unclaimed Batch result %s", job_id)

    def _maintain(self) -> None:
        next_cleanup = 0.0
        while not self.stop.is_set():
            try:
                for job_id in self.store.due_for_dispatch():
                    self.queue.enqueue(job_id)
                    self.store.mark_dispatched(job_id)
            except (BatchUnavailable, QueueUnavailable):
                log.warning("Could not redispatch pending Batch jobs")
            try:
                self._send_webhook()
            except BatchUnavailable:
                log.warning("Could not update Batch webhook delivery")
            if monotonic() >= next_cleanup:
                next_cleanup = monotonic() + 30
                try:
                    for row in self.store.expired():
                        if self.stop.is_set():
                            break
                        self.storage.delete(row["input_object_key"])
                        if row["object_key"]:
                            self.storage.delete(row["object_key"])
                        self.store.remove(row["id"])
                except (BatchUnavailable, OSError):
                    log.warning("Could not clean expired Batch objects")
            self.stop.wait(0.5)

    def _send_webhook(self) -> None:
        row = self.store.next_webhook(self.webhook_timeout * 3 + 5)
        if row is None:
            return
        attempt = row["webhook_attempts"]
        secret = None
        try:
            if row["webhook_secret"]:
                if self.cipher is None:
                    raise ValueError("worker has no webhook key")
                secret = self.cipher.decrypt(bytes(row["webhook_secret"])).decode("utf-8")
        except Exception:
            log.error("Could not decrypt webhook secret for Batch %s", row["id"])
            self.store.finish_webhook(row["id"], attempt, None)
            METRICS.record_webhook(success=False)
            return
        status = batch_status(row)
        if status["state"] == "ready":
            status["result_url"] = local_result_url(row["id"])
        body, headers = _webhook_message(status, secret, timestamp=row["finished_at"])
        code = post_webhook(row["webhook_url"], body, headers, self.webhook_timeout)
        if retry_webhook(code) and attempt < WEBHOOK_ATTEMPTS:
            self.store.finish_webhook(row["id"], attempt, 0.25 * 2 ** (attempt - 1))
        else:
            self.store.finish_webhook(row["id"], attempt, None)
            METRICS.record_webhook(success=code is not None and 200 <= code < 300)

    def metrics(self) -> str:
        counts = self.store.state_counts()
        lines = ["# TYPE batch_jobs_by_status gauge"]
        for state in ("queued", "running", "ready", "error", "cancelled"):
            lines.append(f'batch_jobs_by_status{{status="{state}"}} {counts.get(state, 0)}')
        lines.extend(["# TYPE batch_queue_depth gauge", f"batch_queue_depth {counts.get('queued', 0)}"])
        lines.append("# TYPE webhooks_total counter")
        for outcome, count in METRICS.snapshot()["webhooks_total"].items():
            lines.append(f'webhooks_total{{outcome="{outcome}"}} {count}')
        return "\n".join(lines) + "\n"


def metrics_server(worker: BatchWorker, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                status, body = (200, "ready\n") if worker.ready.is_set() else (503, "unavailable\n")
            elif self.path == "/metrics":
                try:
                    status, body = 200, worker.metrics()
                except BatchUnavailable:
                    status, body = 503, "unavailable\n"
            else:
                status, body = 404, "not found\n"
            encoded = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=os.getenv("VIENEU_MODEL_DIR") or None)
    parser.add_argument("--metrics-host", default=os.getenv("VIENEU_WORKER_METRICS_HOST", "127.0.0.1"))
    parser.add_argument("--metrics-port", type=int, default=os.getenv("VIENEU_WORKER_METRICS_PORT", "8766"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    config = BatchSaaSConfig.from_env()
    timeout = float(os.getenv("VIENEU_WEBHOOK_TIMEOUT", "5"))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("VIENEU_WEBHOOK_TIMEOUT must be a positive number")
    directory = Path(os.getenv("VIENEU_DATA_DIR") or Path.home() / ".vieneu").expanduser().resolve()
    cpu_lock = threading.Lock()
    backend = detect_backend("cpu")
    if args.model_dir and not bundle_ready(args.model_dir, backend.precision):
        raise ValueError(f"Missing or invalid local {backend.precision} model bundle")
    runtime = Runtime(backend, args.model_dir, cpu_lock=cpu_lock)
    queue = RedisBatchQueue(config.redis_url)
    japanese = None

    def runtime_for(use_japanese: bool):
        nonlocal japanese
        if not use_japanese:
            return runtime
        if japanese is None:
            japanese_loader = JapaneseRuntime(directory / "models" / "ja", cpu_lock=cpu_lock, stop=worker.stop)
            japanese_loader.load()
            japanese = japanese_loader
        return japanese

    worker = BatchWorker(
        directory / "batch-worker", PostgresBatchJobStore(config.database_url), queue, config.storage(),
        runtime_for, cipher=config.cipher(), webhook_timeout=timeout,
    )

    def stop_worker(_signum, _frame):
        worker.stop.set()

    signal.signal(signal.SIGINT, stop_worker)
    signal.signal(signal.SIGTERM, stop_worker)
    try:
        runtime.load()
        runtime.warmup()
        with metrics_server(worker, args.metrics_host, args.metrics_port) as server:
            metrics_thread = threading.Thread(target=server.serve_forever, name="worker-metrics", daemon=True)
            metrics_thread.start()
            try:
                worker.run()
            finally:
                server.shutdown()
                metrics_thread.join()
    finally:
        queue.close()
        runtime.close()
        if japanese is not None:
            japanese.close()


if __name__ == "__main__":
    main()
