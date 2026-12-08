"""Lazy Japanese Kokoro ONNX engine.

Model and voice binaries are downloaded into the user's DATA directory on the
first Japanese request; they are never stored in the Git repository.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from _thread import LockType
from importlib.util import find_spec
from pathlib import Path
from typing import Callable

import numpy as np
import requests

from .backend import SAMPLE_RATE

log = logging.getLogger("vieneu.app.japanese")

KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
CONFIG_URL = "https://huggingface.co/hexgrad/Kokoro-82M/raw/main/config.json"
FILES = {
    "kokoro-v1.0.onnx": (
        f"{KOKORO_RELEASE}/kokoro-v1.0.onnx",
        "beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a",
    ),
    "voices-v1.0.bin": (
        f"{KOKORO_RELEASE}/voices-v1.0.bin",
        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
    ),
}
JAPANESE_VOICES = (
    {"id": "ja:jf_alpha", "label": "日本語 · Alpha (女性)", "is_custom": False, "lang": "ja"},
    {"id": "ja:jm_kumo", "label": "日本語 · Kumo (男性)", "is_custom": False, "lang": "ja"},
)
VOICE_IDS = {voice["id"].split(":", 1)[1] for voice in JAPANESE_VOICES}
SETUP_HINT = (
    "Japanese voices are unavailable in this installation. Update the source "
    "installation with python -m pip install -r requirements.txt and restart the app."
)


def japanese_installed() -> bool:
    return all(find_spec(package) is not None for package in (
        "kokoro_onnx", "misaki", "fugashi", "jaconv", "mojimoji", "unidic_lite",
    ))


def resolve_japanese_voice(voice: str) -> str | None:
    prefix, _, name = voice.partition(":")
    return name if prefix == "ja" and name in VOICE_IDS else None


class JapaneseTextError(ValueError):
    pass


def _japanese_g2p():
    from fugashi import Tagger
    from misaki.cutlet import Cutlet, HEPBURN
    from unidic_lite import DICDIR

    dictionary = Path(DICDIR)
    config = (dictionary / "mecabrc").as_posix()

    class BundledCutlet(Cutlet):
        def __init__(self):
            # Select the installed dictionary explicitly. Fugashi otherwise
            # prefers UniDic, even if its separate download was never completed.
            self.tagger = Tagger(f'-r "{config}" -d "{dictionary.as_posix()}"')
            self.table = dict(HEPBURN)
            self.exceptions = {}

    return BundledCutlet()


def _download_verified(url: str, path: Path, expected_sha256: str | None, progress: Callable | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    digest = hashlib.sha256()
    try:
        with requests.get(url, stream=True, timeout=(20, 120)) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))
            done = 0
            with temporary.open("wb") as output:
                for block in response.iter_content(chunk_size=1024 * 1024):
                    if not block:
                        continue
                    output.write(block)
                    digest.update(block)
                    done += len(block)
                    if progress:
                        progress(done, total)
        if expected_sha256 and digest.hexdigest() != expected_sha256:
            raise ValueError(f"SHA-256 check failed for {path.name}")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class JapaneseRuntime:
    """CPU-only Kokoro runtime implementing the batch and stream interfaces."""

    backend_name = "kokoro-onnx"
    device = "cpu"

    def __init__(
        self, directory: Path, *, cpu_lock: LockType,
        progress: Callable | None = None,
    ):
        self.directory = Path(directory)
        self.progress = progress
        self.engine = None
        self.g2p = None
        self.load_seconds = 0.0
        self._cpu_lock = cpu_lock

    def load(self) -> None:
        started = time.monotonic()
        try:
            from kokoro_onnx import Kokoro

            g2p = _japanese_g2p()
        except ImportError as exc:
            raise RuntimeError(SETUP_HINT) from exc

        for filename, (url, sha256) in FILES.items():
            path = self.directory / filename
            if path.exists() and _sha256(path) == sha256:
                continue
            path.unlink(missing_ok=True)
            _download_verified(url, path, sha256, self.progress)

        config_path = self.directory / "config.json"
        if not config_path.is_file():
            _download_verified(CONFIG_URL, config_path, None, self.progress)
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(config, dict) or "vocab" not in config:
                raise ValueError("Kokoro config is missing its vocabulary")
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Could not read Kokoro config.json") from exc

        with self._cpu_lock:
            self.engine = Kokoro(
                str(self.directory / "kokoro-v1.0.onnx"),
                str(self.directory / "voices-v1.0.bin"),
                vocab_config=str(config_path),
            )
            self.g2p = g2p
        self.load_seconds = time.monotonic() - started
        log.info("Japanese Kokoro runtime ready in %.1fs", self.load_seconds)

    def voices(self) -> list[dict]:
        return [voice.copy() for voice in JAPANESE_VOICES]

    def resolve_voice(self, voice: str) -> str | None:
        return resolve_japanese_voice(voice)

    def close(self) -> None:
        with self._cpu_lock:
            voices = getattr(self.engine, "voices", None)
            close = getattr(voices, "close", None)
            if close:
                close()
            self.engine = None
            self.g2p = None

    def _generate(self, text: str, voice: str) -> np.ndarray:
        phonemes, _ = self.g2p(text)
        if not any(symbol.isalpha() for symbol in phonemes):
            raise JapaneseTextError("text has no pronounceable Japanese content")
        samples, sample_rate = self.engine.create(
            phonemes, voice=voice, speed=1.0, is_phonemes=True
        )
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if not samples.size:
            raise ValueError("Kokoro returned empty audio")
        if sample_rate != SAMPLE_RATE:
            # Kokoro v1.0 emits 24 kHz; linearly interpolate to the app's
            # stable 48 kHz PCM contract without adding another DSP dependency.
            output_size = round(samples.size * SAMPLE_RATE / sample_rate)
            x = np.arange(samples.size, dtype=np.float64)
            samples = np.interp(
                np.linspace(0, samples.size - 1, output_size), x, samples
            ).astype(np.float32)
        return np.clip(samples, -1.0, 1.0)

    def synth(self, text: str, voice: str) -> np.ndarray:
        with self._cpu_lock:
            return self._generate(text, voice)

    def iter_audio(self, text: str, voice: str, cancel: threading.Event):
        """Generate away from the event loop and yield bounded PCM chunks."""
        while not cancel.is_set():
            if self._cpu_lock.acquire(timeout=0.05):
                break
        else:
            return

        try:
            if cancel.is_set():
                return
            samples = self._generate(text, voice)
        finally:
            self._cpu_lock.release()

        # Kokoro has generated the entire utterance; delivery can proceed
        # without holding the shared inference lock.
        for start in range(0, len(samples), 4800):
            if cancel.is_set():
                return
            yield samples[start:start + 4800]
