"""Exercise the server contracts together, without downloading either model."""
import io
import json
import subprocess
import sys
import time
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, patch
from zipfile import ZipFile

import numpy as np
from fastapi.testclient import TestClient

from app.auth import APIKeyStore
from app.japanese import JapaneseRuntime
from benchmarks.tts5_load import FRAME, METRICS, ROTATE, VOICE, reference, sandbox


class ConcurrencyTests(unittest.TestCase):
    def test_concurrent_rotate_key_leaves_one_persisted_credential(self):
        with TemporaryDirectory() as root:
            store = APIKeyStore(Path(root))
            original, record = store.create_key(
                "one", scopes=["batch"], daily_char_quota=4, monthly_char_quota=30,
            )
            other, _ = store.create_key("two")
            start = Barrier(4, timeout=5)

            def rotate():
                start.wait()
                key, metadata = store.rotate_key("one")
                self.assertEqual(metadata, record)
                return key

            with ThreadPoolExecutor(max_workers=4) as workers:
                futures = [workers.submit(rotate) for _ in range(4)]
                keys = [future.result() for future in futures]
            self.assertEqual(len(set(keys)), 4)
            reloaded = APIKeyStore(Path(root))
            self.assertIsNone(reloaded.authenticate(original))
            self.assertEqual(reloaded.authenticate(other).client_id, "two")
            self.assertEqual(sum(reloaded.authenticate(k) is not None for k in keys), 1)
            for key in keys:
                self.assertEqual(store.authenticate(key), reloaded.authenticate(key))
                self.assertFalse(key in store.path.read_text(encoding="utf-8"))

    def test_loopback_under_load(self):
        # A separate process also bounds the runtime of a lock regression.
        result = subprocess.run(
            [sys.executable, "-m", "benchmarks.tts5_load", "--clients", "4", "--rounds", "2"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["rotations"], 2)
        self.assertEqual(report["batches_cancelled"], 4)
        self.assertTrue(report["cpu_recovered"])
        self.assertEqual(report["burst"], {
            "POST /api/speech 429": 6, "POST /api/batch 429": 6,
            "POST /api/voices 429": 6, "GET /api/voices 200": 6,
        })
        self.assertEqual(report["metrics_429"], 19)  # 18 queue refusals + 1 RPM


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.api, self.admin = self.enterContext(sandbox())
        self.client = TestClient(self.api.app)
        self.addCleanup(self.client.close)
        # Exactly 50 ms per sentence, split across two chunks.
        self.enterContext(patch.object(
            self.api.STATE.runtime.tts, "infer_stream",
            side_effect=lambda *args, **kwargs: iter((FRAME[:1200], FRAME[1200:])),
        ))

    def issue(self, name, **options):
        reply = self.client.post("/api/admin/keys", headers=self.admin,
                                 json={"client_id": name, **options})
        self.assertEqual(reply.status_code, 201)
        return {"X-API-Key": reply.json()["api_key"]}

    def speech(self, headers, text="Xin chào", **options):
        return self.client.post("/api/speech", headers=headers,
                                json={"text": text, "voice": VOICE, "stream": False, **options})

    def finish(self, response, key):
        self.assertEqual(response.status_code, 202, response.text)
        url = "/api/batch/" + response.json()["id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            reply = self.client.get(url, headers=key)
            self.assertEqual(reply.status_code, 200)
            job = reply.json()
            if job["state"] == "ready":
                return job
            self.assertIn(job["state"], ("queued", "running"), job)
            time.sleep(0.02)
        self.fail("batch timed out")

    def test_scopes_survive_rotation_and_protect_batch_results(self):
        owner = self.issue("owner", scopes=["batch"])
        job = self.finish(self.client.post("/api/batch", headers=owner,
                          data={"text": "Một", "voice": VOICE}), owner)
        self.assertEqual(self.client.get(job["result_url"], headers=owner).status_code, 200)
        denied = self.speech(owner)
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(denied.json()["required_scope"], "tts")

        old = self.issue("cloner", scopes=["voices:clone"])
        response = self.client.post(ROTATE.format(client_id="cloner"), headers=self.admin)
        self.assertEqual(response.status_code, 200)
        key = {"X-API-Key": response.json()["api_key"]}
        self.assertEqual(self.client.get("/api/voices", headers=old).status_code, 401)
        self.assertEqual(self.client.get("/api/voices", headers=key).status_code, 200)
        cloned = self.client.post("/api/voices", headers=key, data={"name": "demo"}, files=reference())
        self.assertEqual(cloned.status_code, 200)
        for method, url in (("GET", job["result_url"]), ("DELETE", "/api/batch/" + job["id"])):
            response = self.client.request(method, url, headers=key)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["code"], "insufficient_scope")
            self.assertEqual(response.json()["required_scope"], "batch")

    def test_daily_and_monthly_unicode_quota_across_speech_and_batch(self):
        for period in ("daily", "monthly"):
            with self.subTest(period=period):
                key = self.issue(period, **{period + "_char_quota": 3})
                self.assertEqual(self.speech(key, "  Ấm  ").status_code, 200)
                self.finish(self.client.post("/api/batch", headers=key,
                            data={"text": "á", "voice": VOICE}), key)
                denied = self.speech(key, "a")
                self.assertEqual(denied.status_code, 429)
                self.assertEqual(denied.json()["code"], "character_quota_exceeded")
                self.assertEqual(denied.json()["period"], period)
                self.assertGreater(int(denied.headers["Retry-After"]), 0)
                usage = self.client.get("/api/admin/usage", headers=self.admin, params={"client_id": period})
                self.assertEqual(usage.json()["total_chars"], 3)
                self.assertEqual(self.client.get("/api/voices", headers=key).status_code, 200)

    def test_metrics_scrapes_exclude_themselves_and_match_denials(self):
        key = self.issue("reader", scopes=[])
        self.assertEqual(self.client.get(METRICS, headers=key).status_code, 403)
        self.assertEqual(self.speech(key).status_code, 403)
        self.assertEqual(self.client.get("/api/voices", headers=key).status_code, 200)
        before = self.client.get(METRICS + "?format=json", headers=self.admin).json()
        text = self.client.get(METRICS, headers=self.admin)
        self.assertEqual(text.status_code, 200)
        self.assertIn("version=0.0.4", text.headers["Content-Type"])
        after = self.client.get(METRICS, headers={**self.admin, "Accept": "application/json"})
        self.assertEqual(before, after.json())
        self.assertNotIn(METRICS, before["latency_by_endpoint"])
        for path, code in (("/api/speech", 403), ("/api/voices", 200)):
            self.assertIn(dict(client_id="reader", endpoint=path, status_code=code, count=1),
                          before["requests"])
            self.assertIn(f'http_requests_total{{endpoint="{path}",status_code="{code}",client_id="reader"}} 1',
                          text.text.splitlines())
        for secret in (key["X-API-Key"], self.admin["X-Admin-Key"]):
            self.assertFalse(secret in text.text or secret in after.text)

    def test_japanese_speed_reaches_each_sentence_and_file(self):
        key = self.issue("speaker", scopes=["tts"])
        state = self.api.STATE
        runtime = JapaneseRuntime(self.api.DATA, cpu_lock=state.cpu_lock)
        runtime.g2p = lambda text: ("phonemes", [])
        runtime.engine = Mock()
        runtime.engine.create.return_value = (FRAME, 48000)
        state.japanese_runtime = runtime
        state.japanese["state"] = "ready"
        for options, expected in (({}, 1.0), ({"speed": 0.7}, 0.7), ({"speed": 1.5}, 1.5)):
            for streaming in (False, True):
                with self.subTest(speed=expected, streaming=streaming):
                    runtime.engine.reset_mock()
                    reply = self.speech(key, "こんにちは。元気ですか？", lang="ja",
                                        voice="ja:jf_nezumi", stream=streaming, **options)
                    self.assertEqual(reply.status_code, 200)
                    calls = runtime.engine.create.call_args_list
                    self.assertEqual([c.kwargs["speed"] for c in calls], [expected] * (2 if streaming else 1))
                    self.assertTrue(all(c.kwargs["voice"] == "jf_nezumi" for c in calls))
                    if streaming:
                        self.assertEqual(len(reply.content), 2 * len(FRAME) * 2)
                        self.assertNotIn("X-Audio-Duration", reply.headers)
                        self.assertNotIn("X-Inference-Seconds", reply.headers)
                    else:
                        self.assertTrue(reply.content.startswith(b"RIFF"))
                        self.assertAlmostEqual(float(reply.headers["X-Audio-Duration"]), 0.05)
                        self.assertGreaterEqual(float(reply.headers["X-Inference-Seconds"]), 0)
        for speed in (0.69, 1.51):
            self.assertEqual(self.speech(key, lang="ja", voice="ja:jf_alpha", speed=speed).status_code, 422)
        self.assertEqual(self.speech(key, lang="vi", speed=1.2).status_code, 400)

    def test_srt_overflow_cues_at_chunk_boundary_and_zip(self):
        key = self.issue("subtitles", scopes=["batch"])
        # Cut inside chunk 1, exactly between chunks, then fit both chunks.
        srt = ("1\n00:00:00,000 --> 00:00:00,010\nMột.\n\n"
               "2\n00:00:00,100 --> 00:00:00,125\nHai.\n\n"
               "3\n00:00:00,200 --> 00:00:00,250\nBa.\n")
        for output in ("wav", "zip"):
            created = self.client.post("/api/batch", headers=key, data={"voice": VOICE, "output": output},
                                       files={"file": ("clip.srt", srt.encode(), "text/plain")})
            job = self.finish(created, key)
            self.assertEqual(job["overflow_cues"], 2 if output == "wav" else 0)
            result = self.client.get(job["result_url"], headers=key)
            self.assertEqual(result.status_code, 200)
            if output == "zip":
                with ZipFile(io.BytesIO(result.content)) as archive:
                    self.assertEqual(len(archive.namelist()), 3)
                    for name in archive.namelist():
                        with wave.open(io.BytesIO(archive.read(name))) as audio:
                            self.assertEqual(audio.getnframes(), len(FRAME))
            else:
                with wave.open(io.BytesIO(result.content)) as audio:
                    self.assertEqual(audio.getnframes(), 12000)
                    pcm = np.frombuffer(audio.readframes(12000), dtype="<i2")
                active = np.zeros(12000, dtype=bool)
                active[:480] = active[4800:6000] = active[9600:] = True
                np.testing.assert_array_equal(pcm != 0, active)
