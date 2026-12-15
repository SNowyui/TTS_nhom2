"""Write mono PCM samples to the audio formats supported by the API."""

import wave
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Literal

import numpy as np

AudioFormat = Literal["wav", "mp3", "ogg"]
AUDIO_MEDIA_TYPES = {"wav": "audio/wav", "mp3": "audio/mpeg", "ogg": "audio/ogg"}
_ENCODINGS = {"mp3": ("MP3", "MPEG_LAYER_III"), "ogg": ("OGG", "VORBIS")}


def audio_format_available(audio_format: AudioFormat) -> bool:
    if audio_format == "wav":
        return True
    try:
        import soundfile
    except (ImportError, OSError):
        return False
    return soundfile.check_format(*_ENCODINGS[audio_format])


@contextmanager
def open_mono_pcm16_writer(
    destination: Path | BinaryIO, audio_format: AudioFormat, sample_rate: int,
) -> Iterator[Callable[[bytes], None]]:
    """Accept chunks of signed 16-bit little-endian PCM."""
    target = str(destination) if isinstance(destination, Path) else destination
    if audio_format == "wav":
        with wave.open(target, "wb") as audio:
            audio.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
            yield audio.writeframesraw
        return

    import soundfile

    container, subtype = _ENCODINGS[audio_format]
    with soundfile.SoundFile(
        target, mode="w", samplerate=sample_rate, channels=1, format=container, subtype=subtype,
    ) as audio:
        def write(chunk: bytes) -> None:
            samples = np.frombuffer(chunk, dtype="<i2").astype(np.int16, copy=False)
            audio.write(samples)

        yield write
