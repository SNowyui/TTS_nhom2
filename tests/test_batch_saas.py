"""Batch storage checks and an opt-in PostgreSQL/Redis/MinIO integration test."""
import hashlib
import hmac
import io
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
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
    def test_recover_cancel_and_refresh(self):
        import boto3
        from botocore.config import Config
        from cryptography.fernet import Fernet
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo

        from app.batch_saas import BatchSaaSConfig, SaaSBatchManager
        from app.queue import QueueUnavailable, RedisBatchQueue
        from worker import BatchWorker

        database_url, redis_url, endpoint = (os.environ[var] for var in SERVICE_VARS)
        unique = "tts3-" + uuid4().hex
        schema = unique.replace("-", "_")
        with psycopg.connect(database_url) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def drop_schema():
            with psycopg.connect(database_url) as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

        self.addCleanup(drop_schema)
        database_url = make_conninfo(database_url, options=f"-csearch_path={schema}")
        with psycopg.connect(database_url) as db:
            db.execute((Path(__file__).resolve().parents[1] / "migrations/003_batch_jobs.sql").read_text())

        client = boto3.client("s3", endpoint_url=endpoint, config=Config(s3={"addressing_style": "path"}))
        client.create_bucket(Bucket=unique)

        def drop_bucket():
            objects = client.list_objects_v2(Bucket=unique).get("Contents", [])
            for item in objects:
                client.delete_object(Bucket=unique, Key=item["Key"])
            client.delete_bucket(Bucket=unique)
            client.close()

        self.addCleanup(drop_bucket)

        def queue_for(url):
            return RedisBatchQueue(url, stream=f"queue:batch:{unique}")

        queue = queue_for(redis_url)
        self.addCleanup(queue.close)
        self.addCleanup(queue._client.delete, queue.stream)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = BatchSaaSConfig(database_url, redis_url, endpoint, None, unique, 2, Fernet.generate_key().decode())
        with patch("app.batch_saas.RedisBatchQueue", side_effect=queue_for):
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
        with psycopg.connect(database_url) as db:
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
