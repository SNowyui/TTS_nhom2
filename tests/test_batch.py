"""Regressions for releasing the shared CPU lock when a batch is cancelled."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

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
