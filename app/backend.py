"""Engine selection + model runtime for the VieNeu-TTS wrapper app.

Two interchangeable engines behind one interface:

  CPU -> ONNX Runtime (torch-free, fp32 by default)
  GPU -> PyTorch + CUDA (bf16 when the card supports it, else fp16)

Selection is automatic, but the caller can force a backend and the app reports
what it actually got (and why) so the UI can show it honestly.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import queue
import shutil
import tempfile
import threading
import time
from contextlib import ExitStack, closing, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from .download import bundle_subdir

# Must happen before vieneu/huggingface_hub touch the cache: on Windows the Hub
# symlinks its blobs, and ONNX Runtime then refuses the model's external-data
# file ("external data path escapes model directory"). Copying instead of
# symlinking makes the documented CPU path work with no patches.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS", "1")

SAMPLE_RATE = 48_000
HF_MODEL_REPOS = (
    "pnnbao-ump/VieNeu-TTS-v3-Turbo",
    "OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano-ONNX",
)

# A stream keeps at most this many chunks buffered ahead of the HTTP consumer
# (~4 s of audio). If nothing reads for STREAM_STALL_SECONDS, the producer gives
# up rather than generating into a queue nobody drains.
STREAM_QUEUE_MAX = 32
STREAM_STALL_SECONDS = 10.0

log = logging.getLogger("vieneu.app")


@dataclass(frozen=True)
class Backend:
    engine: str      # "onnx" | "pytorch"
    device: str      # "cpu" | "cuda"
    precision: str   # "fp32" | "int8" | "bf16/fp16"
    reason: str      # human-readable, shown in the UI


def probe_gpu() -> tuple[bool, bool, str]:
    """(torch_importable, cuda_available, gpu_name). Never raises."""
    try:
        import torch
    except Exception:
        return False, False, ""
    try:
        if torch.cuda.is_available():
            return True, True, torch.cuda.get_device_name(0)
    except Exception:
        pass
    return True, False, ""


def _has_transformers() -> bool:
    return importlib.util.find_spec("transformers") is not None


def detect_backend(prefer: str = "auto", probe=probe_gpu) -> Backend:
    """Pick an engine. `prefer` is "auto" | "cpu" | "gpu"."""
    prefer = (prefer or "auto").lower()
    has_torch, has_cuda, gpu_name = probe()
    has_transformers = _has_transformers()

    if prefer == "cpu":
        return Backend("onnx", "cpu", _onnx_precision(), "CPU requested")

    if has_cuda and has_transformers:
        return Backend("pytorch", "cuda", "bf16/fp16", f"CUDA detected: {gpu_name}")

    if prefer == "gpu":
        if has_cuda and not has_transformers:
            return Backend(
                "onnx",
                "cpu",
                _onnx_precision(),
                "CUDA detected, but 'transformers' is not installed; install transformers==4.57.6 or use --backend cpu",
            )
        # Never silently pretend: run on CPU, but say exactly why.
        return Backend(
            "onnx",
            "cpu",
            _onnx_precision(),
            "GPU requested but no CUDA device is visible"
            + ("" if has_torch else " (torch is not installed)"),
        )

    if has_cuda and not has_transformers:
        return Backend(
            "onnx",
            "cpu",
            _onnx_precision(),
            "CUDA detected, but 'transformers' is not installed; install transformers==4.57.6 or use --backend cpu",
        )

    if not has_torch:
        return Backend("onnx", "cpu", _onnx_precision(), "CPU only: torch not installed")
    return Backend("onnx", "cpu", _onnx_precision(), "CPU only: no CUDA device")


def _onnx_precision() -> str:
    p = os.environ.get("VIENEU_PRECISION", "fp32").strip().lower()
    return p if p in ("fp32", "int8") else "fp32"


def pcm16(audio) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


class VoiceLibraryError(Exception):
    pass


class VoiceNotFound(VoiceLibraryError):
    pass


class PresetVoiceProtected(VoiceLibraryError):
    pass


class VoiceNameTaken(VoiceLibraryError):
    pass


class VoiceReferenceError(VoiceLibraryError):
    pass


class VoiceLibraryUnavailable(VoiceLibraryError):
    pass


def _voice_from_data(entry: object) -> dict:
    if not isinstance(entry, dict) or "speaker_emb" not in entry:
        raise ValueError("expected a voice object with speaker_emb")

    embedding = entry["speaker_emb"]
    # Older releases serialized a missing speaker embedding as a scalar NaN.
    if isinstance(embedding, float) and np.isnan(embedding):
        embedding = None
    if embedding is not None:
        embedding = np.asarray(embedding)
        if embedding.ndim != 1 or not embedding.size or embedding.dtype.kind not in "iuf":
            raise ValueError("speaker_emb must be a non-empty numeric vector")
        with np.errstate(over="ignore"):
            embedding = embedding.astype(np.float32)
        if not np.isfinite(embedding).all():
            raise ValueError("speaker_emb must contain finite values")

    codes = entry.get("codes")
    if codes is not None:
        codes = np.asarray(codes)
        if codes.ndim != 2 or not codes.size or codes.dtype.kind not in "iu":
            raise ValueError("codes must be a non-empty matrix of integers")
        if codes.dtype.kind == "u" and int(codes.max()) > np.iinfo(np.int64).max:
            raise ValueError("codes must be within the int64 range")
        codes = codes.astype(np.int64)
    if embedding is None and codes is None:
        raise ValueError("a voice must contain speaker_emb or codes")
    return {"speaker_emb": embedding, "codes": codes}


class Runtime:
    """Loads the model once and serialises CPU inference.

    The ONNX engine runs one stream at a time; the CUDA scheduler is designed
    for concurrent streams, so the guard is only taken on CPU.
    """

    def __init__(self, backend: Backend, model_dir: Optional[Path] = None):
        self.backend = backend
        self.model_dir = Path(model_dir) if model_dir else None
        self.tts = None
        self.load_seconds: float = 0.0
        self.error: Optional[str] = None
        self.voice_library_error: str | None = None
        self._cpu_lock = threading.Lock()
        self.ja_model_dir: Path | None = None
        self._voice_lock = threading.Lock()
        self._custom_voices: dict[str, dict] = {}

    # ── loading ──────────────────────────────────────────────────────────────
    def load(self) -> None:
        t0 = time.time()
        if self.model_dir:
            _use_local_weights(self.model_dir, self.backend.precision)
        try:
            self._construct()
        except Exception as exc:
            # A cache populated before HF_HUB_DISABLE_SYMLINKS was set still holds
            # symlinks; repair it in place and retry once instead of failing the
            # launch with a cryptic ONNX error.
            if self.model_dir or "External data path" not in str(exc):
                raise
            fixed = _materialize_cache(HF_MODEL_REPOS)
            if not fixed:
                raise
            log.warning("repaired %d symlinked cache files, retrying", fixed)
            self._construct()
        self.load_seconds = time.time() - t0

    def _construct(self) -> None:
        from vieneu import Vieneu

        if self.backend.engine == "pytorch":
            self.tts = Vieneu(backend="pytorch", device="cuda", dtype="auto")
        else:
            kwargs = {"backend": "onnx", "precision": self.backend.precision}
            if self.model_dir:
                # int8 and fp32 graphs live in different folders; the download
                # uses the same mapping, so the two cannot disagree.
                kwargs["onnx_dir"] = str(self.model_dir / bundle_subdir(self.backend.precision))
            self.tts = Vieneu(**kwargs)

    def warmup(self) -> None:
        """Pay the first-inference cost at startup instead of on the first click."""
        try:
            self.synth("Xin chào.", self.voices()[0]["id"])
        except Exception:
            pass  # warmup is best-effort; a real request will surface errors

    def close(self) -> None:
        if self.tts is not None:
            try:
                self.tts.close()
            except Exception:
                pass

    # ── queries ──────────────────────────────────────────────────────────────
    def voices(self) -> list[dict]:
        if self.tts is None:
            return []
        return [
            {"id": vid, "label": label, "is_custom": False}
            for label, vid in self.tts.list_preset_voices()
        ] + [
            {"id": name, "label": name, "is_custom": True}
            for name in self._custom_voices
        ]

    # ── synthesis ────────────────────────────────────────────────────────────
    def _guard(self):
        return nullcontext() if self.backend.device == "cuda" else self._cpu_lock

    def synth_japanese(self, text: str, voice: str, model_dir: Path):
        from .ja_backend import JapaneseRuntime

        with self._cpu_lock:
            if getattr(self, "_ja_runtime", None) is None:
                self._ja_runtime = JapaneseRuntime(model_dir)
            return self._ja_runtime.synth(text, voice)

    def open_stream(self, text: str, voice: str, **kwargs) -> "Stream":
        """Start synthesis on its own thread; read chunks with `Stream.take`."""
        return Stream(self, text, self._custom_voices.get(voice, voice), **kwargs)

    def resolve_voice(self, voice: str) -> str | dict | None:
        reference = self._custom_voices.get(voice)
        if reference is not None:
            return reference
        return self.tts.resolve_voice_name(voice)

    def iter_audio(self, text: str, voice: str | dict, cancel: threading.Event):
        """Iterate in a worker. The iterator must be closed in that same worker."""
        is_japanese = voice == "ja:jf_alpha"
        guard = self._cpu_lock if is_japanese else self._guard()
        with ExitStack() as stack:
            if guard is self._cpu_lock:
                while not cancel.is_set():
                    if guard.acquire(timeout=0.05):
                        stack.callback(guard.release)
                        break
                else:
                    return
            else:
                stack.enter_context(guard)

            if cancel.is_set():
                return
            if is_japanese:
                from .ja_backend import JapaneseRuntime

                if self.ja_model_dir is None:
                    raise RuntimeError("Japanese model directory is not configured")
                if getattr(self, "_ja_runtime", None) is None:
                    self._ja_runtime = JapaneseRuntime(self.ja_model_dir)
                chunks = iter(self._ja_runtime.iter_audio(text, voice))
            else:
                chunks = iter(self.tts.infer_stream(text, voice=voice))
            if close := getattr(chunks, "close", None):
                stack.callback(close)
            while not cancel.is_set():
                try:
                    chunk = next(chunks)
                except StopIteration:
                    return
                if not cancel.is_set():
                    yield chunk

    def synth(self, text: str, voice: str):
        reference = self._custom_voices.get(voice, voice)
        with self._guard():
            return self.tts.infer(text, voice=reference)

    # ── voice library ────────────────────────────────────────────────────────
    def load_voices(self, voices_file: Path) -> None:
        """Restore custom voices from this app's library or a legacy SDK export."""
        with self._voice_lock:
            voices = {}
            error = None
            try:
                with voices_file.open(encoding="utf-8") as file:
                    library = json.load(file)
                saved = library.get("presets") if isinstance(library, dict) else None
                if not isinstance(saved, dict):
                    raise ValueError("expected a presets object")
                voices = {
                    name: _voice_from_data(entry)
                    for name, entry in saved.items()
                    if self.tts.resolve_voice_name(name) is None
                }
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
                error = f"could not load {voices_file.name}; restore a valid copy and restart"
                log.warning("Could not load voice library %s: %s", voices_file, exc)
            self._custom_voices = voices
            self.voice_library_error = error

    def _save_voices(self, voices_file: Path, voices: dict[str, dict]) -> None:
        # Publish the new library only after the replacement succeeds. Readers on
        # the status and synthesis paths can keep using the previous snapshot.
        saved = {
            name: {
                "speaker_emb": (
                    entry["speaker_emb"].tolist() if entry["speaker_emb"] is not None else None
                ),
                "codes": entry["codes"].tolist() if entry["codes"] is not None else None,
            }
            for name, entry in voices.items()
        }
        with tempfile.TemporaryDirectory(dir=voices_file.parent, prefix="voice-library-") as directory:
            temporary = Path(directory) / voices_file.name
            with temporary.open("w", encoding="utf-8") as file:
                json.dump({"presets": saved}, file, ensure_ascii=False, allow_nan=False)
            temporary.replace(voices_file)
            self._custom_voices = voices

    def _check_new_voice_name(self, name: str) -> None:
        if name in self._custom_voices or self.tts.resolve_voice_name(name) is not None:
            raise VoiceNameTaken("voice name already exists")

    def _check_custom_voice(self, voice_id: str) -> None:
        if self.tts.resolve_voice_name(voice_id) is not None:
            raise PresetVoiceProtected("preset voices cannot be changed")
        if voice_id not in self._custom_voices:
            raise VoiceNotFound("voice not found")

    def _require_voice_library(self) -> None:
        if self.voice_library_error is not None:
            raise VoiceLibraryUnavailable(self.voice_library_error)

    def add_voice(self, name: str, ref_audio: str, voices_file: Path) -> None:
        with self._voice_lock:
            self._require_voice_library()
            self._check_new_voice_name(name)
            try:
                with self._guard():
                    embedding, codes = self.tts.encode_reference(ref_audio)
                reference = _voice_from_data({"speaker_emb": embedding, "codes": codes})
            except Exception as exc:
                raise VoiceReferenceError(f"could not clone voice: {exc}") from exc
            self._save_voices(voices_file, {**self._custom_voices, name: reference})

    def rename_voice(self, voice_id: str, name: str, voices_file: Path) -> None:
        with self._voice_lock:
            self._require_voice_library()
            self._check_custom_voice(voice_id)
            if name == voice_id:
                return
            self._check_new_voice_name(name)
            voices = {
                name if key == voice_id else key: entry
                for key, entry in self._custom_voices.items()
            }
            self._save_voices(voices_file, voices)

    def delete_voice(self, voice_id: str, voices_file: Path) -> None:
        with self._voice_lock:
            self._require_voice_library()
            self._check_custom_voice(voice_id)
            voices = self._custom_voices.copy()
            del voices[voice_id]
            self._save_voices(voices_file, voices)


class Stream:
    """One synthesis run, produced by a thread that owns the engine.

    The CPU engine is single-tenant, so the lock has to be held for the whole
    generation. Holding it *inside* a generator that the HTTP layer iterates
    leaks it the moment the consumer disappears — the Stop button, a reloaded
    tab and a dropped connection all abandon the generator at a `yield`, which
    stays suspended with the lock taken and makes every later request wait
    forever. Here the lock can only ever be held by a thread that is guaranteed
    to exit, and the consumer merely reads finished chunks.

    `close()` is non-blocking because it is called from the event loop; the
    producer notices within one chunk of the engine's `yield`.
    """

    def __init__(
        self,
        runtime: Runtime,
        text: str,
        voice: str | dict,
        *,
        queue_max: int = STREAM_QUEUE_MAX,
        stall_seconds: float = STREAM_STALL_SECONDS,
    ):
        self.error: Optional[Exception] = None
        self._runtime = runtime
        self._text = text
        self._voice = voice
        self._queue: queue.Queue = queue.Queue(maxsize=queue_max)
        self._cancel = threading.Event()
        self._finished = threading.Event()
        self._stall_seconds = stall_seconds
        self._thread = threading.Thread(target=self._produce, name="tts-stream", daemon=True)
        self._thread.start()

    # ── consumer side (event loop) ───────────────────────────────────────────
    @property
    def finished(self) -> bool:
        return self._finished.is_set()

    def take(self):
        """Next PCM chunk, or None while the producer has not queued one yet."""
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return None

    def close(self) -> None:
        """Ask the producer to stop. Never blocks, never raises."""
        self._cancel.set()

    def wait(self, timeout: float) -> bool:
        """Block until the producer exits. For shutdown and tests only."""
        return self._finished.wait(timeout)

    # ── producer side (worker thread) ────────────────────────────────────────
    def _produce(self) -> None:
        try:
            with closing(self._runtime.iter_audio(self._text, self._voice, self._cancel)) as chunks:
                for chunk in chunks:
                    if not self._enqueue(chunk):
                        if not self._cancel.is_set():
                            log.info("stream abandoned by consumer after %.0fs", self._stall_seconds)
                        return
        except Exception as exc:
            self.error = exc
            log.exception("stream failed")
        finally:
            self._finished.set()

    def _enqueue(self, chunk) -> bool:
        deadline = time.monotonic() + self._stall_seconds
        while not self._cancel.is_set():
            try:
                self._queue.put(chunk, timeout=0.2)
                return True
            except queue.Full:
                if time.monotonic() > deadline:
                    return False
        return False


def _use_local_weights(model_dir: Path, precision: str = "fp32") -> None:
    """Serve ONNX graphs from real files on disk instead of the HF cache.

    `onnx_dir` covers the backbone; the codec directory is not exposed by
    V3TurboVieNeuTTS, so the engine's artifact fetcher is pointed at the local
    copy as well. Without this, an offline install still hits the Hub.

    The graph folder depends on the precision (`onnx_update` / `onnx_int8`) and
    must match where the download put the files, hence `bundle_subdir`.
    """
    from vieneu._v3_turbo_engine import onnx_runtime_lite as orl

    codec_dir = model_dir / "codec"
    graph_dir = model_dir / bundle_subdir(precision)
    if not graph_dir.is_dir():
        raise FileNotFoundError(f"missing ONNX graphs for {precision}: {graph_dir}")

    orl.OnnxV3LiteEngine._fetch = staticmethod(
        lambda repo, files, sub: codec_dir if repo == orl._CODEC_REPO else model_dir / sub
    )

    # Cloning needs the speaker encoder + denoiser from the repo root; without
    # this an offline install still tries the Hub for them.
    local_root = {
        name: str(model_dir / name)
        for name in ("speaker_encoder.onnx", "denoiser.onnx")
        if (model_dir / name).is_file()
    }
    if local_root:
        original = orl.OnnxV3LiteEngine._resolve_root_file

        def _resolve(self, filename):
            return local_root.get(filename) or original(self, filename)

        orl.OnnxV3LiteEngine._resolve_root_file = _resolve


def _materialize_cache(repo_ids) -> int:
    """Replace Hub symlinks with real files, in place, offline.

    ONNX Runtime resolves symlinks before validating that a model's external
    data sits next to the graph, so a symlinked cache is unusable no matter
    what the loader does. Copying the blob over the link is exactly what the
    Hub itself does when symlinks are unavailable.
    """
    from huggingface_hub.constants import HF_HUB_CACHE

    replaced = 0
    for repo_id in repo_ids:
        base = Path(HF_HUB_CACHE) / f"models--{repo_id.replace('/', '--')}" / "snapshots"
        if not base.is_dir():
            continue
        for link in base.rglob("*"):
            if not link.is_symlink():
                continue
            try:
                target = link.resolve(strict=True)
                tmp = link.with_name(link.name + ".deref")
                shutil.copyfile(target, tmp)
                link.unlink()
                tmp.replace(link)
                replaced += 1
            except OSError as exc:  # locked or vanished: leave it, report the rest
                log.warning("could not materialize %s: %s", link, exc)
    return replaced