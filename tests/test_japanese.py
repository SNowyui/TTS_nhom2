import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi import HTTPException

from app import server
from app.backend import Backend, Runtime
from app.japanese import JapaneseRuntime, JapaneseTextError


class FakeKokoro:
    def create(self, phonemes, *, voice, speed, is_phonemes):
        if (phonemes, voice, speed, is_phonemes) != ("phonemes", "jf_alpha", 1.0, True):
            raise AssertionError("unexpected Kokoro arguments")
        return np.linspace(-1.0, 1.0, 2400, dtype=np.float32), 24000


class JapaneseRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.vietnamese = Runtime(Backend("onnx", "cpu", "fp32", "test"))
        self.runtime = JapaneseRuntime(Path("unused"), cpu_lock=self.vietnamese.cpu_lock)
        self.runtime.engine = FakeKokoro()
        self.runtime.g2p = lambda text: ("phonemes", [])

    def test_japanese_voice_prefix_resolves_only_supported_presets(self):
        self.assertEqual(self.runtime.resolve_voice("ja:jf_alpha"), "jf_alpha")
        self.assertEqual(self.runtime.resolve_voice("ja:jm_kumo"), "jm_kumo")
        self.assertIsNone(self.runtime.resolve_voice("ja:unknown"))
        self.assertIsNone(self.runtime.resolve_voice("Mai Anh"))

    def test_audio_is_resampled_and_yielded_in_bounded_chunks(self):
        chunks = list(self.runtime.iter_audio("こんにちは", "jf_alpha", threading.Event()))
        self.assertEqual([len(chunk) for chunk in chunks], [4800])
        self.assertEqual(sum(len(chunk) for chunk in chunks), 4800)
        self.assertTrue(np.isfinite(np.concatenate(chunks)).all())

    def test_unpronounceable_input_stops_before_inference(self):
        self.runtime.g2p = lambda text: ("❓。", [])
        with self.assertRaises(JapaneseTextError):
            self.runtime.synth("😀", "jf_alpha")

    def test_cancelled_request_does_not_run_inference(self):
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(list(self.runtime.iter_audio("こんにちは", "jf_alpha", cancel)), [])

    def test_kokoro_releases_shared_lock_before_yielding(self):
        stream = self.runtime.iter_audio("こんにちは", "jf_alpha", threading.Event())
        try:
            self.assertEqual(len(next(stream)), 4800)
            self.assertTrue(self.vietnamese.cpu_lock.acquire(blocking=False))
            self.vietnamese.cpu_lock.release()
        finally:
            stream.close()

    def test_cancelled_wait_for_vietnamese_inference(self):
        cancel = threading.Event()
        finished = threading.Event()
        chunks = []

        def collect():
            chunks.extend(self.runtime.iter_audio("こんにちは", "jf_alpha", cancel))
            finished.set()

        worker = threading.Thread(target=collect, daemon=True)
        with self.vietnamese._guard():
            worker.start()
            self.assertFalse(finished.wait(0.1))
            cancel.set()
            self.assertTrue(finished.wait(1))
        worker.join(1)
        self.assertEqual(chunks, [])


class JapaneseRequestTests(unittest.TestCase):
    def test_lazy_kokoro_uses_the_vietnamese_cpu_lock(self):
        vietnamese = Runtime(Backend("onnx", "cpu", "fp32", "test"))
        with (
            patch.object(server.STATE, "japanese_runtime", None),
            patch.object(server.STATE, "japanese", {"state": "not_loaded"}),
            patch.object(JapaneseRuntime, "load") as load,
        ):
            japanese = server._japanese_runtime(vietnamese)
            self.assertIs(japanese._cpu_lock, vietnamese._guard())
            self.assertIs(server._japanese_runtime(vietnamese), japanese)
            load.assert_called_once()

    def test_invalid_requests_do_not_load_model(self):
        with patch.object(server, "_ready"), patch.object(server, "_japanese_runtime") as load:
            for request in (
                server.SpeechRequest(text="こんにちは", voice="ja:unknown"),
                server.SpeechRequest(text="こんにちは", voice="Vietnamese", lang="ja"),
                server.SpeechRequest(text="！？", lang="ja"),
            ):
                with self.subTest(request=request), self.assertRaises(HTTPException) as error:
                    server.speech(request)
                self.assertEqual(error.exception.status_code, 400)
            load.assert_not_called()

    def test_invalid_batch_document_does_not_load_model(self):
        with patch.object(server, "_ready"), patch.object(server, "_japanese_runtime") as load:
            with self.assertRaises(HTTPException) as error:
                server.create_batch(file=None, text=None, voice="ja:jf_alpha", output="wav")
            self.assertEqual(error.exception.status_code, 400)
            load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
