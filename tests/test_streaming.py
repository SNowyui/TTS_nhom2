"""Streaming lifecycle tests: an abandoned consumer must never keep the lock.

The bug these cover: the CPU engine lock used to live inside a generator that
the HTTP layer iterates, so when a client vanished mid-stream (Stop button,
reloaded tab, dropped connection) the generator stayed suspended and every later
request waited forever. A real engine is not needed -- the failure is in the
stream lifecycle, and a fake one reproduces it in milliseconds.

    python -m unittest discover -s tests -v
"""
import asyncio
import time
import unittest
from unittest.mock import patch

import numpy as np

from app.backend import Backend, Runtime
from app.server import _PcmResponse, _pcm_stream

CHUNK_SAMPLES = 64
PCM_BYTES = CHUNK_SAMPLES * 2  # int16


class FakeEngine:
    """N chunks of silence, optional failure, no model."""

    def __init__(self, chunks=6, delay=0.01, fail_at=None):
        self.chunks = chunks
        self.delay = delay
        self.fail_at = fail_at

    def infer_stream(self, text, voice):
        for i in range(self.chunks):
            time.sleep(self.delay)
            if self.fail_at == i:
                raise RuntimeError("engine exploded")
            yield np.full(CHUNK_SAMPLES, 0.25, dtype=np.float32)

    def infer(self, text, voice):
        time.sleep(self.delay)
        return np.full(CHUNK_SAMPLES, 0.25, dtype=np.float32)


def runtime(engine) -> Runtime:
    rt = Runtime(Backend("onnx", "cpu", "fp32", "test backend"))
    rt.tts = engine
    return rt


def first_chunk(session, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        chunk = session.take()
        if chunk is not None:
            return chunk
        time.sleep(0.005)
    return None


def takes_chunks(rt, want, timeout=2.0) -> int:
    """Consume a fresh stream on `rt` until `want` chunks arrive.

    A wedged engine yields nothing at all, so a small `want` is enough to prove
    the lock came back.
    """
    session = rt.open_stream("xin chao", "test", queue_max=8, stall_seconds=5.0)
    got, deadline = 0, time.monotonic() + timeout
    while got < want and time.monotonic() < deadline:
        if session.take() is not None:
            got += 1
        elif session.finished:
            break
        else:
            time.sleep(0.005)
    session.close()
    return got


class StreamTests(unittest.TestCase):
    def test_delivers_every_chunk_in_order(self):
        rt = runtime(FakeEngine(chunks=6))
        session = rt.open_stream("xin chao", "test", queue_max=2, stall_seconds=5.0)

        chunks, deadline = [], time.monotonic() + 3.0
        while time.monotonic() < deadline:
            chunk = session.take()
            if chunk is not None:
                chunks.append(chunk)
            elif session.finished:
                break
            else:
                time.sleep(0.005)

        self.assertEqual(len(chunks), 6)
        self.assertTrue(all(c.shape == (CHUNK_SAMPLES,) for c in chunks))
        self.assertIsNone(session.error)

    def test_close_stops_producer_and_releases_lock(self):
        """This is the Stop button: close, then the next stream must just work."""
        rt = runtime(FakeEngine(chunks=400, delay=0.005))  # ~2 s of work
        session = rt.open_stream("xin chao", "test", queue_max=4, stall_seconds=5.0)
        self.assertIsNotNone(first_chunk(session))

        started = time.monotonic()
        session.close()
        self.assertTrue(session.wait(2.0), "producer did not stop after close()")

        # If the lock had leaked, this would block on the engine and time out.
        self.assertEqual(takes_chunks(rt, 3), 3)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_abandoned_consumer_does_not_wedge_the_engine(self):
        """No close() at all -- the producer's stall guard has to give up."""
        rt = runtime(FakeEngine(chunks=400, delay=0.005))
        abandoned = rt.open_stream("xin chao", "test", queue_max=1, stall_seconds=0.2)
        self.assertTrue(abandoned.wait(2.0), "producer never gave up on a dead consumer")

        self.assertEqual(takes_chunks(rt, 3), 3)

    def test_engine_error_surfaces_and_frees_lock(self):
        with self.assertLogs("vieneu.app", level="ERROR"):
            rt = runtime(FakeEngine(chunks=6, fail_at=2))
            session = rt.open_stream("xin chao", "test", queue_max=4, stall_seconds=5.0)
            self.assertTrue(session.wait(2.0))
            self.assertIsInstance(session.error, RuntimeError)
            self.assertEqual(takes_chunks(rt, 1), 1)

    def test_synth_still_runs_after_a_cancelled_stream(self):
        """Save-WAV right after Stop: same lock, must not inherit the leak."""
        rt = runtime(FakeEngine(chunks=400, delay=0.005))
        session = rt.open_stream("xin chao", "test", queue_max=4, stall_seconds=5.0)
        self.assertIsNotNone(first_chunk(session))
        session.close()
        self.assertTrue(session.wait(2.0))

        audio = rt.synth("xin chao", "test")
        self.assertEqual(audio.shape, (CHUNK_SAMPLES,))


class PcmStreamTests(unittest.TestCase):
    """The endpoint generator must stop its producer when the task is cancelled.

    Cancelling the consumer task is what Starlette does when the client
    disconnects; the generator's `finally` is what releases the engine.
    """

    def test_cancelled_consumer_stops_the_producer(self):
        rt = runtime(FakeEngine(chunks=400, delay=0.02))  # ~8 s of work
        session = rt.open_stream("xin chao", "test", queue_max=4, stall_seconds=30.0)

        async def scenario():
            frames = []
            first_frame = asyncio.Event()

            async def consume():
                async for frame in _pcm_stream(session):
                    frames.append(frame)
                    first_frame.set()

            task = asyncio.ensure_future(consume())
            try:
                await asyncio.wait_for(first_frame.wait(), timeout=3)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            return frames

        frames = asyncio.run(scenario())

        self.assertTrue(frames)
        self.assertEqual(len(frames[0]), PCM_BYTES)
        self.assertTrue(
            session.wait(2.0),
            "the producer kept running after its consumer was cancelled",
        )
        self.assertEqual(takes_chunks(rt, 3), 3)

    def test_cancel_before_response_body_stops_the_producer(self):
        rt = runtime(FakeEngine(chunks=400))
        session = rt.open_stream("xin chao", "test", queue_max=2)

        async def scenario():
            with patch("app.server.StreamingResponse.__call__", side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await _PcmResponse(session)({}, None, None)

        asyncio.run(scenario())
        self.assertTrue(session.wait(2))
        self.assertEqual(takes_chunks(rt, 3), 3)


if __name__ == "__main__":
    unittest.main()
