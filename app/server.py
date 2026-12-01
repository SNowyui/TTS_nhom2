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
import os
import shutil
import sys
import tempfile
import threading
import wave
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import APIRouter, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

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
)
from .download import ensure_models

log = logging.getLogger("vieneu.app")
STATIC = Path(__file__).parent / "static"

# How often the streaming endpoint checks whether the producer has a new chunk.
# Chunks are ~100 ms of audio, so this only adds a few ms of wake-up latency.
STREAM_POLL_SECONDS = 0.015
MAX_VOICE_UPLOAD_BYTES = 10 * 1024 * 1024
VOICE_MULTIPART_OVERHEAD_BYTES = 64 * 1024
UPLOAD_TOO_LARGE = "audio upload is too large"


class VoiceUploadRoute(APIRoute):
    """Bound the multipart stream before FastAPI parses or spools it."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def limited_handler(request: Request) -> Response:
            max_body_bytes = MAX_VOICE_UPLOAD_BYTES + VOICE_MULTIPART_OVERHEAD_BYTES
            try:
                content_length = int(request.headers.get("content-length", "0"))
            except ValueError as exc:
                raise HTTPException(400, "invalid Content-Length") from exc
            if content_length > max_body_bytes:
                raise HTTPException(413, UPLOAD_TOO_LARGE)

            received = 0

            async def receive():
                nonlocal received
                message = await request.receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > max_body_bytes:
                        # Let the multipart parser close any temporary uploads.
                        raise MultiPartException(UPLOAD_TOO_LARGE)
                return message

            try:
                return await handle(Request(request.scope, receive))
            except StarletteHTTPException as exc:
                if received > max_body_bytes:
                    raise HTTPException(413, UPLOAD_TOO_LARGE) from exc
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
CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("VIENEU_CORS_ORIGINS", "").split(",")
    if origin.strip()
]


def _cpu_queue_size() -> int:
    value = os.environ.get("VIENEU_CPU_QUEUE_SIZE", "4")
    try:
        size = int(value)
    except ValueError as exc:
        raise ValueError("VIENEU_CPU_QUEUE_SIZE must be a non-negative integer") from exc
    if size < 0:
        raise ValueError("VIENEU_CPU_QUEUE_SIZE must be a non-negative integer")
    return size


DATA = _user_data_dir()
VOICES_FILE = DATA / "user_voices.json"


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state = "loading"          # loading | ready | error
        self.backend: Backend | None = None
        self.runtime: Runtime | None = None
        self.error: str | None = None
        self.gpu_name = ""
        self.download = {"active": False, "done": 0, "total": 0, "file": "", "error": None}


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
        return _QueueLease(self)

    def _release(self) -> None:
        with self._lock:
            self._admitted -= 1


class ServerMiddleware:
    """Apply optional API-key auth and bound expensive CPU requests."""

    _CPU_REQUESTS = {("/api/speech", "POST"), ("/api/voices", "POST")}

    def __init__(
        self,
        app: ASGIApp,
        *,
        api_key: str,
        server_mode: bool,
        queue_limiter: CpuQueueLimiter,
        state: State,
    ) -> None:
        self.app = app
        self.api_key = api_key.encode("utf-8")
        self.server_mode = server_mode
        self.queue_limiter = queue_limiter
        self.state = state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.server_mode:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "")
        if (
            self.api_key
            and path.startswith("/api/")
            and path != "/api/health"
            and method != "OPTIONS"
        ):
            supplied = dict(scope.get("headers", [])).get(b"x-api-key", b"")
            if not hmac.compare_digest(supplied, self.api_key):
                response = JSONResponse(
                    {"detail": "Missing or invalid X-API-Key"},
                    status_code=401,
                    headers={"WWW-Authenticate": "ApiKey"},
                )
                await response(scope, receive, send)
                return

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


def _load(prefer: str, model_dir: Path | None) -> None:
    try:
        backend = detect_backend(prefer)
        if backend.device == "cuda":
            from .backend import probe_gpu
            STATE.gpu_name = probe_gpu()[2]

        # Lite build: no weights shipped, fetch them on first launch (resumable,
        # with progress the UI can render instead of a silent hang).
        if model_dir is None and getattr(sys, "frozen", False):
            model_dir = ensure_models(DATA / "models" / "bundle", backend.precision, _set_download)

        runtime = Runtime(backend, model_dir)
        STATE.backend = backend
        with STATE.lock:
            STATE.runtime = runtime
        runtime.load()
        runtime.load_voices(VOICES_FILE)
        runtime.warmup()
        with STATE.lock:
            STATE.state = "ready"
        log.info("model ready: %s/%s in %.1fs", backend.engine, backend.device, runtime.load_seconds)
    except Exception as exc:  # surface the real reason in the UI, don't swallow it
        log.exception("model load failed")
        with STATE.lock:
            STATE.state = "error"
            STATE.error = f"{type(exc).__name__}: {exc}"


@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA.mkdir(parents=True, exist_ok=True)
    prefer = app.state.prefer
    model_dir = app.state.model_dir
    threading.Thread(target=_load, args=(prefer, model_dir), daemon=True).start()
    yield
    if STATE.runtime:
        STATE.runtime.close()


app = FastAPI(title="VieNeu-TTS wrapper", lifespan=lifespan)
app.state.prefer = "auto"
app.state.model_dir = None
app.mount("/static", StaticFiles(directory=STATIC), name="static")
voice_upload_router = APIRouter(route_class=VoiceUploadRoute)
app.add_middleware(
    ServerMiddleware,
    api_key=API_KEY,
    server_mode=MODE == "server",
    queue_limiter=CPU_QUEUE,
    state=STATE,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key"],
    expose_headers=["X-Sample-Rate", "X-Channels", "X-Sample-Format"],
)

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


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    voice: str = "Minh Quân"
    stream: bool = True


class RenameVoiceRequest(BaseModel):
    name: str


def _ready() -> Runtime:
    if STATE.state == "error":
        raise HTTPException(503, f"model failed to load: {STATE.error}")
    if STATE.state != "ready" or STATE.runtime is None:
        raise HTTPException(425, "model still loading")
    return STATE.runtime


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


@app.get("/api/status")
def status():
    b = STATE.backend
    rt = STATE.runtime
    return {
        "mode": MODE,
        "state": STATE.state,
        "engine": b.engine if b else None,
        "device": b.device if b else None,
        "precision": b.precision if b else None,
        "reason": b.reason if b else "starting",
        "gpu": STATE.gpu_name,
        "load_seconds": round(rt.load_seconds, 1) if rt else None,
        "sample_rate": SAMPLE_RATE,
        "voices": len(rt.voices()) if (rt and STATE.state == "ready") else 0,
        "error": STATE.error,
        "voice_library_error": rt.voice_library_error if rt else None,
        "download": STATE.download,
    }


@app.get("/api/voices")
def voices():
    return {"voices": _ready().voices()}


async def _pcm_stream(session: Stream):
    """Yield PCM frames while the producer thread runs.

    Starlette cancels this generator when the client goes away, and the
    `finally` is what stops the producer — so Stop, a reloaded tab or a dropped
    connection releases the engine lock instead of wedging the next request.
    """
    try:
        while True:
            chunk = session.take()
            if chunk is not None:
                yield (np.clip(chunk, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                continue
            if session.finished:
                if session.error is not None:
                    raise session.error
                return
            await asyncio.sleep(STREAM_POLL_SECONDS)
    finally:
        session.close()


@app.post("/api/speech")
def speech(req: SpeechRequest):
    rt = _ready()
    text, voice = req.text.strip(), req.voice
    if not text:
        raise HTTPException(400, "empty text")

    if req.stream:
        return StreamingResponse(
            _pcm_stream(rt.open_stream(text, voice)),
            media_type="audio/pcm",
            headers={
                "X-Sample-Rate": str(SAMPLE_RATE),
                "X-Channels": "1",
                "X-Sample-Format": "s16le",
                "Cache-Control": "no-store",
            },
        )

    audio = rt.synth(text, voice)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes((np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())
    return Response(buf.getvalue(), media_type="audio/wav")


@voice_upload_router.post("/api/voices", responses={413: {"description": "Audio upload is too large"}})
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


app.include_router(voice_upload_router)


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
    return {"ok": STATE.state == "ready", "state": STATE.state}
from pathlib import Path
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")