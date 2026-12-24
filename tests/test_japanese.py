import hashlib
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import numpy as np
from fastapi import HTTPException

from app import japanese, server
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

    def test_japanese_custom_speed(self):
        for speed in (0.7, 1.5):
            with self.subTest(speed=speed):
                engine = MagicMock()
                engine.create.return_value = (
                    np.zeros(2400, dtype=np.float32),
                    24000,
                )
                self.runtime.engine = engine

                self.runtime.synth(
                    "こんにちは",
                    "jf_alpha",
                    speed=speed,
                )

                engine.create.assert_called_once_with(
                    "phonemes",
                    voice="jf_alpha",
                    speed=speed,
                    is_phonemes=True,
                )

    def test_vietnamese_rejects_custom_speed(self):
        with patch.object(server, "_ready", return_value=self.vietnamese):
            for speed in (0.7, 1.5):
                with self.subTest(speed=speed):
                    req = server.SpeechRequest(
                        text="Xin chào Việt Nam",
                        lang="vi",
                        speed=speed,
                    )

                    with self.assertRaises(HTTPException) as error:
                        server.speech(req)

                    self.assertEqual(error.exception.status_code, 400)
                    self.assertIn("Speed", error.exception.detail)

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
    def test_first_requests_return_promptly_and_share_one_background_loader(self):
        state = server.State()
        vietnamese = Runtime(Backend("onnx", "cpu", "fp32", "test"), cpu_lock=state.cpu_lock)
        entered = threading.Event()
        release = threading.Event()

        def load(runtime):
            runtime.progress(8, 16)
            entered.set()
            if not release.wait(2):
                raise RuntimeError("request waited for model download")

        with (
            patch.object(server, "STATE", state),
            patch.object(server, "_ready", return_value=vietnamese),
            patch.object(JapaneseRuntime, "load", autospec=True, side_effect=load) as loader,
        ):
            server.STATE.japanese["state"] = "not_loaded"
            try:
                request = server.SpeechRequest(text="こんにちは", voice="ja:jf_alpha")
                with self.assertRaises(HTTPException) as speech_error:
                    server.speech(request)
                self.assertEqual(speech_error.exception.status_code, 503)
                self.assertEqual(speech_error.exception.headers["Retry-After"], "2")
                self.assertTrue(entered.wait(1))
                with self.assertRaises(HTTPException) as batch_error:
                    server.create_batch(file=None, text="こんにちは。", voice="ja:jf_alpha", output="wav")
                self.assertEqual(batch_error.exception.status_code, 503)
                snapshot = server.status()["japanese"]
                self.assertEqual(snapshot["download"], {"done": 8, "total": 16})
                snapshot["download"]["done"] = 0
                self.assertEqual(server.status()["japanese"]["download"]["done"], 8)
                loader.assert_called_once()
            finally:
                release.set()

            deadline = time.monotonic() + 2
            while server.status()["japanese"]["state"] == "loading" and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(server.status()["japanese"]["state"], "ready")
            runtime = server._japanese_runtime()
            self.assertIs(runtime._cpu_lock, vietnamese._guard())
            self.assertIs(server._japanese_runtime(), runtime)
            loader.assert_called_once()

    def test_precision_reload_uses_the_lock_of_the_cached_kokoro(self):
        state = server.State()
        backend = Backend("onnx", "cpu", "fp32", "test")
        with (
            patch.object(server, "STATE", state),
            patch.object(server, "ENV_PRECISION_LOCKED", False),
            patch.object(server, "detect_backend", return_value=backend),
            patch.object(server, "read_settings", side_effect=[
                server.Settings(precision="fp32"), server.Settings(precision="int8"),
            ]),
            patch.object(Runtime, "load"),
            patch.object(Runtime, "load_voices"),
            patch.object(Runtime, "warmup"),
        ):
            server._load("cpu", None)
            original = state.runtime
            state.japanese_runtime = JapaneseRuntime(Path("unused"), cpu_lock=original.cpu_lock)
            state.japanese["state"] = "ready"
            with patch.object(server.threading, "Thread") as thread:
                server._reload_runtime_async("cpu", None)
                thread.call_args.kwargs["target"]()
            self.assertIsNot(state.runtime, original)
            self.assertEqual(state.runtime.backend.precision, "int8")
            self.assertIs(server._japanese_runtime()._cpu_lock, state.runtime._guard())

    def test_shutdown_does_not_publish_a_late_loader(self):
        state = server.State()
        state.japanese["state"] = "loading"
        with (
            patch.object(JapaneseRuntime, "load", side_effect=state.japanese_stop.set),
            patch.object(JapaneseRuntime, "close") as close,
        ):
            server._load_japanese(state, state.japanese_stop)
        close.assert_called_once()
        self.assertIsNone(state.japanese_runtime)
        self.assertNotEqual(state.japanese["state"], "ready")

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


class JapaneseDownloadTests(unittest.TestCase):
    def test_corrupt_cached_config_is_replaced_only_after_hash_verification(self):
        good_config = b'{"vocab": {"a": 1}}'
        config_url, _ = japanese.FILES["config.json"]
        files = {"config.json": (config_url, hashlib.sha256(good_config).hexdigest())}
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {}
        with (
            TemporaryDirectory() as directory,
            patch.object(japanese, "FILES", files),
            patch.object(japanese, "_japanese_g2p"),
            patch("kokoro_onnx.Kokoro") as engine,
            patch.object(japanese.requests, "get", return_value=response) as get,
        ):
            root = Path(directory)
            config = root / "config.json"
            config.write_bytes(b'{"vocab": {}}')
            runtime = JapaneseRuntime(root, cpu_lock=threading.Lock())

            response.iter_content.return_value = [b'{"vocab": {"b": 2}}']
            with self.assertRaisesRegex(ValueError, "SHA-256 check failed for config.json"):
                runtime.load()
            self.assertEqual(config.read_bytes(), b'{"vocab": {}}')
            self.assertEqual(list(root.iterdir()), [config])
            engine.assert_not_called()

            response.iter_content.return_value = [good_config]
            runtime.load()
            self.assertEqual(config.read_bytes(), good_config)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(engine.call_args.kwargs["vocab_config"], str(config))

            runtime.load()
            self.assertEqual(get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
