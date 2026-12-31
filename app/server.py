"""HTTP surface for the wrapper app.

Kept deliberately small: a status endpoint the UI polls while the model loads,
a voice list, a PCM streaming endpoint, and voice-cloning upload. Any desktop
shell (Tauri, Electron, pywebview) can host this process and point at it.
"""
from __future__ import annotations

import asyncio
import hmac
import io
import logging
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.openapi.docs import get_swagger_ui_oauth2_redirect_html
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from pydantic import AnyHttpUrl, BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send
from .auth import APIKeyStore, APIKeyStoreUnavailable, KeyScope, RevokedAPIKey
from .rate_limit import RateLimiter
from .audio_formats import AUDIO_MEDIA_TYPES, open_mono_pcm16_writer
from .audio_formats import AudioFormat as BatchAudioFormat
from .backend import (
    SAMPLE_RATE,
    Backend,
    PresetVoiceProtected,
    Runtime,
    Stream,
    VoiceLibraryError,
    VoiceLibraryUnavailable,
    VoiceNameTaken,
    VoiceNotFound,
    VoiceReferenceError,
    detect_backend,
    pcm16,
)
from .batch import (
    CLEANUP_INTERVAL_SECONDS,
    MAX_DOCUMENT_BYTES,
    BatchBusy,
    BatchConflict,
    BatchError,
    BatchFormat,
    BatchManager,
    BatchNotFound,
    BatchUnavailable,
    Document,
    parse_document,
)
from .batch_saas import BatchSaaSConfig, SaaSBatchManager
from .download import bundle_ready, ensure_models
from .japanese import (
    JAPANESE_VOICES,
    SETUP_HINT,
    JapaneseRuntime,
    JapaneseTextError,
    japanese_installed,
    resolve_japanese_voice,
)
from .metrics import METRICS, MetricsMiddleware
from .settings import CPU_PRECISIONS, DEFAULT_VOICE, Settings, environment_precision, read_settings, write_settings
from .storage import StorageUnavailable
from .usage import CharacterQuotaExceeded, UsageMiddleware, UsageStore

if TYPE_CHECKING:
    from .postgres import PostgresAPIKeyStore
    from .redis_limit import RedisRateLimiter

log = logging.getLogger("vieneu.app")
STATIC = Path(__file__).parent / "static"

# How often the streaming endpoint checks whether the producer has a new chunk.
# Chunks are ~100 ms of audio, so this only adds a few ms of wake-up latency.
STREAM_POLL_SECONDS = 0.015
MAX_VOICE_UPLOAD_BYTES = 10 * 1024 * 1024
VOICE_MULTIPART_OVERHEAD_BYTES = 64 * 1024
UPLOAD_TOO_LARGE = "audio upload is too large"

ENV_PRECISION = environment_precision()
ENV_PRECISION_LOCKED = ENV_PRECISION is not None


class MultipartUploadRoute(APIRoute):
    """Bound the multipart stream before FastAPI parses or spools it."""

    def get_route_handler(self):
        handle = super().get_route_handler()
        voice_upload = self.path == "/api/voices"
        detail = UPLOAD_TOO_LARGE if voice_upload else "document upload is too large"

        async def limited_handler(request: Request) -> Response:
            max_file_bytes = MAX_VOICE_UPLOAD_BYTES if voice_upload else MAX_DOCUMENT_BYTES
            max_body_bytes = max_file_bytes + VOICE_MULTIPART_OVERHEAD_BYTES
            try:
                content_length = int(request.headers.get("content-length", "0"))
            except ValueError as exc:
                raise HTTPException(400, "invalid Content-Length") from exc
            if content_length > max_body_bytes:
                raise HTTPException(413, detail)

            received = 0

            async def receive():
                nonlocal received
                message = await request.receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > max_body_bytes:
                        # Let the multipart parser close any temporary uploads.
                        raise MultiPartException(detail)
                return message

            try:
                return await handle(Request(request.scope, receive))
            except StarletteHTTPException as exc:
                if received > max_body_bytes:
                    raise HTTPException(413, detail) from exc
                raise

        return limited_handler


def _user_data_dir() -> Path:
    """Writable state. Inside an installed app the bundle is read-only, so the
    cloned-voice library has to live under the user's profile."""
    if configured := os.environ.get("VIENEU_DATA_DIR"):
        return Path(configured).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VieNeuTTS"
    return Path(__file__).resolve().parents[1] / "data"


MODE = os.environ.get("VIENEU_MODE", "desktop").strip().lower()
if MODE not in {"desktop", "server"}:
    raise ValueError("VIENEU_MODE must be 'desktop' or 'server'")

API_KEY = os.environ.get("VIENEU_API_KEY", "")
ADMIN_KEY = os.environ.get("VIENEU_ADMIN_KEY", "").encode("utf-8")
CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("VIENEU_CORS_ORIGINS", "").split(",")
    if origin.strip()
]


def _valid_admin_key(supplied: bytes) -> bool:
    return bool(ADMIN_KEY) and hmac.compare_digest(supplied, ADMIN_KEY)


def _webhook_origin(url: AnyHttpUrl) -> tuple[str, str | None, int | None]:
    return url.scheme, url.host, url.port


WEBHOOK_ORIGINS = frozenset(
    _webhook_origin(AnyHttpUrl(origin.strip()))
    for origin in os.environ.get("VIENEU_WEBHOOK_ORIGINS", "").split(",")
    if origin.strip()
)


def _cpu_queue_size() -> int:
    value = os.environ.get("VIENEU_CPU_QUEUE_SIZE", "4")
    try:
        size = int(value)
    except ValueError as exc:
        raise ValueError("VIENEU_CPU_QUEUE_SIZE must be a non-negative integer") from exc
    if size < 0:
        raise ValueError("VIENEU_CPU_QUEUE_SIZE must be a non-negative integer")
    return size


def _webhook_timeout() -> float:
    try:
        timeout = float(os.environ.get("VIENEU_WEBHOOK_TIMEOUT", "5"))
    except ValueError as exc:
        raise ValueError("VIENEU_WEBHOOK_TIMEOUT must be a positive number") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("VIENEU_WEBHOOK_TIMEOUT must be a positive number")
    return timeout


DATA = _user_data_dir()
VOICES_FILE = DATA / "user_voices.json"

DEFAULT_RPM = 60

if MODE == "server":
    DEFAULT_RPM = int(os.environ.get("VIENEU_DEFAULT_RPM", "60"))
    if DEFAULT_RPM < 1:
        raise ValueError("VIENEU_DEFAULT_RPM must be positive")

DATABASE_URL = os.getenv("VIENEU_DATABASE_URL", "").strip() if MODE == "server" else ""
REDIS_URL = os.getenv("VIENEU_REDIS_URL", "").strip() if MODE == "server" else ""
KEY_STORE = None
REDIS_LIMITER = None
if REDIS_URL:
    from .redis_limit import RedisQuota, RedisRateLimiter

    REDIS_LIMITER = RedisRateLimiter(REDIS_URL, ip_rpm=int(os.getenv("VIENEU_IP_RPM", "120")))

if DATABASE_URL:
    from .postgres import PostgresAPIKeyStore, PostgresUsageStore

    KEY_STORE = PostgresAPIKeyStore(DATABASE_URL, API_KEY, DEFAULT_RPM)
    usage_store = PostgresUsageStore(
        DATABASE_URL, RedisQuota(REDIS_LIMITER.client) if REDIS_LIMITER else None,
    )
elif MODE == "server":
    KEY_STORE = APIKeyStore(DATA, API_KEY, DEFAULT_RPM)
    usage_store = UsageStore(DATA / "usage.db")


def _japanese_status() -> dict:
    enabled = japanese_installed()
    return {
        "state": "not_loaded" if enabled else "disabled",
        "error": None if enabled else SETUP_HINT,
        "download": {"done": 0, "total": 0},
    }


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.settings_lock = threading.Lock()
        self.stop_loading = threading.Event()
        self.state = "loading"          # loading | ready | error
        self.backend: Backend | None = None
        self.runtime: Runtime | None = None
        self.error: str | None = None
        self.precision_reload_error: str | None = None
        self.gpu_name = ""
        self.download = {"active": False, "done": 0, "total": 0, "file": "", "error": None}
        # Kokoro survives precision changes. Every replacement VieNeu runtime
        # must contend for the same lock, including during ONNX construction.
        self.cpu_lock = threading.Lock()
        self.japanese = _japanese_status()
        self.japanese_runtime: JapaneseRuntime | None = None
        self.japanese_lock = threading.Lock()
        self.japanese_stop = threading.Event()


STATE = State()


class _QueueLease:
    def __init__(self, limiter: "CpuQueueLimiter") -> None:
        self._limiter = limiter
        self._released = False
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._limiter._release()


class CpuQueueLimiter:
    """Bound CPU inference to one active request plus a finite waiting queue."""

    def __init__(self, queue_size: int) -> None:
        if queue_size < 0:
            raise ValueError("queue_size must be non-negative")
        self.capacity = queue_size + 1
        self._admitted = 0
        self._lock = threading.Lock()

    def try_acquire(self) -> _QueueLease | None:
        with self._lock:
            if self._admitted >= self.capacity:
                return None
            self._admitted += 1
            METRICS.adjust_cpu_queue_depth(1)
        return _QueueLease(self)

    def _release(self) -> None:
        with self._lock:
            self._admitted -= 1
            METRICS.adjust_cpu_queue_depth(-1)


class ServerMiddleware:
    """Apply optional API-key auth and bound expensive CPU requests."""

    _CPU_REQUESTS = {("/api/speech", "POST"), ("/api/voices", "POST")}

    @staticmethod
    def _required_scope(path: str, method: str) -> KeyScope | None:
        if path == "/api/speech" and method == "POST":
            return "tts"
        if path == "/api/batch" or path.startswith("/api/batch/"):
            return "batch"
        if ((path == "/api/voices" and method == "POST")
                or (path.startswith("/api/voices/") and method in {"PATCH", "DELETE"})):
            return "voices:clone"
        return None

    def __init__(
        self,
        app: ASGIApp,
        *,
        api_key: str,
        server_mode: bool,
        queue_limiter: CpuQueueLimiter,
        state: State,
        key_store: APIKeyStore | PostgresAPIKeyStore | None = None,
        redis_limiter: RedisRateLimiter | None = None,
    ) -> None:
        self.app = app
        self.api_key = api_key.encode("utf-8")
        self.server_mode = server_mode
        self.queue_limiter = queue_limiter
        self.state = state
        self.key_store = key_store
        self.rate_limiter = redis_limiter or RateLimiter()
        self.redis_limiter = redis_limiter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.server_mode:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        prefix = scope.get("root_path", "").rstrip("/")
        if prefix and path.startswith(prefix + "/"):
            path = path[len(prefix):]
        method = scope.get("method", "")
        headers = dict(scope.get("headers", []))
        preflight = method == "OPTIONS" and b"origin" in headers and b"access-control-request-method" in headers
        if (path.startswith("/api/admin/") or path == "/api/metrics") and not preflight:
            if not _valid_admin_key(headers.get(b"x-admin-key", b"")):
                await JSONResponse(
                    {"detail": "Admin access denied"},
                    status_code=403,
                )(scope, receive, send)
                return

        elif (
            path.startswith("/api/")
            and path != "/api/health"
            and not preflight
        ):
            supplied = headers.get(b"x-api-key", b"")

            if self.key_store is not None:
                # PostgreSQL deployments require a valid key even before the first
                # client is provisioned. A database outage must not disable auth.
                if DATABASE_URL or ADMIN_KEY or self.key_store.has_any_auth():
                    raw = supplied.decode("utf-8", errors="replace")
                    try:
                        if DATABASE_URL:
                            client = await asyncio.to_thread(self.key_store.authenticate, raw)
                        else:
                            client = self.key_store.authenticate(raw)
                    except APIKeyStoreUnavailable:
                        await JSONResponse({"detail": "API key store unavailable"}, status_code=503)(
                            scope, receive, send
                        )
                        return

                    if client is None:
                        await JSONResponse(
                            {"detail": "Missing or invalid X-API-Key"},
                            status_code=401,
                            headers={"WWW-Authenticate": "ApiKey"},
                        )(scope, receive, send)
                        return

                    state = scope.setdefault("state", {})
                    state["client_id"] = client.client_id
                    state["client"] = client

                    if self.redis_limiter is not None:
                        # Uvicorn resolves forwarded addresses only for trusted proxies.
                        peer = scope.get("client")
                        try:
                            decision = await asyncio.to_thread(
                                self.redis_limiter.check, client.client_id, client.rate_limit_rpm,
                                peer[0] if peer else "unknown",
                            )
                        except OSError:
                            await JSONResponse({"detail": "Rate limiter unavailable"}, status_code=503)(
                                scope, receive, send
                            )
                            return
                    else:
                        decision = self.rate_limiter.check(client.client_id, client.rate_limit_rpm)

                    rate_headers = self.rate_limiter.headers(decision)

                    if not decision.allowed:
                        await JSONResponse(
                            {
                                "detail": "Rate limit exceeded",
                                "code": "rate_limit_exceeded",
                            },
                            status_code=429,
                            headers=rate_headers,
                        )(scope, receive, send)
                        return

                    required = self._required_scope(path, method)
                    if required == "voices:clone" and not client.allow_clone:
                        await JSONResponse(
                            {"detail": "Plan does not allow voice cloning", "code": "plan_restricted"},
                            status_code=403, headers=rate_headers,
                        )(scope, receive, send)
                        return
                    if required is not None and required not in client.scopes:
                        await JSONResponse(
                            {"detail": "API key lacks the required scope",
                             "code": "insufficient_scope", "required_scope": required},
                            status_code=403,
                            headers=rate_headers,
                        )(scope, receive, send)
                        return

                    original_send = send

                    async def send_with_rate_headers(message):
                        if message["type"] == "http.response.start":
                            message = dict(message)
                            message["headers"] = list(
                                message.get("headers", [])
                            ) + [
                                (name.lower().encode(), value.encode())
                                for name, value in rate_headers.items()
                            ]
                        await original_send(message)

                    send = send_with_rate_headers

            elif self.api_key and not hmac.compare_digest(
                supplied, self.api_key
            ):
                await JSONResponse(
                    {"detail": "Missing or invalid X-API-Key"},
                    status_code=401,
                    headers={"WWW-Authenticate": "ApiKey"},
                )(scope, receive, send)
                return
        state = scope.setdefault("state", {})
        if "client_id" not in state:
            label = headers.get(b"x-client-id", b"").strip()
            fallback = "legacy" if self.api_key else "anonymous"
            if (label and len(label) <= 128 and label.isascii()
                    and not hmac.compare_digest(label, self.api_key)
                    and not hmac.compare_digest(label, ADMIN_KEY)):
                state["client_id"] = label.decode("ascii")
            else:
                state["client_id"] = fallback

        backend = self.state.backend
        if (
            (path, method) in self._CPU_REQUESTS
            and backend is not None
            and backend.device == "cpu"
        ):
            lease = self.queue_limiter.try_acquire()
            if lease is None:
                response = JSONResponse(
                    {"detail": "CPU request queue is full"},
                    status_code=429,
                    headers={"Retry-After": "1"},
                )
                await response(scope, receive, send)
                return
            try:
                await self.app(scope, receive, send)
            finally:
                lease.release()
            return

        await self.app(scope, receive, send)


CPU_QUEUE = CpuQueueLimiter(_cpu_queue_size())


def _set_download(info: dict) -> None:
    with STATE.lock:
        STATE.download = info


def _load_japanese(state: State, stop: threading.Event) -> None:
    def update_download(done: int, total: int) -> None:
        with state.japanese_lock:
            if not stop.is_set():
                state.japanese["download"] = {"done": done, "total": total}

    runtime = None
    try:
        runtime = JapaneseRuntime(
            DATA / "models" / "ja",
            cpu_lock=state.cpu_lock,
            progress=update_download,
            stop=stop,
        )
        runtime.load()
    except Exception as exc:
        with state.japanese_lock:
            if not stop.is_set():
                state.japanese.update(state="error", error=f"{type(exc).__name__}: {exc}")
        if not stop.is_set():
            log.exception("Japanese model load failed")
    else:
        with state.japanese_lock:
            if not stop.is_set():
                state.japanese_runtime = runtime
                state.japanese.update(state="ready", error=None)
                return
    if runtime is not None:
        runtime.close()


def _japanese_runtime() -> JapaneseRuntime:
    """Start one background loader and let callers retry while it runs."""
    with STATE.japanese_lock:
        state = STATE.japanese["state"]
        if state == "disabled":
            raise HTTPException(503, SETUP_HINT)
        if STATE.japanese_stop.is_set():
            raise HTTPException(503, "Japanese model is shutting down")
        if STATE.japanese_runtime is not None:
            return STATE.japanese_runtime
        previous_error = STATE.japanese.get("error")
        if state != "loading":
            worker = threading.Thread(
                target=_load_japanese, args=(STATE, STATE.japanese_stop), name="kokoro-load", daemon=True,
            )
            STATE.japanese = {"state": "loading", "error": None, "download": {"done": 0, "total": 0}}
            try:
                worker.start()
            except RuntimeError as exc:
                STATE.japanese.update(state="error", error=str(exc))
                raise HTTPException(503, "Cannot start Japanese model loader") from exc
    detail = "Japanese model is loading. Check /api/status and try again when it is ready."
    if previous_error:
        detail = f"{detail} Previous attempt: {previous_error}"
    raise HTTPException(503, detail, headers={"Retry-After": "2"})


def _available_cpu_precisions(model_dir: Path | None) -> tuple[str, ...]:
    if model_dir is None:
        return CPU_PRECISIONS
    return tuple(precision for precision in CPU_PRECISIONS if bundle_ready(model_dir, precision))


def _load(
    prefer: str,
    model_dir: Path | None,
    stop: threading.Event | None = None,
    *,
    restore_precision: str | None = None,
    report_failure: bool = True,
) -> str | None:
    if stop is not None and stop.is_set():
        return None
    runtime = None
    try:
        backend = detect_backend(prefer)
        if backend.device == "cpu":
            requested = restore_precision or (
                ENV_PRECISION if ENV_PRECISION_LOCKED else read_settings(DATA).precision
            )
            available = _available_cpu_precisions(model_dir)
            if requested not in available:
                if ENV_PRECISION_LOCKED or restore_precision or not available:
                    raise ValueError(
                        f"Thiếu bộ trọng số {requested} trong {model_dir}. "
                        "Hãy kiểm tra đường dẫn model hoặc VIENEU_PRECISION."
                    )
                log.warning("Using local %s weights because %s is unavailable.", available[0], requested)
                requested = available[0]
            backend = replace(backend, precision=requested)
        if backend.device == "cuda":
            from .backend import probe_gpu
            STATE.gpu_name = probe_gpu()[2]

        # Lite build: no weights shipped, fetch them on first launch (resumable,
        # with progress the UI can render instead of a silent hang).
        if model_dir is None and backend.device == "cpu" and getattr(sys, "frozen", False):
            model_dir = ensure_models(DATA / "models" / "bundle", backend.precision, _set_download)

        runtime = Runtime(backend, model_dir, cpu_lock=STATE.cpu_lock)
        with STATE.lock:
            if stop is not None and stop.is_set():
                return
            STATE.backend = backend
        with runtime._guard():
            runtime.load()
        runtime.load_voices(VOICES_FILE)
        runtime.warmup()
        with STATE.lock:
            if stop is not None and stop.is_set():
                return
            STATE.runtime = runtime
            STATE.state = "ready"
        log.info("model ready: %s/%s in %.1fs", backend.engine, backend.device, runtime.load_seconds)
    except Exception as exc:  # surface the real reason in the UI, don't swallow it
        log.exception("model load failed")
        error = f"{type(exc).__name__}: {exc}"
        with STATE.lock:
            if report_failure and (stop is None or not stop.is_set()):
                STATE.state = "error"
                STATE.error = error
        return error
    finally:
        if runtime is not None and STATE.runtime is not runtime:
            runtime.close()
    return None


def _reload_runtime_async(prefer: str, model_dir: Path | None) -> None:
    with STATE.lock:
        old_runtime = STATE.runtime
        old_state, old_error = STATE.state, STATE.error
        old_reload_error = STATE.precision_reload_error
        stop = STATE.stop_loading
        STATE.state = "loading"
        STATE.runtime = None
        STATE.error = STATE.precision_reload_error = None

    def _worker() -> None:
        if old_runtime is not None:
            try:
                with old_runtime._guard():
                    old_runtime.close()
            except Exception:
                pass
        if stop.is_set():
            return
        error = _load(prefer, model_dir, stop, report_failure=old_runtime is None)
        if error and old_runtime is not None and not stop.is_set():
            previous_precision = old_runtime.backend.precision
            with STATE.settings_lock:
                settings = read_settings(DATA)
                try:
                    write_settings(DATA, settings.model_copy(update={"precision": previous_precision}))
                except OSError:
                    log.exception("Could not restore saved CPU precision")
            with STATE.lock:
                STATE.precision_reload_error = error
            _load(prefer, model_dir, stop, restore_precision=previous_precision)

    try:
        threading.Thread(target=_worker, name="runtime-reload", daemon=True).start()
    except RuntimeError:
        with STATE.lock:
            STATE.state, STATE.runtime, STATE.error = old_state, old_runtime, old_error
            STATE.precision_reload_error = old_reload_error
        raise


async def _expire_batches(batches: BatchManager, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(batches.expire)
        except OSError:
            log.exception("Unable to clean up expired batch files")
        try:
            await asyncio.wait_for(stop.wait(), timeout=CLEANUP_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    if MODE == "server" and not DATABASE_URL and not ADMIN_KEY and not KEY_STORE.has_any_auth():
        log.warning(
            "Server mode is running without VIENEU_API_KEY. "
            "API authentication is disabled. "
            "Set VIENEU_API_KEY before exposing the server to a network."
        )

    DATA.mkdir(parents=True, exist_ok=True)
    stop_cleanup = asyncio.Event()
    cleanup = None
    if DATABASE_URL and REDIS_URL and os.getenv("VIENEU_S3_ENDPOINT", "").strip():
        batches = await asyncio.to_thread(
            SaaSBatchManager, DATA / "batch-api", CPU_QUEUE.capacity, BatchSaaSConfig.from_env(),
        )
    else:
        batches = BatchManager(DATA / "batch", capacity=CPU_QUEUE.capacity, webhook_timeout=_webhook_timeout())
        cleanup = asyncio.create_task(_expire_batches(batches, stop_cleanup))
    app.state.batches = batches
    stop_loading = threading.Event()
    prefer = app.state.prefer
    model_dir = app.state.model_dir
    with STATE.lock:
        STATE.state, STATE.runtime, STATE.error = "loading", None, None
        STATE.backend, STATE.gpu_name = None, ""
        STATE.stop_loading = stop_loading
        STATE.precision_reload_error = None
    with STATE.japanese_lock:
        STATE.japanese_stop = threading.Event()
        STATE.japanese_runtime = None
        STATE.japanese = _japanese_status()
    threading.Thread(target=_load, args=(prefer, model_dir, stop_loading), daemon=True).start()
    try:
        yield
    finally:
        with STATE.lock:
            stop_loading.set()
            runtime = STATE.runtime
        with STATE.japanese_lock:
            STATE.japanese_stop.set()
            japanese_runtime = STATE.japanese_runtime
            STATE.japanese_runtime = None
        if cleanup is not None:
            stop_cleanup.set()
            await cleanup
        await asyncio.to_thread(batches.close)
        if REDIS_LIMITER is not None:
            await asyncio.to_thread(REDIS_LIMITER.close)
        if runtime is not None:
            await asyncio.to_thread(runtime.close)
        if japanese_runtime is not None:
            await asyncio.to_thread(japanese_runtime.close)


app = FastAPI(title="VieNeu-TTS wrapper", lifespan=lifespan, docs_url=None)
app.state.prefer = "auto"
app.state.model_dir = None
app.state.shutdown = None
app.state.batches = None
app.mount("/static", StaticFiles(directory=STATIC), name="static")
upload_router = APIRouter(route_class=MultipartUploadRoute)
app.add_middleware(
    ServerMiddleware,
    api_key=API_KEY,
    server_mode=MODE == "server",
    queue_limiter=CPU_QUEUE,
    state=STATE,
    key_store=KEY_STORE,
    redis_limiter=REDIS_LIMITER,
)
if MODE == "server":
    app.add_middleware(UsageMiddleware, store=usage_store)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key", "X-Admin-Key", "X-Client-ID"],
    expose_headers=[
        "X-Sample-Rate",
        "X-Channels",
        "X-Sample-Format",
        "X-Inference-Seconds",
        "X-Audio-Duration",
        "Retry-After",
        "X-RateLimit-Remaining",
        "X-RateLimit-Reset",
    ],
)
app.add_middleware(MetricsMiddleware, metrics=METRICS)

VOICE_ERROR_STATUS = {
    VoiceReferenceError: 400,
    PresetVoiceProtected: 403,
    VoiceNotFound: 404,
    VoiceNameTaken: 409,
    VoiceLibraryUnavailable: 503,
}


@app.exception_handler(VoiceLibraryError)
async def voice_library_error(_request, exc: VoiceLibraryError):
    return JSONResponse({"detail": str(exc)}, status_code=VOICE_ERROR_STATUS[type(exc)])


@app.exception_handler(APIKeyStoreUnavailable)
async def api_key_store_error(_request, exc: APIKeyStoreUnavailable):
    return JSONResponse({"detail": str(exc)}, status_code=503)


@app.exception_handler(CharacterQuotaExceeded)
async def character_quota_error(_request, exc: CharacterQuotaExceeded):
    retry_after = max(1, math.ceil(exc.reset_at - time.time()))
    return JSONResponse(
        {"detail": str(exc), "code": "character_quota_exceeded", "period": exc.period},
        status_code=429,
        headers={"Retry-After": str(retry_after)},
    )


AudioFormat = Literal["wav", "mp3", "ogg", "pcm"]
AUDIO_MIME = {**AUDIO_MEDIA_TYPES, "pcm": "audio/pcm"}


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    voice: str | None = None
    lang: Literal["vi", "ja"] | None = None
    speed: float = Field(default=1.0, ge=0.7, le=1.5)
    stream: bool = Field(default=True, description="Only PCM supports live streaming.")
    format: AudioFormat | None = Field(
        default=None, description="Defaults to PCM for streaming and WAV for files. "
        "Selecting wav, mp3 or ogg alone requests a file.",
    )


class JapaneseSpeedStream:
    """Apply playback speed to one Japanese streaming request."""

    def __init__(self, runtime, speed: float):
        self.runtime = runtime
        self.speed = speed

    def iter_audio(self, text, voice, cancel):
        return self.runtime.iter_audio(
            text, voice, cancel, speed=self.speed
        )



class RenameVoiceRequest(BaseModel):
    name: str


def _ready() -> Runtime:
    if STATE.state == "error":
        raise HTTPException(503, f"model failed to load: {STATE.error}")
    if STATE.state != "ready" or STATE.runtime is None:
        raise HTTPException(425, "model still loading")
    return STATE.runtime


def _preferred_voice(runtime: Runtime) -> str:
    configured = read_settings(DATA).default_voice
    for voice in (configured, DEFAULT_VOICE):
        if runtime.resolve_voice(voice) is not None:
            return voice
    voices = runtime.voices()
    return voices[0]["id"] if voices else configured


def _voice_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise HTTPException(400, "empty name")
    if name in {".", ".."} or "/" in name or "\\" in name:
        raise HTTPException(400, "voice name cannot be a path")
    return name


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/docs", include_in_schema=False)
def swagger_docs():
    return FileResponse(STATIC / "docs.html")


@app.get("/docs/oauth2-redirect", include_in_schema=False)
def swagger_oauth2_redirect():
    return get_swagger_ui_oauth2_redirect_html()


def _epoch(value: datetime | None) -> float | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()

class CreateAPIKeyRequest(BaseModel):
    client_id: str = Field(min_length=1, max_length=128)
    plan_id: Literal["free", "pro"] | None = None
    project: str = "default"
    rate_limit_rpm: int | None = Field(default=None, gt=0)
    scopes: list[KeyScope] | None = None
    daily_char_quota: int | None = Field(default=None, ge=0, strict=True)
    monthly_char_quota: int | None = Field(default=None, ge=0, strict=True)


def _issued_key(raw_key: str, record: dict, *, status_code: int) -> JSONResponse:
    return JSONResponse(
        {"api_key": raw_key, **record},
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


if MODE == "server":
    @app.post("/api/admin/keys", status_code=201)
    def create_api_key(body: CreateAPIKeyRequest):
        if body.plan_id is not None and not DATABASE_URL:
            raise HTTPException(400, "plan_id requires PostgreSQL")
        try:
            raw_key, record = KEY_STORE.create_key(**body.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        return _issued_key(raw_key, record, status_code=201)

    @app.get("/api/admin/keys")
    def list_api_keys():
        return {"keys": KEY_STORE.list_keys()}

    @app.post("/api/admin/keys/{client_id:path}/revoke")
    def revoke_api_key(client_id: str):
        record = KEY_STORE.revoke_key(client_id)

        if record is None:
            raise HTTPException(404, "Client not found")

        return record

    @app.post("/api/admin/keys/{client_id:path}/rotate")
    def rotate_api_key(client_id: str):
        try:
            rotated = KEY_STORE.rotate_key(client_id)
        except RevokedAPIKey as exc:
            raise HTTPException(409, str(exc)) from exc
        if rotated is None:
            raise HTTPException(404, "Client not found")
        raw_key, record = rotated
        return _issued_key(raw_key, record, status_code=200)

if MODE == "server":
    @app.get("/api/admin/usage")
    def admin_usage(client_id: str | None = None, start: datetime | None = None,
                    end: datetime | None = None):
        """Filter by [start, end) in ISO 8601 (default UTC). Error rate is a fraction."""
        lower, upper = _epoch(start), _epoch(end)
        if lower is not None and upper is not None and lower >= upper:
            raise HTTPException(400, "start must precede end")
        try:
            return usage_store.summary(client_id, lower, upper)
        except (OSError, sqlite3.Error) as exc:
            raise HTTPException(503, "Usage store unavailable") from exc

    @app.get("/api/metrics")
    def metrics_endpoint(request: Request):
        wants_json = request.query_params.get("format", "").lower() == "json"
        accept = request.headers.get("accept", "")
        wants_json = wants_json or any(
            item.split(";", 1)[0].strip().lower() == "application/json"
            for item in accept.split(",")
        )
        if wants_json:
            return JSONResponse(METRICS.snapshot())
        return Response(
            METRICS.to_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )


@app.get("/api/status")
def status():
    with STATE.lock:
        b, rt = STATE.backend, STATE.runtime
        state, error = STATE.state, STATE.error
        reload_error = STATE.precision_reload_error
    is_gpu = bool(b and b.device == "cuda")
    available = _available_cpu_precisions(app.state.model_dir)
    lock_reason = None
    if is_gpu:
        lock_reason = "Đang chạy GPU (CUDA) nên độ chính xác cố định bf16/fp16."
    elif ENV_PRECISION_LOCKED:
        lock_reason = f"Đang bị cố định bởi biến môi trường VIENEU_PRECISION={ENV_PRECISION}."
    elif len(available) == 1:
        lock_reason = f"Bộ trọng số cục bộ chỉ hỗ trợ {available[0]}."
    elif not available:
        lock_reason = "Thư mục mô hình không có bộ trọng số CPU hoàn chỉnh."

    with STATE.japanese_lock:
        japanese = {**STATE.japanese, "download": STATE.japanese["download"].copy()}
    return {
        "mode": MODE,
        "state": state,
        "engine": b.engine if b else None,
        "device": b.device if b else None,
        "precision": b.precision if b else None,
        "reason": b.reason if b else "starting",
        "gpu": STATE.gpu_name,
        "load_seconds": round(rt.load_seconds, 1) if rt else None,
        "sample_rate": SAMPLE_RATE,
        "voices": len(rt.voices()) if (rt and state == "ready") else 0,
        "error": error,
        "voice_library_error": rt.voice_library_error if rt else None,
        "download": STATE.download,
        "japanese": japanese,
        "env_precision_locked": ENV_PRECISION_LOCKED,
        "env_precision": ENV_PRECISION if ENV_PRECISION_LOCKED else None,
        "available_cpu_precisions": available,
        "precision_locked_reason": lock_reason,
        "precision_reload_error": reload_error,
    }


@app.get("/api/voices")
def voices():
    voices = [dict(voice, lang="vi") for voice in _ready().voices()]
    with STATE.japanese_lock:
        japanese_enabled = STATE.japanese["state"] != "disabled"
    if japanese_enabled:
        voices += [voice.copy() for voice in JAPANESE_VOICES]
    return {"voices": voices}


async def _pcm_stream(session: Stream):
    """Yield PCM frames while the producer thread runs.

    Starlette cancels this generator when the client goes away, and the
    `finally` is what stops the producer — so Stop, a reloaded tab or a dropped
    connection releases the engine lock instead of wedging the next request.
    """
    try:
        while True:
            finished = session.finished
            chunk = session.take()
            if chunk is not None:
                yield pcm16(chunk)
                continue
            if finished:
                if session.error is not None:
                    raise session.error
                return
            await asyncio.sleep(STREAM_POLL_SECONDS)
    finally:
        session.close()


PCM_HEADERS = {
    "X-Sample-Rate": str(SAMPLE_RATE), "X-Channels": "1",
    "X-Sample-Format": "s16le", "Cache-Control": "no-store",
}


class _PcmResponse(StreamingResponse):
    def __init__(self, session: Stream):
        self.session = session
        super().__init__(
            _pcm_stream(session), media_type="audio/pcm",
            headers=PCM_HEADERS,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.session.close()


class _JapanesePcmResponse(_PcmResponse):
    async def stream_response(self, send: Send) -> None:
        # Delay the 200 until the first sentence passes phonemization. Starlette
        # can still cancel the producer if the client leaves during inference.
        chunks = self.body_iterator
        try:
            first = await anext(chunks)
        except JapaneseTextError as exc:
            raise HTTPException(400, str(exc)) from exc

        async def frames():
            yield first
            async for chunk in chunks:
                yield chunk

        self.body_iterator = frames()
        await super().stream_response(send)


def encode_audio(pcm: bytes, format: AudioFormat) -> bytes:
    """Encode mono s16le PCM at SAMPLE_RATE using the shared audio writer."""
    if format == "pcm":
        return pcm
    if format not in AUDIO_MEDIA_TYPES:
        raise ValueError("unsupported audio format")
    buf = io.BytesIO()
    try:
        with open_mono_pcm16_writer(buf, format, SAMPLE_RATE) as write:
            write(pcm)
        return buf.getvalue()
    except (ImportError, OSError, RuntimeError, ValueError):
        if format == "wav":
            raise
        # Older libsndfile builds lack MPEG encoding.
        codec = {"mp3": "libmp3lame", "ogg": "libvorbis"}[format]
        try:
            return subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "s16le",
                 "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
                 "-c:a", codec, "-f", format, "pipe:1"],
                input=pcm, capture_output=True, check=True, timeout=120,
            ).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"Cannot encode {format} with soundfile or ffmpeg") from exc


def _track_text(request: Request | None, chars: int, voice: str | None, lang: str) -> None:
    if request is not None and (usage := getattr(request.state, "usage", None)) is not None:
        usage.text_chars = chars
        usage.voice = voice
        usage.lang = lang


def _reserve_text_quota(request: Request | None) -> None:
    if request is None:
        return
    client = getattr(request.state, "client", None)
    usage = getattr(request.state, "usage", None)
    if client is None or usage is None:
        return
    try:
        usage_store.reserve_quota(client, usage)
    except (OSError, sqlite3.Error) as exc:
        log.exception("Could not check character quota")
        raise HTTPException(503, "Character quota unavailable") from exc


@app.post("/api/speech", response_class=Response, responses={
    200: {"content": {mime: {"schema": {"type": "string", "format": "binary"}}
                      for mime in AUDIO_MIME.values()}},
})
def speech(req: SpeechRequest, request: Request = None):
    text = req.text.strip()
    japanese = req.lang == "ja" or (req.voice or "").startswith("ja:")
    lang = "ja" if japanese else "vi"
    _track_text(request, len(text), req.voice, lang)
    if not text:
        raise HTTPException(400, "empty text")

    if lang == "vi" and req.speed != 1.0:
        raise HTTPException(
            400,
            "Speed adjustment is only supported for Japanese."
        )

    # Preserve legacy PCM streaming when both options are omitted.
    stream = req.stream if "stream" in req.model_fields_set else req.format in (None, "pcm")
    output = req.format or ("pcm" if stream else "wav")
    if stream and output != "pcm":
        raise HTTPException(400, "stream=true requires format=pcm")

    rt = _ready()
    voice = req.voice
    if voice is None:
        voice = "ja:jf_alpha" if japanese else _preferred_voice(rt)
        _track_text(request, len(text), voice, lang)

    if japanese:
        if req.lang == "vi":
            raise HTTPException(400, "voice language conflicts with lang=vi")
        reference = resolve_japanese_voice(voice)
        if reference is None:
            raise HTTPException(400, "unknown Japanese voice")
        if not any(character.isalnum() for character in text):
            raise HTTPException(400, "text has no pronounceable Japanese content")

    _reserve_text_quota(request)
    if japanese:
        runtime = _japanese_runtime()
        if stream:
            # Total duration is unknown before the streaming response sends headers.
            speed_runtime = JapaneseSpeedStream(runtime, req.speed)
            return _JapanesePcmResponse(
                Stream(speed_runtime, text, reference)
            )
        inference_started = time.perf_counter()
        try:
            audio = runtime.synth(text, reference, speed=req.speed)
        except JapaneseTextError as exc:
            raise HTTPException(400, str(exc)) from exc
        inference_seconds = time.perf_counter() - inference_started
    else:
        if stream:
            # Keep true streaming; final inference time and duration are not known yet.
            return _PcmResponse(rt.open_stream(text, voice))
        inference_started = time.perf_counter()
        audio = rt.synth(text, voice)
        inference_seconds = time.perf_counter() - inference_started

    try:
        pcm = pcm16(audio)
        body = encode_audio(pcm, output)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    audio_bytes = len(body) - 44 if output == "wav" else len(pcm)
    headers = {
        **(PCM_HEADERS if output == "pcm" else {}),
        "X-Inference-Seconds": f"{inference_seconds:.6f}",
        "X-Audio-Duration": f"{max(0, audio_bytes) / (SAMPLE_RATE * 2):.6f}",
    }
    return Response(body, media_type=AUDIO_MIME[output], headers=headers)


@upload_router.post("/api/voices", responses={413: {"description": "Audio upload is too large"}})
def clone_voice(name: str = Form(...), audio: UploadFile = File(...)):
    # FastAPI runs sync routes in its threadpool, including the copy and encode.
    rt = _ready()
    name = _voice_name(name)
    if audio.size is not None and audio.size > MAX_VOICE_UPLOAD_BYTES:
        raise HTTPException(413, UPLOAD_TOO_LARGE)
    suffix = Path(audio.filename or "ref.wav").suffix or ".wav"
    with tempfile.TemporaryDirectory(dir=DATA, prefix="voice-upload-") as directory:
        ref = Path(directory) / f"reference{suffix}"
        with ref.open("wb") as file:
            shutil.copyfileobj(audio.file, file)
        rt.add_voice(name, str(ref), VOICES_FILE)
    return {"ok": True, "voices": rt.voices()}


def _batch_manager() -> BatchManager | SaaSBatchManager:
    if app.state.batches is None:
        raise HTTPException(503, "batch worker is unavailable")
    return app.state.batches


def _batch_client_id(request: Request | None) -> str:
    client = getattr(request.state, "client", None) if request is not None else None
    if client is None:
        raise HTTPException(401, "Missing or invalid X-API-Key")
    return client.client_id


def _document(file: UploadFile | None, text: str | None) -> Document:
    if file is not None and file.size is not None and file.size > MAX_DOCUMENT_BYTES:
        raise HTTPException(413, "document upload is too large")
    try:
        return parse_document(file.file if file else None, file.filename if file else None, text)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.exception_handler(BatchError)
@app.exception_handler(StorageUnavailable)
async def batch_error(_request, exc: BatchError | StorageUnavailable):
    codes = {BatchNotFound: 404, BatchConflict: 409, BatchBusy: 429, BatchUnavailable: 503, StorageUnavailable: 503}
    body = {"detail": str(exc)}
    if isinstance(exc, BatchBusy) and exc.code:
        body["code"] = exc.code
    headers = {"Retry-After": "1"} if isinstance(exc, BatchBusy) else None
    return JSONResponse(body, status_code=codes[type(exc)], headers=headers)


@upload_router.post("/api/batch/preview")
def preview_document(file: UploadFile | None = File(None), text: str | None = Form(None)):
    return asdict(_document(file, text))


def _batch_webhook_url(url: AnyHttpUrl | None, secret: str | None) -> str | None:
    if url is None:
        if secret is not None:
            raise HTTPException(400, "webhook_secret requires webhook_url")
        return None

    if url.username is not None or url.password is not None or url.fragment is not None:
        raise HTTPException(400, "webhook_url must not contain credentials or a fragment")
    address = str(url)
    target = urlsplit(address)
    local_desktop = MODE == "desktop" and target.hostname in {"localhost", "127.0.0.1", "::1"}
    if _webhook_origin(url) not in WEBHOOK_ORIGINS and not local_desktop:
        raise HTTPException(400, "webhook_url origin is not allowed by VIENEU_WEBHOOK_ORIGINS")
    return address


@upload_router.post("/api/batch", status_code=202)
def create_batch(
    file: UploadFile | None = File(None),
    text: str | None = Form(None),
    voice: str | None = Form(None),
    output: BatchFormat = Form("wav"),
    request: Request = None,
    audio_format: Annotated[BatchAudioFormat, Form(alias="format")] = "wav",
    webhook_url: Annotated[AnyHttpUrl | None, Form()] = None,
    webhook_secret: Annotated[str | None, Form()] = None,
):
    callback = _batch_webhook_url(webhook_url, webhook_secret)
    runtime = _ready()
    voice = _preferred_voice(runtime) if voice is None else voice.strip()
    japanese = voice.startswith("ja:")
    reference = resolve_japanese_voice(voice) if japanese else runtime.resolve_voice(voice)
    if reference is None:
        raise HTTPException(400, "unknown voice")
    document = _document(file, text)
    chars = sum(len(s.text) for s in document.segments)
    client = getattr(request.state, "client", None) if request is not None else None
    if client is not None and client.max_batch_chars is not None and chars > client.max_batch_chars:
        raise HTTPException(413, "Batch exceeds the plan character limit")
    _track_text(request, chars, voice, "ja" if japanese else "vi")
    _reserve_text_quota(request)

    lease = None
    try:
        batches = app.state.batches
        if isinstance(batches, SaaSBatchManager):
            return batches.start(
                _batch_client_id(request),
                document,
                reference,
                output,
                audio_format=audio_format,
                japanese=japanese,
                webhook_url=callback,
                webhook_secret=webhook_secret,
            )

        if japanese:
            runtime = _japanese_runtime()
        backend = STATE.backend
        if MODE == "server" and backend is not None and backend.device == "cpu":
            lease = CPU_QUEUE.try_acquire()
            if lease is None:
                raise HTTPException(
                    status_code=429,
                    detail="CPU request queue is full",
                    headers={"Retry-After": "1"},
                )
        result = _batch_manager().start(
            runtime,
            document,
            reference,
            output,
            audio_format=audio_format,
            webhook_url=callback,
            webhook_secret=webhook_secret,
            release_cpu_slot=lease.release if lease is not None else None,
        )

        # BatchManager now owns the CPU slot.
        lease = None
        return result

    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    finally:
        if lease is not None:
            lease.release()


app.include_router(upload_router)


@app.get("/api/batch/{job_id}")
def batch_status(job_id: str, request: Request):
    batches = _batch_manager()
    if isinstance(batches, SaaSBatchManager):
        return batches.status(job_id, _batch_client_id(request))
    return batches.status(job_id)


@app.delete("/api/batch/{job_id}", status_code=202)
def cancel_batch(job_id: str, request: Request):
    batches = _batch_manager()
    if isinstance(batches, SaaSBatchManager):
        return batches.cancel(job_id, _batch_client_id(request))
    return batches.cancel(job_id)


class _BatchResult(FileResponse):
    def __init__(self, path: Path, release, name: str):
        self.release = release
        media_type = "application/zip" if path.suffix == ".zip" else AUDIO_MEDIA_TYPES[path.suffix[1:]]
        super().__init__(path, filename=name, media_type=media_type)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


@app.get("/api/batch/{job_id}/result")
def batch_result(job_id: str, request: Request):
    batches = _batch_manager()
    if isinstance(batches, SaaSBatchManager):
        path, release = batches.borrow_result(job_id, _batch_client_id(request))
    else:
        path, release = batches.borrow_result(job_id)
    return _BatchResult(path, release, f"batch-{job_id}{path.suffix}")


@app.get("/api/settings", response_model=Settings)
def get_settings():
    return read_settings(DATA)


@app.put("/api/settings")
def put_settings(settings: Settings):
    with STATE.settings_lock:
        previous = read_settings(DATA)
        with STATE.lock:
            backend, state = STATE.backend, STATE.state
        gpu = bool(backend and backend.device == "cuda")
        reloaded = False
        message = "Đã lưu cấu hình."
        if gpu or ENV_PRECISION_LOCKED:
            # A temporary runtime override must not replace the user's CPU preference.
            settings = settings.model_copy(update={"precision": previous.precision})
            message = (
                "Đã lưu giọng mặc định. Trên GPU, mô hình chạy bf16/fp16."
                if gpu else f"Đã lưu giọng mặc định. VIENEU_PRECISION={ENV_PRECISION} đang cố định precision."
            )
        else:
            available = _available_cpu_precisions(app.state.model_dir)
            if settings.precision not in available:
                raise HTTPException(400, f"Thư mục mô hình chưa có bộ trọng số {settings.precision}.")
            if state == "loading" and settings.precision != previous.precision:
                raise HTTPException(409, "Mô hình đang được nạp. Hãy chờ trước khi đổi precision.")
            reloaded = state == "error" or (
                state == "ready" and backend is not None and settings.precision != backend.precision
            )
        write_settings(DATA, settings)
        if reloaded:
            try:
                _reload_runtime_async(app.state.prefer, app.state.model_dir)
            except RuntimeError as exc:
                write_settings(DATA, previous)
                raise HTTPException(503, "Không khởi động được tiến trình nạp mô hình.") from exc
            message = f"Đã lưu '{settings.precision}' và đang nạp lại mô hình trên CPU…"

    return {
        **settings.model_dump(),
        "reloaded": reloaded,
        "message": message,
    }


@app.post("/api/shutdown", status_code=202)
def shutdown(request: Request, background: BackgroundTasks):
    if MODE != "desktop":
        raise HTTPException(403, "shutdown is only available in desktop mode")
    local = {"localhost", "127.0.0.1", "::1"}
    if request.client is None or request.client.host not in local or request.url.hostname not in local:
        raise HTTPException(403, "shutdown requires a local desktop request")
    if request.headers.get("origin") not in (None, f"{request.url.scheme}://{request.url.netloc}"):
        raise HTTPException(403, "shutdown requires the same origin")
    if app.state.shutdown is None:
        raise HTTPException(503, "desktop launcher is unavailable")
    background.add_task(app.state.shutdown)
    return {"ok": True}


@app.patch("/api/voices/{voice_id:path}")
def rename_voice(voice_id: str, req: RenameVoiceRequest):
    rt = _ready()
    rt.rename_voice(voice_id, _voice_name(req.name), VOICES_FILE)
    return {"ok": True, "voices": rt.voices()}


@app.delete("/api/voices/{voice_id:path}")
def delete_voice(voice_id: str):
    rt = _ready()
    rt.delete_voice(voice_id, VOICES_FILE)
    return {"ok": True, "voices": rt.voices()}


@app.get("/api/health")
def health():
    return {
        "ok": STATE.state == "ready",
        "state": STATE.state,
        "mode": MODE,
    }
