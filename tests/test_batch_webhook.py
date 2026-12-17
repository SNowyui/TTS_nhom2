"""Regression tests for Batch webhook payloads, signing and delivery."""
from datetime import datetime, timedelta
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from queue import Queue
import tempfile
import threading
import unittest
from unittest.mock import Mock

import numpy as np

from app.backend import Backend, Runtime
from app.batch import BatchManager, Document, Segment, _deliver_webhook


WEBHOOK_SECRET = "tts5-test-secret"
CALLBACK_PATH = "/batch-callback"


class BatchWebhookTests(unittest.TestCase):
    def receiver(self, *statuses):
        requests = Queue()
        responses = iter(statuses)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(next(responses, 204))
                self.send_header("Content-Length", "0")
                self.end_headers()
                requests.put((self.path, self.headers, body))

            def log_message(self, _format, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True,
        )
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}{CALLBACK_PATH}", requests

    def start_batch(self, url, *, failure=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        batches = BatchManager(Path(directory.name), capacity=1, webhook_timeout=2)
        self.addCleanup(batches.close)
        runtime = Runtime(Backend("onnx", "cpu", "fp32", "test"))
        runtime.tts = Mock()
        runtime.tts.infer_stream.return_value = iter([np.zeros(8, dtype=np.float32)])
        runtime.tts.infer_stream.side_effect = failure
        document = Document("txt", [Segment(1, "Xin chào.")])
        job = batches.start(runtime, document, "voice", "wav",
                            webhook_url=url, webhook_secret=WEBHOOK_SECRET)
        return job["id"]

    def assert_signed_callback(self, request, *, job_id, state, result_url, error):
        path, headers, body = request
        self.assertEqual(path, CALLBACK_PATH)
        self.assertEqual(headers.get("Content-Type"), "application/json")
        digest = hmac.new(WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
        self.assertEqual(headers.get("X-VieNeu-Signature"), f"sha256={digest}")
        payload = json.loads(body)
        timestamp = datetime.fromisoformat(payload.pop("timestamp"))
        self.assertEqual(timestamp.utcoffset(), timedelta(0))
        self.assertEqual(payload, {
            "job_id": job_id,
            "state": state,
            "result_url": result_url,
            "error": error,
        })

    def test_ready_batch_sends_signed_result_url(self):
        url, requests = self.receiver(204)
        job_id = self.start_batch(url)
        self.assert_signed_callback(
            requests.get(timeout=5), job_id=job_id, state="ready",
            result_url=f"/api/batch/{job_id}/result", error=None,
        )

    def test_failed_batch_sends_signed_error_and_no_result_url(self):
        url, requests = self.receiver(204)
        failure = RuntimeError("Không thể tổng hợp.")
        with self.assertLogs("vieneu.app", level="ERROR"):
            job_id = self.start_batch(url, failure=failure)
            request = requests.get(timeout=5)
        self.assert_signed_callback(
            request, job_id=job_id, state="error", result_url=None,
            error=f"RuntimeError: {failure}",
        )

    def test_delivery_retries_503_with_same_body_and_signature(self):
        url, requests = self.receiver(503, 204)
        body = b'{"job_id":"retry-test","state":"ready"}'
        digest = hmac.new(WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
        headers = {"Content-Type": "application/json", "X-VieNeu-Signature": f"sha256={digest}"}

        _deliver_webhook("retry-test", url, body, headers, 2, threading.Event())

        for _ in range(2):
            path, received_headers, received_body = requests.get(timeout=5)
            self.assertEqual(path, CALLBACK_PATH)
            self.assertEqual(received_body, body)
            self.assertEqual(received_headers.get("Content-Type"), headers["Content-Type"])
            self.assertEqual(received_headers.get("X-VieNeu-Signature"), headers["X-VieNeu-Signature"])
        self.assertTrue(requests.empty())
