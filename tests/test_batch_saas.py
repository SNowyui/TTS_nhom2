"""Batch storage checks and opt-in PostgreSQL/Redis/MinIO integration tests."""
import hashlib
import hmac
import io
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import uuid4
import wave

import numpy as np

from app.batch import BatchConflict, BatchNotFound, parse_document
from app.storage import LocalStorage


class LocalStorageTests(unittest.TestCase):
    def test_store_download_and_delete(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            storage = LocalStorage(directory / "storage")
            source, download = directory / "source", directory / "download"
            source.write_bytes(b"test batch data")
            job_id = uuid4().hex
            key = f"job-{job_id}/result.wav"
            storage.put_file(key, source, "audio/wav")
            storage.download_file(key, download)
            self.assertEqual(download.read_bytes(), source.read_bytes())
            self.assertEqual(storage.presign_get(key, 300), f"/api/batch/{job_id}/result")
            storage.delete(key)
            self.assertFalse(storage.path(key).exists())
            with self.assertRaises(ValueError):
                storage.path("../source")


SERVICE_VARS = ("VIENEU_TTS3_TEST_DATABASE_URL", "VIENEU_TTS3_TEST_REDIS_URL", "VIENEU_TTS3_TEST_S3_ENDPOINT")


@unittest.skipUnless(all(os.getenv(var) for var in SERVICE_VARS), "requires the TTS-3 integration services")
class SaaSBatchTests(unittest.TestCase):
    def setUp(self):
        import boto3
        from botocore.config import Config
        from cryptography.fernet import Fernet
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo

        from app.batch_saas import BatchSaaSConfig

        database_url, redis_url, endpoint = (os.environ[var] for var in SERVICE_VARS)
        unique = "tts3-" + uuid4().hex
        schema = unique.replace("-", "_")
        with psycopg.connect(database_url) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def drop_schema():
            with psycopg.connect(database_url) as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

        self.addCleanup(drop_schema)
        dsn = make_conninfo(database_url, options=f"-csearch_path={schema}")
        migrations = Path(__file__).resolve().parents[1] / "migrations"
        with psycopg.connect(dsn) as db:
            for migration in sorted(migrations.glob("*.sql")):
                db.execute(migration.read_text(encoding="utf-8"))

        client = boto3.client("s3", endpoint_url=endpoint, config=Config(s3={"addressing_style": "path"}))
        client.create_bucket(Bucket=unique)

        def drop_bucket():
            objects = client.list_objects_v2(Bucket=unique).get("Contents", [])
            for item in objects:
                client.delete_object(Bucket=unique, Key=item["Key"])
            client.delete_bucket(Bucket=unique)
            client.close()

        self.addCleanup(drop_bucket)

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = BatchSaaSConfig(dsn, redis_url, endpoint, None, unique, 2, Fernet.generate_key().decode())
        self.queue = self._queue_for(redis_url)
        self.addCleanup(self.queue.close)
        self.addCleanup(self.queue._client.delete, self.queue.stream)

    def _queue_for(self, url):
        from app.queue import RedisBatchQueue

        return RedisBatchQueue(url, stream=f"queue:batch:{self.config.bucket}")

    def test_queued_job_remains_available_after_api_restart(self):
        from fastapi.testclient import TestClient

        from test_saas_stores import load_server

        config = self.config
        settings = {
            "VIENEU_DATABASE_URL": config.database_url,
            "VIENEU_REDIS_URL": config.redis_url,
            "VIENEU_S3_ENDPOINT": config.storage_endpoint,
            "VIENEU_S3_BUCKET": config.bucket,
            "VIENEU_S3_PUBLIC_ENDPOINT": "",
            "VIENEU_S3_PRESIGN_SECONDS": str(config.expires_seconds),
            "VIENEU_BATCH_WEBHOOK_KEY": "",
        }
        admin = {"X-Admin-Key": "test-admin"}
        runtime = Mock()
        runtime.resolve_voice.return_value = "preset"
        cache = self.queue._client

        def issue_key(client, client_id):
            issued = client.post("/api/admin/keys", headers=admin, json={"client_id": client_id, "plan_id": "pro"})
            self.assertEqual(issued.status_code, 201)
            return {"X-API-Key": issued.json()["api_key"]}

        def clear_limits(client_id):
            cache.delete(f"rl:{client_id}")
            for key in cache.scan_iter(match=f"quota:{client_id}:*"):
                cache.delete(key)

        with patch.dict(os.environ, settings), patch("app.batch_saas.RedisBatchQueue", side_effect=self._queue_for):
            first = load_server(self, **settings)
            with patch.object(first, "_load"), patch.object(first, "_ready", return_value=runtime):
                with TestClient(first.app) as api:
                    owner, other = (f"{config.bucket}-{suffix}" for suffix in ("owner", "other"))
                    self.addCleanup(clear_limits, owner)
                    self.addCleanup(clear_limits, other)
                    owner_key = issue_key(api, owner)
                    other_key = issue_key(api, other)
                    created = api.post("/api/batch", headers=owner_key, data={"text": "Xin chao.", "voice": "preset"})
                    self.assertEqual(created.status_code, 202)
                    self.assertEqual(created.json()["state"], "queued")
                    job_id = created.json()["id"]
                    messages = cache.xrange(self.queue.stream)
                    self.assertEqual([fields["job_id"] for _, fields in messages], [job_id])

            second = load_server(self, **settings)
            path = f"/api/batch/{job_id}"
            with patch.object(second, "_load"), TestClient(second.app) as restarted:
                saved = restarted.get(path, headers=owner_key)
                self.assertEqual(saved.status_code, 200)
                self.assertEqual((saved.json()["id"], saved.json()["state"]), (job_id, "queued"))
                self.assertEqual(restarted.get(path, headers=other_key).status_code, 404)
                self.assertEqual(restarted.get(path + "/result", headers=other_key).status_code, 404)
                self.assertEqual(restarted.delete(path, headers=other_key).status_code, 404)
                cancelled = restarted.delete(path, headers=owner_key)
                self.assertEqual(cancelled.status_code, 202)
                self.assertEqual(cancelled.json()["state"], "cancelled")

    def test_recover_cancel_and_refresh(self):
        import psycopg

        from app.batch_saas import SaaSBatchManager
        from app.queue import QueueUnavailable
        from worker import BatchWorker

        root, config, queue = self.root, self.config, self.queue
        with patch("app.batch_saas.RedisBatchQueue", side_effect=self._queue_for):
            first = SaaSBatchManager(root / "first", 2, config)
            second = SaaSBatchManager(root / "second", 2, config)
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        doc = parse_document(io.BytesIO(b"1\n00:00:00,000 --> 00:00:00,150\nXin chao\n"), "a.srt", None)

        with patch.object(first.queue, "enqueue", side_effect=QueueUnavailable("test outage")):
            job = first.start("owner", doc, "preset", "wav", audio_format="wav", japanese=False,
                              webhook_url="https://callback.example", webhook_secret="test-secret")
        pending = first.start("owner", doc, "preset", "wav", audio_format="wav", japanese=False,
                              webhook_url=None, webhook_secret=None)
        self.assertEqual(first.cancel(pending["id"], "owner")["state"], "cancelled")
        first.close()
        with self.assertRaises(BatchNotFound):
            second.status(job["id"], "different-tenant")
        with self.assertRaises(BatchNotFound):
            second.cancel(job["id"], "different-tenant")
        with self.assertRaises(BatchNotFound):
            second.borrow_result(job["id"], "different-tenant")

        # A worker that died holding a lease must not be able to commit its result.
        self.assertIsNotNone(second.store.claim(job["id"], "dead-worker"))
        with psycopg.connect(config.database_url) as db:
            db.execute("UPDATE batch_jobs SET lease_until = now() - interval '1 second' WHERE id = %s", (job["id"],))
        self.assertIsNone(second.store.finish(job["id"], "dead-worker", "error", None, "late write"))

        running = threading.Event()

        class RuntimeStub:
            def iter_audio(self, text, _voice, cancel):
                if text.startswith("Wait here"):
                    running.set()
                    cancel.wait(10)
                yield np.zeros(480, dtype=np.float32)

        worker = BatchWorker(root / "worker", second.store, queue, config.storage(),
                             lambda _japanese: RuntimeStub(), cipher=config.cipher())
        callback = self.enterContext(patch("worker.post_webhook", side_effect=[503, 204]))
        thread = threading.Thread(target=worker.run, daemon=True)
        thread.start()

        def stop_worker():
            worker.stop.set()
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive())

        self.addCleanup(stop_worker)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            ready = second.status(job["id"], "owner")
            if ready["state"] == "ready" and callback.call_count >= 2:
                break
            time.sleep(0.1)
        self.assertEqual(ready["state"], "ready")
        self.assertEqual(ready["expires_in"], 2)
        self.assertEqual(callback.call_count, 2)
        self.assertEqual(callback.call_args_list[0], callback.call_args_list[1])
        _, body, headers, _ = callback.call_args.args
        signature = hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-VieNeu-Signature"], f"sha256={signature}")

        url = second.status(job["id"], "owner")["result_url"]
        with urlopen(url, timeout=5) as response, wave.open(io.BytesIO(response.read())) as wav:
            self.assertEqual(wav.getframerate(), 48000)
        time.sleep(3)
        with self.assertRaises(HTTPError) as expired:
            urlopen(url, timeout=5).close()
        self.assertEqual(expired.exception.code, 403)
        new_url = second.status(job["id"], "owner")["result_url"]
        with urlopen(new_url, timeout=5) as response:
            self.assertEqual(response.status, 200)
        with self.assertRaises(BatchConflict):
            second.cancel(job["id"], "owner")

        active = second.start("owner", parse_document(None, None, "Wait here."), "preset", "zip",
                              audio_format="wav", japanese=False, webhook_url=None, webhook_secret=None)
        self.assertTrue(running.wait(5))
        self.assertTrue(second.cancel(active["id"], "owner")["cancel_requested"])
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            state = second.status(active["id"], "owner")["state"]
            if state == "cancelled":
                break
            time.sleep(0.1)
        self.assertEqual(state, "cancelled")
