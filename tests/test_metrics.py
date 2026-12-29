"""Regressions for server metrics and non-streaming speech headers."""
import os
import sys
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient

from app import server
from app.metrics import MAX_CLIENT_IDS, Metrics
from app.backend import SAMPLE_RATE


class MetricsTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        spec = spec_from_file_location("app._metrics_server", server.__file__)
        self.api = module_from_spec(spec)
        sys.modules[spec.name] = self.api
        self.addCleanup(sys.modules.pop, spec.name)
        with patch.dict(os.environ, VIENEU_MODE="server", VIENEU_DATA_DIR=directory.name,
                        VIENEU_API_KEY="test-key", VIENEU_ADMIN_KEY="test-admin"):
            spec.loader.exec_module(self.api)
        self.api.STATE.state = "ready"
        self.api.STATE.runtime = Mock()
        self.api.STATE.runtime.synth.return_value = np.zeros(4800, dtype=np.float32)
        self.client = TestClient(
            self.api.app,
            headers={"X-API-Key": "test-key"},
            raise_server_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.admin = {"X-Admin-Key": "test-admin"}

    def test_metrics_endpoint_formats_and_admin_authorization(self):
        self.assertEqual(self.client.get("/api/metrics").status_code, 403)

        with patch.object(self.api, "_valid_admin_key", wraps=self.api._valid_admin_key) as check_key:
            prometheus = self.client.get("/api/metrics", headers=self.admin)
        self.assertEqual(prometheus.status_code, 200)
        self.assertTrue(prometheus.headers["content-type"].startswith("text/plain"))
        self.assertIn("# TYPE http_requests_total counter", prometheus.text)
        check_key.assert_called_once_with(b"test-admin")

        json_response = self.client.get(
            "/api/metrics?format=json", headers=self.admin,
        )
        self.assertEqual(json_response.status_code, 200)
        self.assertEqual(json_response.json()["batch_jobs_by_status"]["queued"], 0)

        accepted_json = self.client.get(
            "/api/metrics",
            headers={**self.admin, "Accept": "application/json"},
        )
        self.assertEqual(accepted_json.status_code, 200)
        self.assertIn("latency_by_endpoint", accepted_json.json())

    def test_non_streaming_speech_reports_inference_and_audio_duration(self):
        response = self.client.post(
            "/api/speech",
            json={"text": "hello", "voice": "test-voice", "stream": False, "format": "pcm"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertGreaterEqual(float(response.headers["X-Inference-Seconds"]), 0)
        self.assertAlmostEqual(
            float(response.headers["X-Audio-Duration"]),
            len(response.content) / (SAMPLE_RATE * 2),
        )

    def test_batch_job_status_counts_follow_transitions(self):
        metrics = Metrics()
        metrics.record_batch_job_transition(None, "queued")
        self.assertEqual(metrics.snapshot()["batch_jobs_by_status"]["queued"], 1)

        metrics.record_batch_job_transition("queued", "running")
        metrics.record_batch_job_transition("running", "ready")
        statuses = metrics.snapshot()["batch_jobs_by_status"]
        self.assertEqual(statuses["queued"], 0)
        self.assertEqual(statuses["running"], 0)
        self.assertEqual(statuses["ready"], 1)

        metrics.record_batch_job_transition("ready", None)
        self.assertEqual(metrics.snapshot()["batch_jobs_by_status"]["ready"], 0)

    def test_excess_client_ids_share_the_other_bucket(self):
        metrics = Metrics()
        for index in range(MAX_CLIENT_IDS + 1):
            metrics.record_request("/api/status", 200, f"client-{index}", 0.01)

        requests = metrics.snapshot()["requests"]
        self.assertEqual(len(requests), MAX_CLIENT_IDS + 1)
        other = next(item for item in requests if item["client_id"] == "other")
        self.assertEqual(other["count"], 1)

    def test_prometheus_can_omit_client_id_labels_without_changing_json(self):
        metrics = Metrics(include_client_id_label=False)
        metrics.record_request("/api/speech", 200, "client-a", 0.1)
        metrics.record_request("/api/speech", 200, "client-b", 0.2)
        metrics.record_request("/api/speech", 429, "client-a", 0.1)
        metrics.record_request("/api/speech", 429, "client-b", 0.2)

        prometheus = metrics.to_prometheus()
        self.assertNotIn("client_id=", prometheus)
        self.assertIn(
            'http_requests_total{endpoint="/api/speech",status_code="200"} 2',
            prometheus,
        )
        self.assertIn(
            'http_requests_429_total{endpoint="/api/speech"} 2',
            prometheus,
        )

        snapshot = metrics.snapshot()
        self.assertEqual(
            {item["client_id"] for item in snapshot["requests"]},
            {"client-a", "client-b"},
        )


if __name__ == "__main__":
    unittest.main()
