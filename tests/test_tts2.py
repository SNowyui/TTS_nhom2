"""TTS-2 regressions using real HTTP handlers and codecs without model downloads."""
import asyncio
import io
import os
import sqlite3
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from app import japanese, server
from app.usage import RETENTION_SECONDS, Usage, UsageMiddleware, UsageStore


class UsageTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = UsageStore(Path(directory.name) / "usage.db")

    def test_concurrent_writes_and_retention(self):
        now = time.time()
        self.store.record(now - RETENTION_SECONDS - 60, "old", "/api/speech", 200, 1, Usage(9))

        def record(i):
            code = 200 if i % 2 else 500
            self.store.record(now, "a", "/api/speech", code, 5, Usage(3))

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(record, range(40)))
        self.assertEqual(self.store.summary(None, None, None),
                         {"total_calls": 40, "total_chars": 60, "error_rate": 0.5})
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM usage").fetchone()[0], 40)

    def test_preexisting_errors_do_not_inflate_totals(self):
        now = time.time()
        self.store.record(now, "a", "/api/speech", 200, 2, Usage(8))
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("""INSERT INTO usage (timestamp, client_id, endpoint, status_code, latency_ms,
                          text_chars, voice, lang) VALUES (?, 'a', '/api/speech', 400, 2, 8, NULL, 'vi')""",
                       (now,))
        self.assertEqual(self.store.summary("a", None, None),
                         {"total_calls": 2, "total_chars": 8, "error_rate": 0.5})

    def test_interrupted_stream_after_200_headers(self):
        async def partial_stream(scope, receive, send):
            scope["state"]["usage"].text_chars = 8
            await send({"type": "http.response.start", "status": 200})
            await send({"type": "http.response.body", "body": b"pcm", "more_body": True})

        async def send(message):
            pass

        scope = {"type": "http", "method": "POST", "path": "/api/speech"}
        asyncio.run(UsageMiddleware(partial_stream, self.store)(scope, None, send))
        self.assertEqual(self.store.summary(None, None, None),
                         {"total_calls": 1, "total_chars": 0, "error_rate": 1.0})


class ServerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # Server-only routes are registered at import. Keep the desktop app untouched.
        spec = spec_from_file_location("app._tts2_server", server.__file__)
        self.api = module_from_spec(spec)
        sys.modules[spec.name] = self.api
        self.addCleanup(sys.modules.pop, spec.name)
        with patch.dict(os.environ, VIENEU_MODE="server", VIENEU_DATA_DIR=directory.name,
                        VIENEU_API_KEY="test-key", VIENEU_ADMIN_KEY="test-admin"):
            spec.loader.exec_module(self.api)
        self.api.STATE.state = "ready"
        self.api.STATE.runtime = Mock()
        self.api.STATE.runtime.synth.return_value = np.sin(np.arange(12000) * 0.05).astype("float32")
        self.client = TestClient(self.api.app, headers={"X-API-Key": "test-key", "X-Client-ID": "a"})
        self.addCleanup(self.client.close)

    def stats(self, **params):
        response = self.client.get("/api/admin/usage", params=params,
                                   headers={"X-Admin-Key": "test-admin"})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def speech(self, **options):
        return self.client.post("/api/speech", json={"text": " Xin chào ", "voice": "V", **options})

    def test_only_successful_responses_count_characters(self):
        self.assertEqual(self.speech(stream=False).status_code, 200)
        for fmt in ("mp3", "ogg"):
            self.assertEqual(self.speech(stream=True, format=fmt).status_code, 400)
        self.assertEqual(self.speech(format="flac").status_code, 422)
        with patch.object(self.api.STATE, "state", "loading"):
            self.assertEqual(self.speech(stream=False).status_code, 425)
        with patch.object(self.api, "encode_audio", side_effect=RuntimeError("codec unavailable")):
            self.assertEqual(self.speech(format="mp3").status_code, 503)
        self.assertEqual(self.stats(), {"total_calls": 6, "total_chars": 8, "error_rate": 5 / 6})
        with closing(sqlite3.connect(self.api.usage_store.path)) as db:
            rows = db.execute("SELECT text_chars FROM usage WHERE status_code >= 400").fetchall()
        self.assertEqual(rows, [(0,)] * 5)

    def test_batch_rejection_and_acceptance(self):
        manager = self.api.app.state.batches = Mock()
        manager.start.side_effect = [self.api.BatchBusy("full"), {"job_id": "abc"}]
        data = {"text": "Xin chào", "voice": "V"}
        self.assertEqual(self.client.post("/api/batch", data=data).status_code, 429)
        self.assertEqual(self.stats()["total_chars"], 0)
        self.assertEqual(self.client.post("/api/batch", data=data).status_code, 202)
        self.assertEqual(self.stats(), {"total_calls": 2, "total_chars": 8, "error_rate": 0.5})

    def test_admin_auth_client_and_half_open_time_range(self):
        self.assertEqual(self.client.get("/api/admin/usage").status_code, 403)
        with patch.object(self.api, "ADMIN_KEY", b""):
            response = self.client.get("/api/admin/usage", headers={"X-Admin-Key": "test-admin"})
            self.assertEqual(response.status_code, 403)
        now = int(time.time())
        for offset, client in [(-2, "a"), (-1, "a"), (0, "a"), (-1, "b")]:
            self.api.usage_store.record(now + offset, client, "/api/speech", 200, 1, Usage(6))
        start = datetime.fromtimestamp(now - 1, timezone.utc).isoformat()
        end = datetime.fromtimestamp(now, timezone.utc).isoformat()
        self.assertEqual(self.stats(client_id="a", start=start, end=end),
                         {"total_calls": 1, "total_chars": 6, "error_rate": 0.0})
        self.assertEqual(self.stats(client_id="unknown")["total_calls"], 0)

    def test_audio_mime_and_decoded_format(self):
        for fmt, mime in (("wav", "audio/wav"), ("mp3", "audio/mpeg"),
                          ("ogg", "audio/ogg"), ("pcm", "audio/pcm")):
            with self.subTest(fmt=fmt):
                response = self.speech(stream=False, format=fmt)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["content-type"], mime)
                if fmt == "pcm":
                    self.assertEqual(len(response.content), 12000 * 2)
                    self.assertEqual(response.headers["x-sample-format"], "s16le")
                else:
                    with sf.SoundFile(io.BytesIO(response.content)) as audio:
                        self.assertEqual((audio.format, audio.samplerate, audio.channels),
                                         (fmt.upper(), 48000, 1))
                        self.assertGreater(np.abs(audio.read()).max(), 0.1)

    def test_japanese_stream_counts_unicode_once(self):
        runtime = japanese.JapaneseRuntime(self.api.DATA, cpu_lock=threading.Lock())
        runtime._generate = Mock(return_value=np.zeros(4800, dtype="float32"))
        with patch.object(self.api, "_japanese_runtime", return_value=runtime):
            response = self.speech(text="一!二?\n三。", voice="ja:jf_alpha", stream=True)
        self.assertEqual(response.headers["content-type"], "audio/pcm")
        self.assertEqual(len(response.content), 3 * 4800 * 2)
        self.assertEqual(self.stats()["total_chars"], len("一!二?\n三。"))


class JapaneseStreamTests(unittest.TestCase):
    def setUp(self):
        self.runtime = japanese.JapaneseRuntime(Path("unused"), cpu_lock=threading.Lock())

    def test_sentence_order_and_incremental_generation(self):
        for text, expected in [
            ("こんにちは!元気ですか?", ["こんにちは!", "元気ですか?"]),
            ("一行目\r\n\n二行目\n三行目", ["一行目", "二行目", "三行目"]),
            ("「本当!?」はい。次！", ["「本当!?」", "はい。", "次！"]),
            ("値は3.14です.次です。", ["値は3.14です.", "次です。"]),
        ]:
            with self.subTest(text=text):
                generate = self.runtime._generate = Mock(return_value=np.zeros(4800))
                chunks = self.runtime.iter_audio(text, "jf_alpha", threading.Event())
                for i, sentence in enumerate(expected, 1):
                    self.assertEqual(len(next(chunks)), 4800)
                    self.assertEqual(generate.call_count, i)
                    generate.assert_called_with(sentence, "jf_alpha", speed=1.0)
                    self.assertFalse(self.runtime._cpu_lock.locked())
                self.assertEqual(list(chunks), [])

    def test_cancel_before_second_sentence(self):
        self.runtime._generate = Mock(return_value=np.zeros(4800))
        cancel = threading.Event()
        chunks = self.runtime.iter_audio("一。二。", "jf_alpha", cancel)
        next(chunks)
        cancel.set()
        self.assertEqual(list(chunks), [])
        self.runtime._generate.assert_called_once_with("一。", "jf_alpha", speed=1.0)

    def test_soxr_and_interpolation_fallback(self):
        self.runtime.g2p = lambda text: ("phonemes", [])
        self.runtime.engine = Mock()
        samples = np.linspace(-0.5, 0.5, 2400, dtype="float32")
        self.runtime.engine.create.return_value = (samples, 24000)
        with patch.object(japanese, "soxr") as soxr:
            soxr.resample.return_value = np.zeros(4800, dtype="float32")
            self.assertEqual(len(self.runtime.synth("一", "jf_alpha")), 4800)
            soxr.resample.assert_called_once()
            self.assertEqual(soxr.resample.call_args.args[1:3], (24000, 48000))
        with patch.object(japanese, "soxr", None):
            actual = self.runtime.synth("一", "jf_alpha")
            np.testing.assert_allclose(actual, np.linspace(-0.5, 0.5, 4800), atol=1e-6)
