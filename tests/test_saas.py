"""Local regressions and negative controls for the TTS-5 SaaS acceptance runner."""
import io
import json
import os
import time
import unittest
import wave
from collections import Counter
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi.testclient import TestClient

from app.japanese import JapaneseRuntime
from benchmarks import saas_load
from benchmarks.tts5_load import FRAME, METRICS, VOICE, sandbox


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.api, self.admin = self.enterContext(sandbox())
        self.client = TestClient(self.api.app)
        self.addCleanup(self.client.close)
        response = self.client.post("/api/admin/keys", headers=self.admin, json={"client_id": "qa"})
        self.assertEqual(response.status_code, 201)
        self.key = {"X-API-Key": response.json()["api_key"]}

    def metrics(self):
        return self.client.get(METRICS + "?format=json", headers=self.admin).json()

    def test_custom_speed_and_timing_headers_for_new_japanese_voices(self):
        state = self.api.STATE
        runtime = JapaneseRuntime(self.api.DATA, cpu_lock=state.cpu_lock)
        runtime.g2p = lambda text: ("phonemes", [])
        runtime.engine = Mock()
        runtime.engine.create.return_value = (FRAME, 48000)
        state.japanese_runtime = runtime
        state.japanese["state"] = "ready"
        for voice, fmt in (("jf_gongitsune", "wav"), ("jf_nezumi", "pcm"), ("jf_tebukuro", "wav")):
            with self.subTest(voice=voice, fmt=fmt):
                response = self.client.post("/api/speech", headers=self.key, json={
                    "text": "こんにちは。", "voice": "ja:" + voice, "speed": 1.2,
                    "stream": False, "format": fmt,
                })
                self.assertEqual(response.status_code, 200)
                runtime.engine.create.assert_called_with("phonemes", voice=voice, speed=1.2, is_phonemes=True)
                if fmt == "wav":
                    with wave.open(io.BytesIO(response.content)) as audio:
                        duration = audio.getnframes() / audio.getframerate()
                else:
                    duration = len(response.content) / (2 * int(response.headers["X-Sample-Rate"]))
                self.assertGreater(duration, 0)
                self.assertAlmostEqual(float(response.headers["X-Audio-Duration"]), duration, places=6)
                self.assertGreaterEqual(float(response.headers["X-Inference-Seconds"]), 0)
        self.assertEqual(self.metrics()["latency_by_endpoint"]["/api/speech"]["count"], 3)

    def test_failed_speed_validation_does_not_hold_cpu_or_return_audio_timing(self):
        for speed, code in ((0.69, 422), (1.51, 422), (1.1, 400)):
            response = self.client.post("/api/speech", headers=self.key, json={
                "text": "Xin", "lang": "vi", "speed": speed, "stream": False,
            })
            self.assertEqual(response.status_code, code)
            self.assertNotIn("X-Inference-Seconds", response.headers)
            self.assertNotIn("X-Audio-Duration", response.headers)
        data = self.metrics()
        self.assertEqual(data["cpu_queue_depth"], 0)
        self.assertEqual({r["status_code"]: r["count"] for r in data["requests"]
                          if r["endpoint"] == "/api/speech"}, {400: 1, 422: 2})

    def test_one_extra_sample_counts_once_and_batch_gauges_settle(self):
        srt = b"1\n00:00:00,000 --> 00:00:00,050\nA.\n"
        for extra in (0, 1):
            with self.subTest(extra=extra), patch.object(
                self.api.STATE.runtime.tts, "infer_stream",
                side_effect=lambda *a, **kw: iter([FRAME, FRAME[:extra]]),
            ):
                created = self.client.post("/api/batch", data={"voice": VOICE}, headers=self.key,
                                           files={"file": ("clip.srt", srt, "text/plain")})
                self.assertEqual(created.status_code, 202)
                path = "/api/batch/" + created.json()["id"]
                deadline = time.monotonic() + 5
                while True:
                    job = self.client.get(path, headers=self.key).json()
                    if job["state"] == "ready":
                        break
                    self.assertIn(job["state"], ("queued", "running"))
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                self.assertEqual(job["overflow_cues"], extra)
                data = self.metrics()
                counts = data["batch_jobs_by_status"]
                self.assertEqual(counts["ready"], 1 + extra)
                self.assertEqual(counts["queued"] + counts["running"] + data["cpu_queue_depth"], 0)


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_separate_replica_budgets_are_detected_and_accounts_revoked(self):
        for kind in ("quota", "rpm"):
            seen = Counter()
            revoked = []

            def route(request):
                if request.url.path == "/api/admin/keys":
                    return httpx.Response(201, json={**json.loads(request.content), "api_key": "test"})
                if request.url.path.endswith("/revoke"):
                    revoked.append(request.url.path)
                    return httpx.Response(200)
                seen[request.url.host] += 1
                # Each independent replica accepts ten, doubling the allowed budget.
                if kind == "quota":
                    return httpx.Response(200, content=b"RIFF")
                return httpx.Response(200, json={"voices": []})

            async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
                with self.assertRaisesRegex(AssertionError, "accepted 20/20"):
                    await saas_load.burst(client, ["https://a.test", "https://b.test"], {}, kind)
            self.assertEqual(seen, {"a.test": 10, "b.test": 10})
            self.assertEqual(len(revoked), 1)

    async def test_expiry_reuses_signed_url_and_cannot_pass_on_another_origin(self):
        url = "https://store.test/bucket/file.wav?X-Amz-Signature=test&X-Amz-Expires=30"
        job = {"result_url": url}
        with patch.dict(os.environ, VIENEU_S3_BUCKET="bucket"):
            with self.assertRaisesRegex(AssertionError, "MinIO origin"):
                await saas_load.check_object(job, "file.wav", "https://elsewhere.test", 30)
            with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as get, \
                    patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
                get.side_effect = [httpx.Response(200, content=b"RIFF0000WAVE" + bytes(40)),
                                   httpx.Response(403)]
                result = await saas_load.check_object(job, "file.wav", "https://store.test", 30)
                self.assertEqual(result["expired"], 403)
                self.assertEqual([c.args for c in get.await_args_list], [(url,), (url,)])
                sleep.assert_awaited_once_with(32)

    async def test_local_quota_race_and_rate_limit(self):
        async with httpx.AsyncClient(trust_env=False, timeout=20) as client:
            result = await saas_load.local(client)
        for kind in ("quota", "rpm"):
            self.assertEqual(result[kind]["ok"], 10)
            self.assertEqual(result[kind]["429"], 10)

    async def test_upgrade_retries_identical_speech_with_the_same_key(self):
        account = {}
        calls = []

        def route(request):
            path = request.url.path
            if path == "/api/admin/keys" and request.method == "POST":
                account.update(json.loads(request.content), daily_char_quota=2)
                return httpx.Response(201, json={**account, "api_key": "demo"})
            if path == "/api/admin/keys":
                return httpx.Response(200, json={"keys": [account]})
            if path.endswith("/plan"):
                account.update(json.loads(request.content))
                return httpx.Response(200)
            if path.endswith("/revoke"):
                return httpx.Response(200)
            self.assertEqual(path, "/api/speech")
            calls.append((request.headers["X-API-Key"], json.loads(request.content)["text"]))
            if account["plan_id"] == "free":
                return httpx.Response(429, json={"code": "character_quota_exceeded"})
            return httpx.Response(200, content=b"RIFF")

        async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
            await saas_load.upgrade(client, "https://api.test", {})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(len(calls[0][1]), 3)

    async def test_batch_runner_checks_saved_job_and_usage_again_after_restart(self):
        reads = Counter()
        state = {}

        def route(request):
            path = request.url.path
            if path == "/api/admin/keys":
                state.update(json.loads(request.content))
                return httpx.Response(201, json={**state, "api_key": "demo"})
            if path.endswith("/revoke"):
                return httpx.Response(200)
            if path == "/api/admin/usage":
                self.assertEqual(request.url.params["client_id"], state["client_id"])
                reads["usage"] += 1
                return httpx.Response(200, json={"total_chars": 3})
            self.assertEqual(request.headers["X-API-Key"], "demo")
            if path == "/api/batch":
                return httpx.Response(202, json={"id": "one"}, headers={"X-Request-ID": "req-1"})
            self.assertEqual(path, "/api/batch/one")
            reads["job"] += 1
            return httpx.Response(200, json={"id": "one", "state": "ready", "completed": 1,
                                             "total": 1, "result_url": "https://store.test/one"})

        db = Mock()
        db.execute.return_value.fetchone.side_effect = [("active",), ("ready", "one.wav"), (3, "req-1")]
        cache = AsyncMock()
        cache.exists.return_value = 1
        with (patch.dict(os.environ, VIENEU_S3_ENDPOINT="https://store.test", VIENEU_S3_PRESIGN_SECONDS="30"),
              patch.object(saas_load, "restart_api", new_callable=AsyncMock) as restart,
              patch.object(saas_load, "check_object", new_callable=AsyncMock, return_value={}) as download):
            async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
                result = await saas_load.batch_e2e(client, "https://api.test", {}, cache, db, True)
            restart.assert_awaited_once()
            self.assertTrue(result["restart_checked"])
            self.assertEqual(reads, {"job": 2, "usage": 2})
            self.assertEqual(cache.exists.await_count, 2)
            self.assertEqual(download.await_args.args[1:], ("one.wav", "https://store.test", 30))
