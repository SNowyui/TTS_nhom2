import tempfile
import unittest
from pathlib import Path

from app.auth import APIKeyStore
from app.rate_limit import RateLimiter
from app.server import CpuQueueLimiter


class TTS1Tests(unittest.TestCase):

    def test_create_and_revoke_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = APIKeyStore(Path(tmp))

            key, record = store.create_key("client-a")

            self.assertEqual(record["client_id"], "client-a")
            self.assertIsNotNone(store.authenticate(key))

            store.revoke_key("client-a")
            self.assertIsNone(store.authenticate(key))

    def test_api_key_is_not_stored_as_plaintext(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = APIKeyStore(Path(tmp))

            key, _ = store.create_key("client-a")
            content = store.path.read_text(encoding="utf-8")

            self.assertNotIn(key, content)
            self.assertIn("key_hash", content)

    def test_api_key_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = APIKeyStore(Path(tmp))
            key, _ = store.create_key("client-a")

            reloaded = APIKeyStore(Path(tmp))

            self.assertIsNotNone(reloaded.authenticate(key))

    def test_legacy_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = APIKeyStore(
                Path(tmp),
                legacy_api_key="legacy-test-key",
            )

            client = store.authenticate("legacy-test-key")

            self.assertIsNotNone(client)
            self.assertEqual(client.client_id, "legacy")

    def test_rate_limit_per_client(self):
        limiter = RateLimiter()

        self.assertTrue(limiter.check("client-a", 2).allowed)
        self.assertTrue(limiter.check("client-a", 2).allowed)
        self.assertFalse(limiter.check("client-a", 2).allowed)

        self.assertTrue(limiter.check("client-b", 2).allowed)

    def test_cpu_queue_release(self):
        queue = CpuQueueLimiter(0)

        lease = queue.try_acquire()

        self.assertIsNotNone(lease)
        self.assertIsNone(queue.try_acquire())

        lease.release()

        next_lease = queue.try_acquire()
        self.assertIsNotNone(next_lease)
        next_lease.release()
    def test_admin_api_integration(self):
        import os
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            env = dict(
                os.environ,
                VIENEU_MODE="server",
                VIENEU_DATA_DIR=tmp,
                VIENEU_API_KEY="",
                VIENEU_ADMIN_KEY="test-admin",
                VIENEU_DEFAULT_RPM="60",
            )

            script = """
from fastapi.testclient import TestClient
from app.server import app

client = TestClient(app)
admin = {"X-Admin-Key": "test-admin"}

assert client.get("/api/admin/keys").status_code == 403
assert client.get("/api/status").status_code == 401

response = client.post(
    "/api/admin/keys",
    headers=admin,
    json={
        "client_id": "client-a",
        "rate_limit_rpm": 1
    }
)
assert response.status_code == 201, response.text

key = response.json()["api_key"]
headers = {"X-API-Key": key}

response = client.get("/api/admin/keys", headers=admin)
assert response.status_code == 200
assert key not in response.text

assert client.get("/api/status", headers=headers).status_code == 200

response = client.get("/api/status", headers=headers)
assert response.status_code == 429
assert "Retry-After" in response.headers

response = client.post(
    "/api/admin/keys/client-a/revoke",
    headers=admin
)
assert response.status_code == 200
assert client.get("/api/status", headers=headers).status_code == 401
"""

            result = subprocess.run(
                [sys.executable, "-c", script],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )

            self.assertEqual(result.returncode, 0, result.stderr)


    def test_batch_holds_and_releases_cpu_slots(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.batch import BatchManager

        with tempfile.TemporaryDirectory() as tmp:
            queue = CpuQueueLimiter(1)
            manager = BatchManager(Path(tmp), capacity=2)

            started = threading.Event()
            finish = threading.Event()

            def fake_render(*args):
                started.set()
                finish.wait(5)

            document = SimpleNamespace(
                format="txt",
                segments=[SimpleNamespace(text="test")],
            )

            try:
                with patch.object(
                    manager, "_render", side_effect=fake_render
                ):
                    first = queue.try_acquire()

                    job1 = manager.start(
                        object(),
                        document,
                        "test",
                        "wav",
                        release_cpu_slot=first.release,
                    )

                    self.assertTrue(started.wait(3))

                    second = queue.try_acquire()

                    job2 = manager.start(
                        object(),
                        document,
                        "test",
                        "wav",
                        release_cpu_slot=second.release,
                    )

                    self.assertIsNone(queue.try_acquire())

                    manager.cancel(job2["id"])

                    available = queue.try_acquire()
                    self.assertIsNotNone(available)
                    available.release()

                    manager.cancel(job1["id"])

            finally:
                finish.set()
                manager.close()

            lease = queue.try_acquire()
            self.assertIsNotNone(lease)
            lease.release()
    def test_corrupt_api_key_store_fails_closed(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.auth import APIKeyStore

        for content in (
            "{broken json",
            "{}",
            '[{"key_hash": "invalid"}]',
        ):
            with self.subTest(content=content):
                with TemporaryDirectory() as directory:
                    path = Path(directory) / "api_keys.json"
                    path.write_text(
                        content,
                        encoding="utf-8",
                    )

                    with self.assertRaises(RuntimeError):
                        APIKeyStore(Path(directory))

                    self.assertEqual(
                        path.read_text(encoding="utf-8"),
                        content,
                    )
if __name__ == "__main__":
    unittest.main()