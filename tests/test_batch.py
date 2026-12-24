"""Regressions for batch cancellation and background delivery."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from app.backend import Backend, Runtime
from app.batch import BatchManager, Document, Segment


class BatchCancellationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.batches = BatchManager(Path(directory.name), capacity=2)
        self.addCleanup(self.batches.close)
        self.runtime = Runtime(Backend("onnx", "cpu", "fp32", "test"))
        self.runtime.tts = Mock()
        self.document = Document("txt", [Segment(1, "Xin chào.")])

    def wait_for_state(self, job_id, expected):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.batches.status(job_id)["state"] == expected:
                return
            time.sleep(0.01)
        self.fail(f"Batch did not reach {expected}: {self.batches.status(job_id)}")

    def test_srt_without_overflow(self):
        document = Document(
            "srt",
            [
                Segment(
                    1,
                    "Xin chào.",
                    start_ms=0,
                    end_ms=1000,
                )
            ],
        )

        def fake_audio(text, voice, cancel):
            yield np.zeros(4800, dtype=np.float32)

        with patch.object(
            self.runtime,
            "iter_audio",
            side_effect=fake_audio,
        ):
            job = self.batches.start(
                self.runtime,
                document,
                "voice",
                "wav",
            )

            self.wait_for_state(job["id"], "ready")
            status = self.batches.status(job["id"])

            self.assertIn("overflow_cues", status)
            self.assertEqual(status["overflow_cues"], 0)

    def test_srt_with_overflow(self):
        document = Document(
            "srt",
            [
                Segment(
                    1,
                    "Xin chào Việt Nam.",
                    start_ms=0,
                    end_ms=50,
                )
            ],
        )

        def fake_audio(text, voice, cancel):
            yield np.zeros(4800, dtype=np.float32)

        with patch.object(
            self.runtime,
            "iter_audio",
            side_effect=fake_audio,
        ):
            job = self.batches.start(
                self.runtime,
                document,
                "voice",
                "wav",
            )

            self.wait_for_state(job["id"], "ready")
            status = self.batches.status(job["id"])

            self.assertIn("overflow_cues", status)
            self.assertEqual(status["overflow_cues"], 1)

    def test_cancelled_waiter_leaves_the_queue_without_using_the_engine(self):
        with self.runtime._guard():
            first = self.batches.start(self.runtime, self.document, "voice", "wav")["id"]
            self.wait_for_state(first, "running")
            queued = self.batches.start(self.runtime, self.document, "voice", "wav")["id"]
            self.assertEqual(self.batches.cancel(queued)["state"], "cancelled")
            self.batches.cancel(first)
            self.wait_for_state(first, "cancelled")
        self.runtime.tts.infer_stream.assert_not_called()

    def test_running_batch_releases_guard_after_cancelled_chunk(self):
        started = threading.Event()
        complete_chunk = threading.Event()
        generator_closed = threading.Event()
        self.addCleanup(complete_chunk.set)

        def infer_stream(text, voice):
            try:
                started.set()
                if not complete_chunk.wait(2):
                    raise RuntimeError("test did not release the active chunk")
                yield np.zeros(8, dtype=np.float32)
            finally:
                generator_closed.set()

        self.runtime.tts.infer_stream.side_effect = infer_stream
        job_id = self.batches.start(self.runtime, self.document, "voice", "wav")["id"]
        self.assertTrue(started.wait(2))
        self.batches.cancel(job_id)
        complete_chunk.set()
        self.wait_for_state(job_id, "cancelled")
        self.assertTrue(generator_closed.is_set())
        self.assertTrue(self.runtime._cpu_lock.acquire(timeout=0.2))
        self.runtime._cpu_lock.release()

    def test_slow_webhook_does_not_block_the_batch_worker(self):
        delivery_started = threading.Event()
        finish_delivery = threading.Event()
        self.runtime.tts.infer_stream.side_effect = lambda text, voice: iter([np.zeros(8, dtype=np.float32)])

        def deliver(*args):
            delivery_started.set()
            finish_delivery.wait(4)

        with patch("app.batch._deliver_webhook", side_effect=deliver):
            try:
                first = self.batches.start(
                    self.runtime, self.document, "voice", "wav", webhook_url="http://localhost/callback",
                )["id"]
                self.assertTrue(delivery_started.wait(2))
                self.wait_for_state(first, "ready")
                second = self.batches.start(self.runtime, self.document, "voice", "wav")["id"]
                self.wait_for_state(second, "ready")
            finally:
                finish_delivery.set()
