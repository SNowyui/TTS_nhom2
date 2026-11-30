import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from app.backend import Backend, Runtime


PRESET = "Mai Anh"
EMBEDDING = np.array([0.125, 0.25], dtype=np.float32)
CODES = np.array([[1, 2]], dtype=np.int64)


def make_runtime() -> Runtime:
    runtime = Runtime(Backend("onnx", "cpu", "fp32", "test"))
    runtime.tts = Mock()
    runtime.tts.list_preset_voices.return_value = [(PRESET, PRESET)]
    runtime.tts.resolve_voice_name.side_effect = {PRESET: PRESET, "Tên cũ": PRESET}.get
    runtime.tts.encode_reference.return_value = (EMBEDDING, CODES)
    runtime.tts.infer_stream.return_value = iter([np.zeros(2, dtype=np.float32)])
    return runtime


class VoiceLibraryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.voices_file = Path(directory.name) / "user_voices.json"

    def test_legacy_clone_remains_usable_after_rename_and_restart(self):
        self.voices_file.write_text(json.dumps({
            "default_voice": PRESET,
            "presets": {
                PRESET: {"speaker_emb": [0.0], "codes": None},
                "Giọng cũ": {"speaker_emb": EMBEDDING.tolist(), "codes": CODES.tolist()},
            },
        }), encoding="utf-8")
        runtime = make_runtime()
        runtime.load_voices(self.voices_file)
        runtime.rename_voice("Giọng cũ", "Giọng mới", self.voices_file)

        restarted = make_runtime()
        restarted.load_voices(self.voices_file)
        self.assertEqual([voice["id"] for voice in restarted.voices()], [PRESET, "Giọng mới"])
        restarted.synth("Xin chào", "Giọng mới")
        session = restarted.open_stream("Xin chào", "Giọng mới")
        self.assertTrue(session.wait(2))
        self.assertIsNone(session.error)
        for synthesis in (restarted.tts.infer, restarted.tts.infer_stream):
            reference = synthesis.call_args.kwargs["voice"]
            np.testing.assert_array_equal(reference["speaker_emb"], EMBEDDING)
            np.testing.assert_array_equal(reference["codes"], CODES)

        restarted.delete_voice("Giọng mới", self.voices_file)
        fresh = make_runtime()
        fresh.load_voices(self.voices_file)
        self.assertEqual([voice["id"] for voice in fresh.voices()], [PRESET])

    def test_failed_replacement_preserves_previous_library(self):
        runtime = make_runtime()
        runtime.add_voice("Giọng của tôi", "unused.wav", self.voices_file)
        previous_file = self.voices_file.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError("write failed")):
            with self.assertRaises(PermissionError):
                runtime.rename_voice("Giọng của tôi", "Tên mới", self.voices_file)
        self.assertEqual(self.voices_file.read_bytes(), previous_file)
        self.assertEqual([voice["id"] for voice in runtime.voices()], [PRESET, "Giọng của tôi"])
