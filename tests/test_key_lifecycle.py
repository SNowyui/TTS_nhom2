"""Regressions for key rotation, scopes and character quota admission."""
import asyncio
import json
import os
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient

from app import server
from app.auth import APIKeyStore, APIKeyStoreUnavailable, ClientRecord, DEFAULT_SCOPES, hash_api_key
from app.rate_limit import RateLimiter
from app.usage import CharacterQuotaExceeded, Usage, UsageMiddleware, UsageStore


class KeyStoreTests(unittest.TestCase):
    def test_existing_store_keeps_permissions_and_rotates_without_storing_raw_key(self):
        with TemporaryDirectory() as folder:
            data = Path(folder)
            path = data / "api_keys.json"
            old_key = "test-existing-key"
            path.write_text(json.dumps([{
                "key_hash": hash_api_key(old_key),
                "client_id": "existing",
                "project": "test",
                "status": "active",
                "rate_limit_rpm": 12,
                "created_at": "test-date",
            }]), encoding="utf-8")
            store = APIKeyStore(data)
            client = store.authenticate(old_key)
            self.assertEqual(client.scopes, DEFAULT_SCOPES)
            self.assertIsNone(client.daily_char_quota)
            self.assertIsNone(client.monthly_char_quota)

            new_key, record = store.rotate_key("existing")
            self.assertNotEqual(new_key, old_key)
            self.assertEqual(record["created_at"], "test-date")
            self.assertEqual(record["rate_limit_rpm"], 12)
            restarted = APIKeyStore(data)
            self.assertIsNone(restarted.authenticate(old_key))
            self.assertEqual(restarted.authenticate(new_key), client)
            self.assertNotIn(new_key, path.read_text(encoding="utf-8"))
            self.assertNotIn("api_key", restarted.list_keys()[0])

    def test_failed_rotation_leaves_the_existing_key_usable(self):
        with TemporaryDirectory() as folder:
            store = APIKeyStore(Path(folder))
            key, _ = store.create_key("client")
            before = store.path.read_bytes()
            with patch.object(Path, "replace", side_effect=OSError("write failed")):
                with self.assertRaises(APIKeyStoreUnavailable):
                    store.rotate_key("client")
            self.assertIsNotNone(store.authenticate(key))
            self.assertEqual(store.path.read_bytes(), before)


class LimitTests(unittest.TestCase):
    def test_rate_limiter_removes_expired_buckets_for_other_clients(self):
        limiter = RateLimiter(window_seconds=10)
        with patch("app.rate_limit.time.time", side_effect=[100, 108, 111]):
            limiter.check("expired", 2)
            limiter.check("still-active", 2)
            limiter.check("new", 2)
        self.assertEqual(set(limiter._buckets), {"still-active", "new"})

    def test_daily_and_monthly_quotas_use_utc_calendar_boundaries(self):
        jan31 = datetime(2026, 1, 31, 17, tzinfo=timezone.utc).timestamp()
        feb1 = datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp()
        feb2 = datetime(2026, 2, 2, tzinfo=timezone.utc).timestamp()
        mar1 = datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp()
        client = ClientRecord("client", "test", "active", 60, "test",
                              daily_char_quota=4, monthly_char_quota=6)
        with TemporaryDirectory() as folder, patch("app.usage.time.time", return_value=feb2):
            store = UsageStore(Path(folder) / "usage.db")
            store.record(jan31, "client", "/api/speech", 200, 1, Usage(3))
            with self.assertRaises(CharacterQuotaExceeded) as monthly:
                store.reserve_quota(client, Usage(4, started_at=jan31))
            self.assertEqual((monthly.exception.period, monthly.exception.reset_at), ("monthly", feb1))

            first = Usage(4, started_at=feb1)
            store.reserve_quota(client, first)
            store.record(feb1, "client", "/api/speech", 200, 1, first)
            with self.assertRaises(CharacterQuotaExceeded) as daily:
                store.reserve_quota(client, Usage(1, started_at=feb1))
            self.assertEqual((daily.exception.period, daily.exception.reset_at), ("daily", feb2))

            another = Usage(2, started_at=feb2)
            store.reserve_quota(client, another)
            store.record(feb2, "client", "/api/speech", 200, 1, another)
            with self.assertRaises(CharacterQuotaExceeded) as february:
                store.reserve_quota(client, Usage(1, started_at=feb2))
            self.assertEqual((february.exception.period, february.exception.reset_at), ("monthly", mar1))


class QuotaCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelling_stream_returns_its_reserved_characters(self):
        with TemporaryDirectory() as folder:
            store = UsageStore(Path(folder) / "usage.db")
            client = ClientRecord("client", "test", "active", 60, "test", daily_char_quota=5)
            streaming = asyncio.Event()

            async def partial_stream(scope, receive, send):
                usage = scope["state"]["usage"]
                usage.text_chars = 5
                await asyncio.to_thread(store.reserve_quota, client, usage)
                await send({"type": "http.response.start", "status": 200})
                await send({"type": "http.response.body", "body": b"pcm", "more_body": True})
                streaming.set()
                await asyncio.Event().wait()

            async def send(message):
                pass

            scope = {"type": "http", "method": "POST", "path": "/api/speech",
                     "state": {"client_id": "client"}}
            middleware = UsageMiddleware(partial_stream, store)
            request = asyncio.create_task(middleware(scope, None, send))
            try:
                await asyncio.wait_for(streaming.wait(), timeout=3)
            finally:
                request.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await request

            store.reserve_quota(client, Usage(5))
            totals = store.summary("client", None, None)
            self.assertEqual((totals["total_calls"], totals["total_chars"], totals["error_rate"]), (1, 0, 1))


class KeyPolicyAPITests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        spec = spec_from_file_location("app._key_policy_server", server.__file__)
        self.api = module_from_spec(spec)
        sys.modules[spec.name] = self.api
        self.addCleanup(sys.modules.pop, spec.name)
        with patch.dict(os.environ, VIENEU_MODE="server", VIENEU_DATA_DIR=directory.name,
                        VIENEU_API_KEY="", VIENEU_ADMIN_KEY="test-admin"):
            spec.loader.exec_module(self.api)
        self.api.STATE.state = "ready"
        self.api.STATE.runtime = Mock()
        self.api.STATE.runtime.load_seconds = 0.1
        self.api.STATE.runtime.voice_library_error = None
        self.api.STATE.runtime.voices.return_value = []
        self.api.STATE.runtime.resolve_voice.return_value = "test-voice"
        self.samples = np.zeros(8, dtype=np.float32)
        self.api.STATE.runtime.synth.return_value = self.samples
        self.client = TestClient(self.api.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.admin = {"X-Admin-Key": "test-admin"}

    def issue(self, **fields):
        response = self.client.post("/api/admin/keys", headers=self.admin,
                                    json={"client_id": "client", **fields})
        self.assertEqual(response.status_code, 201, response.text)
        return {"X-API-Key": response.json()["api_key"]}

    def speech(self, headers, text="hello"):
        return self.client.post("/api/speech", headers=headers, json={
            "text": text, "voice": "test-voice", "stream": False,
        })

    def test_rotate_requires_admin_and_preserves_client_rate_limit(self):
        old_key = self.issue(scopes=["tts"], daily_char_quota=20, rate_limit_rpm=2)
        route = "/api/admin/keys/client/rotate"
        self.assertEqual(self.client.post(route, headers=old_key).status_code, 403)
        self.assertEqual(self.client.get("/api/status", headers=old_key).status_code, 200)
        refreshed = self.client.post(route, headers=self.admin)
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.headers["Cache-Control"], "no-store")
        self.assertEqual(refreshed.json()["scopes"], ["tts"])
        self.assertEqual(refreshed.json()["daily_char_quota"], 20)
        self.assertEqual(self.client.get("/api/status", headers=old_key).status_code, 401)
        new_key = {"X-API-Key": refreshed.json()["api_key"]}
        self.assertEqual(self.client.get("/api/status", headers=new_key).status_code, 200)
        limited = self.client.get("/api/status", headers=new_key)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.json()["code"], "rate_limit_exceeded")
        self.assertEqual(self.client.post("/api/admin/keys/client/revoke", headers=self.admin).status_code, 200)
        self.assertEqual(self.client.post(route, headers=self.admin).status_code, 409)

    def test_tts_scope_allows_speech_and_protects_batch_and_voice_mutations(self):
        key = self.issue(scopes=["tts"])
        self.assertEqual(self.speech(key).status_code, 200)
        for method, path, scope in [
            ("POST", "/api/batch", "batch"),
            ("GET", "/api/batch/test/result", "batch"),
            ("POST", "/api/voices", "voices:clone"),
            ("PATCH", "/api/voices/test", "voices:clone"),
            ("DELETE", "/api/voices/test", "voices:clone"),
        ]:
            with self.subTest(method=method, path=path):
                denied = self.client.request(method, path, headers=key)
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(denied.json()["required_scope"], scope)

    def test_batch_and_speech_share_character_quota_after_rotation(self):
        key = self.issue(daily_char_quota=5)
        manager = self.api.app.state.batches = Mock()
        manager.start.return_value = {"id": "test"}
        created = self.client.post("/api/batch", headers=key,
                                   data={"text": "hello", "voice": "test-voice"})
        self.assertEqual(created.status_code, 202)
        rotated = self.client.post("/api/admin/keys/client/rotate", headers=self.admin)
        self.assertEqual(rotated.status_code, 200)
        blocked = self.speech({"X-API-Key": rotated.json()["api_key"]}, "a")
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["code"], "character_quota_exceeded")
        self.assertEqual(blocked.json()["period"], "daily")
        self.assertGreater(int(blocked.headers["Retry-After"]), 0)
        self.api.STATE.runtime.synth.assert_not_called()

    def test_quota_counts_running_requests_and_releases_failed_work(self):
        key = self.issue(daily_char_quota=5)
        running = threading.Event()
        release = threading.Event()

        def fail_after_wait(*args):
            running.set()
            if not release.wait(5):
                raise AssertionError("test did not release synthesis")
            raise RuntimeError("synthetic inference error")

        model = self.api.STATE.runtime
        model.synth.side_effect = fail_after_wait
        with ThreadPoolExecutor(max_workers=1) as workers:
            active = workers.submit(self.speech, key)
            try:
                self.assertTrue(running.wait(3))
                refused = self.speech(key, "a")
                self.assertEqual(refused.status_code, 429)
                self.assertEqual(refused.json()["code"], "character_quota_exceeded")
            finally:
                release.set()
            self.assertEqual(active.result(timeout=5).status_code, 500)
        model.synth.side_effect = None
        self.assertEqual(self.speech(key).status_code, 200)
