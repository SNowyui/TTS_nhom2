"""HTTP surface for the wrapper app.

Kept deliberately small: a status endpoint the UI polls while the model loads,
a voice list, a PCM streaming endpoint, and voice-cloning upload. Any desktop
shell (Tauri, Electron, pywebview) can host this process and point at it.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
import tempfile
import threading
import time
import wave
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .backend import SAMPLE_RATE, Backend, Runtime, Stream, detect_backend
from .download import ensure_models

log = logging.getLogger("vieneu.app")
STATIC = Path(__file__).parent / "static"

# How often the streaming endpoint checks whether the producer has a new chunk.
# Chunks are ~100 ms of audio, so this only adds a few ms of wake-up latency.
STREAM_POLL_SECONDS = 0.015


def _user_data_dir() -> Path:
    """Writable state. Inside an installed app the bundle is read-only, so the
    cloned-voice library has to live under the user's profile."""
    if getattr(sys, "frozen", False):
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VieNeuTTS"
    return Path(__file__).resolve().parents[1] / "data"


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
        STATE.runtime.warmup()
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


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    voice: str = "Minh Quân"
    stream: bool = True


def _ready() -> Runtime:
    if STATE.state == "error":
        raise HTTPException(503, f"model failed to load: {STATE.error}")
    if STATE.state != "ready" or STATE.runtime is None:
        raise HTTPException(425, "model still loading")
    return STATE.runtime


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
def status():
    b = STATE.backend
    rt = STATE.runtime
    return {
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


@app.post("/api/voices")
async def clone_voice(name: str = Form(...), audio: UploadFile = File(...)):
    rt = _ready()
    name = name.strip()
    if not name:
        raise HTTPException(400, "empty name")
    suffix = Path(audio.filename or "ref.wav").suffix or ".wav"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await audio.read())
        ref = tmp.name
    try:
        # Cloning runs the engine (denoise + speaker encoder + codes): ~20 s the
        # first time. Off the event loop, or every other request — including the
        # UI's own /api/status poll — stalls for that whole time.
        await run_in_threadpool(rt.add_voice, name, ref, VOICES_FILE)
    except Exception as exc:
        raise HTTPException(400, f"could not clone voice: {exc}") from exc
    finally:
        Path(ref).unlink(missing_ok=True)
    return {"ok": True, "voices": rt.voices()}


@app.get("/api/health")
def health():
    return {"ok": STATE.state == "ready", "state": STATE.state}
from pathlib import Path
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")