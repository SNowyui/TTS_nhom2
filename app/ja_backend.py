from math import gcd
from pathlib import Path

import numpy as np


class JapaneseRuntime:
    sample_rate = 48000

    def __init__(self, model_dir: Path):
        from kokoro_onnx import Kokoro
        from misaki import ja

        self.g2p = ja.JAG2P()
        self.engine = Kokoro(
            str(model_dir / "kokoro-v1.0.onnx"),
            str(model_dir / "voices-v1.0.bin"),
        )

    def synth(self, text: str, voice: str = "ja:jf_alpha") -> np.ndarray:
        from scipy.signal import resample_poly

        text = text.strip()
        if not text:
            raise ValueError("Van ban tieng Nhat dang trong.")

        phonemes, _ = self.g2p(text)
        if not phonemes:
            raise ValueError("Khong tao duoc am vi.")

        audio, rate = self.engine.create(
            phonemes,
            voice=voice.removeprefix("ja:"),
            speed=1.0,
            is_phonemes=True,
        )

        if rate != self.sample_rate:
            divisor = gcd(rate, self.sample_rate)
            audio = resample_poly(
                audio, self.sample_rate // divisor, rate // divisor
            )

        return np.asarray(audio, dtype=np.float32)

    def iter_audio(self, text: str, voice: str = "ja:jf_alpha"):
        import re

        for part in re.split(r"(?<=[\u3002\uff01\uff1f!?])|\n+", text):
            part = part.strip()
            if part:
                yield self.synth(part, voice)

