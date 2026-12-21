"""Server integration and proposed contracts. TTS5_STRICT=1 requires all features."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
import wave

import httpx
import numpy as np
from fastapi.testclient import TestClient

from app.auth import APIKeyStore
from benchmarks.tts5_load import FRAME, METRICS, ROTATE, VOICE, http_429_total, metrics, sandbox


class LoadTests(unittest.TestCase):
    def test_loopback_cancellation_and_recovery(self):
        result = subprocess.run(
            [sys.executable, "-m", "benchmarks.tts5_load", "--clients", "4", "--rounds", "2"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["cpu_recovered"])
        self.assertTrue(report["rate_limit_429"])
        clients = 3 if report["rotations"] else 4
        self.assertEqual(report["burst"], {
            "POST /api/speech 429": clients * 2, "POST /api/batch 429": clients * 2,
            "POST /api/voices 429": clients * 2, "GET /api/voices 200": clients * 2,
        })

    def test_prometheus_samples(self):
        def read(body):
            return metrics(httpx.Response(200, text=body, request=httpx.Request("GET", "http://test/api/metrics")))

        sample = 'requests_total{route="/api/speech",status="429"} 2\n'
        data = read('# TYPE requests_total counter\n' + sample +
                    'requests_total{status="200"} 100\nrequests_total{status="429"} 3\n')
        self.assertEqual(http_429_total(data), 5)
        for invalid in ("# empty", "garbage", sample * 2, sample.replace(" 2", " NaN")):
            with self.subTest(invalid=invalid), self.assertRaises(AssertionError):
                http_429_total(read(invalid))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.api, self.admin = self.enterContext(sandbox())
        # Avoid the normal lifespan, which would start downloading model weights.
        self.client = TestClient(self.api.app)
        self.addCleanup(self.client.close)

    def require(self, available, feature):
        if not available:
            reason = f"Pending server contract: {feature}"
            if os.environ.get("TTS5_STRICT") == "1":
                self.fail(reason)
            self.skipTest(reason)

    def create(self, name, **options):
        reply = self.client.post("/api/admin/keys", headers=self.admin,
                                 json={"client_id": name, **options})
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(reply.headers["Cache-Control"], "no-store")
        return {"X-API-Key": reply.json()["api_key"]}

    def speech(self, headers, text="Xin chào", **options):
        return self.client.post("/api/speech", headers=headers, json={
            "text": text, "voice": VOICE, "format": "wav", **options,
        })

    def test_rpm_and_revocation_are_per_client(self):
        one = self.create("one", rate_limit_rpm=1)
        two = self.create("two")
        self.assertEqual(self.speech(one).status_code, 200)
        blocked = self.client.get("/api/voices", headers={**one, "X-Client-ID": "two"})
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["code"], "rate_limit_exceeded")
        self.assertGreaterEqual(int(blocked.headers["Retry-After"]), 1)
        self.assertEqual(self.client.post("/api/admin/keys/one/revoke", headers=self.admin).status_code, 200)
        self.assertEqual(self.client.get("/api/voices", headers=one).status_code, 401)
        self.assertEqual(self.speech(two).status_code, 200)

    def test_rotate_key(self):
        self.require(hasattr(self.api.KEY_STORE, "rotate_key") or
                     ROTATE in self.api.app.openapi()["paths"], "rotate_key")
        previous = self.create("rotate", project="demo", rate_limit_rpm=9)
        path = ROTATE.format(client_id="rotate")
        self.assertEqual(self.client.post(path, headers=previous).status_code, 403)
        response = self.client.post(path, headers=self.admin)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        new = response.json()["api_key"]
        self.assertEqual(self.client.get("/api/voices", headers=previous).status_code, 401)
        self.assertEqual(self.client.get("/api/voices", headers={"X-API-Key": new}).status_code, 200)
        store = APIKeyStore(self.api.DATA)
        self.assertIsNone(store.authenticate(previous["X-API-Key"]))
        record = store.authenticate(new)
        self.assertEqual((record.client_id, record.project, record.rate_limit_rpm), ("rotate", "demo", 9))
        for key in (previous["X-API-Key"], new):
            self.assertFalse(key in store.path.read_text(encoding="utf-8"))
            self.assertFalse(key in self.client.get("/api/admin/keys", headers=self.admin).text)
        unknown = ROTATE.format(client_id="unknown")
        self.assertEqual(self.client.post(unknown, headers=self.admin).status_code, 404)

    def test_scopes(self):
        self.require("scopes" in self.api.CreateAPIKeyRequest.model_fields, "scopes")
        key = self.create("restricted", scopes=["speech"])
        self.assertEqual(self.speech(key).status_code, 200)
        self.assertEqual(self.client.get("/api/voices", headers=key).status_code, 403)
        response = self.client.post("/api/batch", headers=key, data={"text": "B", "voice": VOICE})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get("/api/voices", headers=self.create("other")).status_code, 200)

    def test_character_quota(self):
        self.require("quota_chars" in self.api.CreateAPIKeyRequest.model_fields, "quota_chars")
        key = self.create("small", quota_chars=3)
        self.assertEqual(self.speech(key, "Ấm").status_code, 200)
        self.assertEqual(self.speech(key, "á").status_code, 200)
        denied = self.speech(key, "a")
        self.assertEqual(denied.status_code, 429)
        self.assertEqual(denied.json()["code"], "quota_exceeded")
        self.assertEqual(self.speech(self.create("other", quota_chars=3), "Ấm").status_code, 200)

    def test_metrics(self):
        reader = self.create("reader")
        initial = self.client.get(METRICS, headers=reader)
        self.require(initial.status_code != 404, METRICS)
        before = http_429_total(metrics(initial))
        self.assertIn(self.client.get(METRICS).status_code, (401, 403))
        limited = self.create("limited", rate_limit_rpm=1)
        self.assertEqual(self.client.get("/api/voices", headers=limited).status_code, 200)
        self.assertEqual(self.client.get("/api/voices", headers=limited).status_code, 429)
        after = self.client.get(METRICS, headers=reader)
        self.assertGreater(http_429_total(metrics(after)), before)
        for secret in (reader, limited, self.admin):
            self.assertFalse(next(iter(secret.values())) in after.text)

    def test_speech_speed(self):
        self.require("speed" in self.api.SpeechRequest.model_fields, "speed")
        key = self.create("speech")
        for invalid in (0, -1):
            self.assertIn(self.speech(key, speed=invalid).status_code, (400, 422))

        def samples(**options):
            reply = self.speech(key, **options)
            self.assertEqual(reply.status_code, 200)
            with wave.open(io.BytesIO(reply.content)) as audio:
                self.assertEqual(audio.getframerate(), 48000)
                return audio.getnframes()

        normal = samples()
        self.assertEqual(samples(speed=1.0), normal)
        fast = samples(speed=1.5)
        self.assertGreater(fast, 0)
        self.assertLess(fast, normal)

    def srt_result(self, first_ms):
        # Each synthetic utterance is 50 ms. Leave a gap before the second cue.
        srt = (f"1\n00:00:00,000 --> 00:00:00,{first_ms:03}\nMột.\n\n"
               "2\n00:00:00,100 --> 00:00:00,200\nHai.\n")
        key = self.create(f"srt-{first_ms}")
        with patch.object(self.api.STATE.runtime.tts, "infer_stream",
                          side_effect=lambda *args, **kw: iter([FRAME])):
            reply = self.client.post("/api/batch", headers=key, data={"voice": VOICE},
                                     files={"file": ("clip.srt", srt.encode(), "text/plain")})
            self.assertEqual(reply.status_code, 202)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = self.client.get("/api/batch/" + reply.json()["id"], headers=key)
                self.assertEqual(status.status_code, 200)
                job = status.json()
                if job["state"] == "ready":
                    return key, job
                self.assertIn(job["state"], ("queued", "running"))
                time.sleep(0.02)
            self.fail("SRT batch timed out")

    def test_srt_clips_to_timeline(self):
        key, job = self.srt_result(10)
        result = self.client.get(job["result_url"], headers=key)
        self.assertEqual(result.status_code, 200)
        with wave.open(io.BytesIO(result.content)) as wav:
            self.assertEqual(wav.getnframes(), 9600)
            pcm = np.frombuffer(wav.readframes(9600), dtype="<i2")
        self.assertTrue(pcm[:480].all())
        self.assertFalse(pcm[480:4800].any())
        self.assertTrue(pcm[4800:7200].all())
        self.assertFalse(pcm[7200:].any())

    def test_overflow_cues(self):
        _, clipped = self.srt_result(10)
        self.require("overflow_cues" in clipped, "overflow_cues")
        self.assertEqual(clipped["overflow_cues"], 1)
        _, exact = self.srt_result(50)
        self.assertEqual(exact["overflow_cues"], 0)
