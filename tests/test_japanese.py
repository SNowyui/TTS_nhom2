import threading
import unittest

import numpy as np

from app.japanese import JapaneseRuntime


class FakeKokoro:
    def create(self, phonemes, *, voice, speed, is_phonemes):
        if (phonemes, voice, speed, is_phonemes) != ("phonemes", "jf_alpha", 1.0, True):
            raise AssertionError("unexpected Kokoro arguments")
        return np.linspace(-1.0, 1.0, 2400, dtype=np.float32), 24000


class JapaneseRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.runtime = JapaneseRuntime.__new__(JapaneseRuntime)
        self.runtime.engine = FakeKokoro()
        self.runtime.g2p = lambda text: ("phonemes", [])
        self.runtime._lock = threading.Lock()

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

    def test_cancelled_request_does_not_run_inference(self):
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(list(self.runtime.iter_audio("こんにちは", "jf_alpha", cancel)), [])


if __name__ == "__main__":
    unittest.main()
