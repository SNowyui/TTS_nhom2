"""Lazy Japanese Kokoro ONNX engine.

Model and voice binaries are downloaded into the user's DATA directory on the
first Japanese request; they are never stored in the Git repository.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from _thread import LockType
from importlib.util import find_spec
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable

import numpy as np
import requests

from .backend import SAMPLE_RATE
from .text_proc import JAPANESE_TEXT, split_sentences

try:
    import soxr
except (ImportError, OSError):
    soxr = None

log = logging.getLogger("vieneu.app.japanese")

KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
FILES = {
    "config.json": (
        "https://huggingface.co/hexgrad/Kokoro-82M/raw/f3ff3571791e39611d31c381e3a41a3af07b4987/config.json",
        "5abb01e2403b072bf03d04fde160443e209d7a0dad49a423be15196b9b43c17f",
    ),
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
    {"id": "ja:jf_gongitsune", "label": "日本語 · Gongitsune (女性)", "is_custom": False, "lang": "ja"},
    {"id": "ja:jf_nezumi", "label": "日本語 · Nezumi (女性)", "is_custom": False, "lang": "ja"},
    {"id": "ja:jf_tebukuro", "label": "日本語 · Tebukuro (女性)", "is_custom": False, "lang": "ja"},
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


# Japanese writing can omit the space after ASCII punctuation. Restrict the
# extra period rule to Japanese text so decimals and Latin abbreviations survive.
_ASCII_END = re.compile(
    rf'(?:[!?]+|(?<={JAPANESE_TEXT.pattern})\.(?!\.))[」』）】〕〉》”’")]*'
)


def _stream_sentences(text: str):
    # Preserve line breaks before the shared normalizer collapses whitespace.
    for line in text.splitlines():
        for sentence in split_sentences(line):
            start = 0
            for match in _ASCII_END.finditer(sentence):
                yield sentence[start:match.end()].strip()
                start = match.end()
            if start < len(sentence):
                yield sentence[start:].strip()


def japanese_tagger():
    from fugashi import Tagger
    from unidic_lite import DICDIR

    dictionary = Path(DICDIR)
    config = (dictionary / "mecabrc").as_posix()
    return Tagger(f'-r "{config}" -d "{dictionary.as_posix()}"')


def _japanese_g2p():
    from misaki.cutlet import Cutlet, HEPBURN

    class BundledCutlet(Cutlet):
        def __init__(self):
            # Select the installed dictionary explicitly. Fugashi otherwise
            # prefers UniDic, even if its separate download was never completed.
            self.tagger = japanese_tagger()
            self.table = dict(HEPBURN)
            self.exceptions = {}

    return BundledCutlet()


def _download_verified(url: str, path: Path, expected_sha256: str, progress: Callable | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    output = NamedTemporaryFile(dir=path.parent, prefix=f"{path.name}.", suffix=".part", delete=False)
    temporary = Path(output.name)
    try:
        with output, requests.get(url, stream=True, timeout=(20, 120)) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))
            done = 0
            for block in response.iter_content(chunk_size=1024 * 1024):
                if not block:
                    continue
                output.write(block)
                digest.update(block)
                done += len(block)
                if progress:
                    progress(done, total)
        if digest.hexdigest() != expected_sha256:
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
        stop: threading.Event | None = None,
    ):
        self.directory = Path(directory)
        self.progress = progress
        self._stop = stop
        self.engine = None
        self.g2p = None
        self.load_seconds = 0.0
        self._cpu_lock = cpu_lock

    def _check_stop(self) -> None:
        if self._stop is not None and self._stop.is_set():
            raise InterruptedError("Japanese model loading stopped")

    def _progress(self, done: int, total: int) -> None:
        self._check_stop()
        if self.progress:
            self.progress(done, total)

    def load(self) -> None:
        started = time.monotonic()
        try:
            from kokoro_onnx import Kokoro

            g2p = _japanese_g2p()
        except ImportError as exc:
            raise RuntimeError(SETUP_HINT) from exc

        for filename, (url, sha256) in FILES.items():
            self._check_stop()
            path = self.directory / filename
            if path.exists() and _sha256(path) == sha256:
                continue
            _download_verified(url, path, sha256, self._progress)

        config_path = self.directory / "config.json"
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(config, dict) or "vocab" not in config:
                raise ValueError("Kokoro config is missing its vocabulary")
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Could not read Kokoro config.json") from exc

        with self._cpu_lock:
            self._check_stop()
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

    def _generate(self, text: str, voice: str, speed: float = 1.0) -> np.ndarray:
        phonemes, _ = self.g2p(text)
        if not any(symbol.isalpha() for symbol in phonemes):
            raise JapaneseTextError("text has no pronounceable Japanese content")
        samples, sample_rate = self.engine.create(
            phonemes, voice=voice, speed=speed, is_phonemes=True
        )
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if not samples.size:
            raise ValueError("Kokoro returned empty audio")
        if sample_rate != SAMPLE_RATE:
            if soxr is not None:
                samples = soxr.resample(samples, sample_rate, SAMPLE_RATE, quality="HQ")
            else:
                output_size = round(samples.size * SAMPLE_RATE / sample_rate)
                x = np.arange(samples.size, dtype=np.float64)
                samples = np.interp(
                    np.linspace(0, samples.size - 1, output_size), x, samples
                ).astype(np.float32)
        return np.clip(samples, -1.0, 1.0)

    def synth(self, text: str, voice: str, speed: float = 1.0) -> np.ndarray:
        with self._cpu_lock:
            return self._generate(text, voice, speed=speed)

    def iter_audio(self, text: str, voice: str, cancel: threading.Event, speed: float = 1.0):
        """Render one sentence at a time, releasing the CPU before every yield."""
        generated = False
        for sentence in _stream_sentences(text):
            if cancel.is_set():
                return
            if not any(char.isalnum() for char in sentence):
                continue
            while not self._cpu_lock.acquire(timeout=0.05):
                if cancel.is_set():
                    return
            try:
                if cancel.is_set():
                    return
                samples = self._generate(sentence, voice, speed=speed)
            finally:
                self._cpu_lock.release()

            generated = True
            for start in range(0, len(samples), 4800):
                if cancel.is_set():
                    return
                yield samples[start:start + 4800]
        if not generated and not cancel.is_set():
            raise JapaneseTextError("text has no pronounceable Japanese content")
