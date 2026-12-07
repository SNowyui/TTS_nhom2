"""Local Vietnamese-to-Japanese translation, loaded only when needed."""

from __future__ import annotations

import re
import threading
from pathlib import Path

from .japanese import _download_verified, _sha256
from .text_proc import chunk_text

MODEL_URL = (
    "https://huggingface.co/mydubber-org/m2m100-418M-ct2-int8/resolve/"
    "71ff251591f41fa743595db5577a144460d77296"
)
ASSETS = {
    "model.bin": "590e9c7e229e84de8affe7b15487660a286d3d76e44a4ca10e33099b198d9a76",
    "config.json": "72901fbd8abd89fb5cf4a388f26fc681f5c4c58a1e1a88b30b879f107270e7ee",
    "shared_vocabulary.json": "18916ac68f9ac8fbd5250ca603dcb3861aac8672924d93a8dadc82eb3147f941",
    "sentencepiece.bpe.model": "d8f7c76ed2a5e0822be39f0a4f95a55eb19c78f4593ce609e2edbc2aea4d380a",
}
KANA = re.compile(r"[\u3041-\u309f\u30a1-\u30ff\uff66-\uff9f]")
KANJI = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def japanese_input(text: str) -> bool:
    if KANA.search(text):
        return True
    letters = [char for char in text if char.isalpha()]
    return bool(letters) and all(KANJI.fullmatch(char) for char in letters)


class TranslationRuntime:
    def __init__(self, directory: Path):
        self.directory = directory
        self._lock = threading.Lock()
        self._engine = None
        self._tokenizer = None

    def _load(self) -> None:
        try:
            from ctranslate2 import Translator
            from sentencepiece import SentencePieceProcessor
        except ImportError as exc:
            raise RuntimeError(
                "Cần cài thư viện dịch trong requirements.txt rồi khởi động lại ứng dụng."
            ) from exc

        for name, sha256 in ASSETS.items():
            path = self.directory / name
            if not path.is_file() or _sha256(path) != sha256:
                _download_verified(f"{MODEL_URL}/{name}?download=true", path, sha256)

        tokenizer = SentencePieceProcessor(model_file=str(self.directory / "sentencepiece.bpe.model"))
        engine = Translator(str(self.directory), device="cpu", compute_type="int8", intra_threads=2)
        self._tokenizer = tokenizer
        self._engine = engine

    def translate(self, text: str) -> str:
        parts = [part for part in chunk_text(text) if any(char.isalnum() for char in part)]
        if not parts:
            raise ValueError("Văn bản không có nội dung để dịch.")

        with self._lock:
            if self._engine is None:
                self._load()
            translated = []
            for part in parts:
                tokens = ["__vi__", *self._tokenizer.encode(part, out_type=str), "</s>"]
                results = self._engine.translate_batch(
                    [tokens], target_prefix=[["__ja__"]], beam_size=3,
                    max_input_length=0, max_decoding_length=384,
                    return_end_token=True,
                )
                output = results[0].hypotheses[0]
                if len(output) < 3 or output[0] != "__ja__" or output[-1] != "</s>":
                    raise ValueError("Không dịch hết văn bản. Hãy thử đoạn ngắn hơn.")
                sentence = self._tokenizer.decode(output[1:-1]).strip()
                if not sentence:
                    raise ValueError("Model không trả về bản dịch.")
                translated.append(sentence)

        result = " ".join(translated)
        if len(result) > 3000:
            raise ValueError("Bản dịch quá dài để đọc một lượt. Hãy thử đoạn ngắn hơn.")
        return result

    def close(self) -> None:
        with self._lock:
            self._engine = None
            self._tokenizer = None
