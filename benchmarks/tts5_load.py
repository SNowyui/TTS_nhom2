"""Run with python -m benchmarks.tts5_load from the checkout.

A private loopback server uses real auth, middleware, queues, streams and locks.
Only the model is synthetic. No client keys or voices survive the run.
"""
import argparse
import asyncio
import io
import json
import os
import secrets
import socket
import sys
import tempfile
import time
import wave
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import patch

import httpx
import numpy as np
import uvicorn

from app.backend import Backend, Runtime
from app.batch import BatchManager
from app.metrics import Metrics

METRICS = "/api/metrics"
ROTATE = "/api/admin/keys/{client_id}/rotate"
VOICE = "tts5"
FRAME = np.full(2400, 0.1, dtype=np.float32)


class TestEngine:
    """Bounded, slow PCM source keeps the CPU occupied until disconnect."""

    def list_preset_voices(self):
        return [(VOICE, VOICE)]

    def resolve_voice_name(self, name):
        return name if name == VOICE else None

    def infer(self, text, voice, **options):
        return FRAME

    def infer_stream(self, text, voice, **options):
        for _ in range(3000):
            time.sleep(0.01)
            yield FRAME

    def encode_reference(self, path):
        return np.ones(2, dtype=np.float32), None


@contextmanager
def sandbox():
    """Import an isolated server instance without changing the desktop app."""
    with tempfile.TemporaryDirectory(prefix="tts5-") as root:
        env = dict(VIENEU_MODE="server", VIENEU_DATA_DIR=root, VIENEU_API_KEY="",
                   VIENEU_ADMIN_KEY=secrets.token_hex(24), VIENEU_DEFAULT_RPM="6000",
                   VIENEU_CPU_QUEUE_SIZE="1", VIENEU_WEBHOOK_ORIGINS="")
        path = Path(__file__).resolve().parents[1] / "app" / "server.py"
        spec = spec_from_file_location("app._tts5_server", path)
        api = module_from_spec(spec)
        sys.modules[spec.name] = api
        try:
            # The server and batch worker normally share a process-wide registry.
            registry = Metrics()
            with (patch.dict(os.environ, env), patch("app.metrics.METRICS", registry),
                  patch("app.batch.METRICS", registry)):
                spec.loader.exec_module(api)
                state = api.STATE
                state.backend = Backend("onnx", "cpu", "fp32", "tts5")
                state.runtime = Runtime(state.backend, cpu_lock=state.cpu_lock)
                state.runtime.tts = TestEngine()
                state.state = "ready"
                jobs = BatchManager(Path(root) / "batch", capacity=api.CPU_QUEUE.capacity)
                api.app.state.batches = jobs
                try:
                    yield api, {"X-Admin-Key": env["VIENEU_ADMIN_KEY"]}
                finally:
                    jobs.close()
        finally:
            sys.modules.pop(spec.name, None)


@asynccontextmanager
async def listen(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, lifespan="off", log_level="error",
                                access_log=False, timeout_graceful_shutdown=3)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if task.done() or time.monotonic() >= deadline:
                    raise RuntimeError("loopback server failed to start")
                await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=8)


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def expect(response, code):
    check(response.status_code == code,
          f"{response.request.method} {response.request.url.path}: "
          f"expected {code}, got {response.status_code}")
    return response


def reference():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as writer:
        writer.setparams((1, 2, 48000, 0, "NONE", ""))
        writer.writeframes(b"\0\0" * 4800)
    return {"audio": ("ref.wav", buf.getvalue(), "audio/wav")}


async def wait_job(client, headers, job, target):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = await client.get(f"/api/batch/{job}", headers=headers)
        state = expect(response, 200).json()["state"]
        if state == target:
            return
        check(state not in ("ready", "error", "cancelled"), f"unexpected job state: {state}")
        await asyncio.sleep(0.02)
    raise TimeoutError(f"batch did not reach {target}")


async def check_recovery(api, client, headers):
    # An unlocked engine and a fully recovered admission queue are independent.
    deadline = time.monotonic() + 5
    while api.CPU_QUEUE._admitted or api.STATE.cpu_lock.locked():
        check(time.monotonic() < deadline, "CPU lease or _cpu_lock leaked")
        await asyncio.sleep(0.02)
    lock = api.STATE.runtime.cpu_lock
    check(lock.acquire(blocking=False), "cannot reacquire _cpu_lock")
    lock.release()
    response = await client.post("/api/speech", headers=headers,
                                 json={"text": "Sau khi hủy", "voice": VOICE, "stream": False})
    check(expect(response, 200).content.startswith(b"RIFF"), "missing recovery WAV")


async def snapshot(client, admin):
    response = await client.get(METRICS, params={"format": "json"}, headers=admin)
    return expect(response, 200).json()


async def verify_metrics(client, admin, clients, rounds):
    # A response can reach HTTPX before the middleware finishes writing usage.
    expected = {("load-rpm", "/api/voices"): 1}
    for i in range(1, clients):
        for endpoint in ("/api/speech", "/api/batch", "/api/voices"):
            expected[(f"load-{i}", endpoint)] = rounds
    deadline = time.monotonic() + 5
    while True:
        data = await snapshot(client, admin)
        rejected = {(r["client_id"], r["endpoint"]): r["count"] for r in data["requests_429"]}
        statuses = {(r["client_id"], r["endpoint"]): r["count"] for r in data["requests"]
                    if r["status_code"] == 429}
        if rejected == statuses == expected and data["cpu_queue_depth"] == 0:
            break
        check(time.monotonic() < deadline, f"unexpected 429 totals or CPU depth: {rejected}")
        await asyncio.sleep(0.02)

    jobs = data["batch_jobs_by_status"]
    check(jobs["cancelled"] == 2 * rounds and jobs["running"] == jobs["queued"] == 0,
          f"batch gauges after cancellation: {jobs}")
    response = expect(await client.get(METRICS, headers=admin), 200)
    check(response.headers["content-type"].startswith("text/plain"), "invalid scrape MIME")
    samples = set(response.text.splitlines())
    check("cpu_queue_depth 0" in samples, "CPU depth not reset in Prometheus")
    for (name, endpoint), count in expected.items():
        line = f'http_requests_429_total{{endpoint="{endpoint}",client_id="{name}"}} {count}'
        check(line in samples, f"missing Prometheus sample: {line}")
    return sum(rejected.values())


async def round_trip(api, client, admin, keys, index):
    first, second = keys[:2]
    payload = {"voice": VOICE, "text": "Kiểm thử tải"}
    timings = []
    counts = Counter()

    async def burst(route, headers, client_index):
        start = time.monotonic()
        if route == "speech":
            response = await client.post("/api/speech", headers=headers, json={**payload, "stream": False})
        elif route == "batch":
            response = await client.post("/api/batch", headers=headers, data=payload)
        elif route == "clone":
            response = await client.post("/api/voices", headers=headers,
                                         data={"name": f"busy-{client_index}"}, files=reference())
        else:
            response = await client.get("/api/voices", headers=headers)
        timings.append(1000 * (time.monotonic() - start))
        expect(response, 200 if route == "list" else 429)
        if route != "list":
            check(response.headers.get("Retry-After") == "1" and
                  response.json()["detail"] == "CPU request queue is full", "unexpected 429")
        counts[f"{response.request.method} {response.request.url.path} {response.status_code}"] += 1

    async def rotate_once():
        previous = keys[0]
        response = await client.post(ROTATE.format(client_id="load-0"), headers=admin)
        check(expect(response, 200).json()["client_id"] == "load-0", "rotation changed owner")
        check(response.headers.get("Cache-Control") == "no-store", "cacheable secret")
        new = {"X-API-Key": response.json()["api_key"]}
        expect(await client.get("/api/voices", headers=previous), 401)
        expect(await client.get("/api/voices", headers=new), 200)
        keys[0] = new

    async with client.stream("POST", "/api/speech", headers=first,
                             json={**payload, "stream": True}) as stream:
        expect(stream, 200)
        # Retain the iterator so async finalization cannot close the stream early.
        frames = stream.aiter_bytes()
        check(stream.headers["Content-Type"].startswith("audio/pcm"), "expected PCM stream")
        check(await anext(frames), "no PCM frame")
        job = expect(await client.post("/api/batch", headers=second, data=payload), 202).json()["id"]
        try:
            await wait_job(client, second, job, "running")
            check(api.CPU_QUEUE._admitted == api.CPU_QUEUE.capacity and api.STATE.cpu_lock.locked(),
                  "expected one stream and one admitted batch")
            busy = await snapshot(client, admin)
            check(busy["cpu_queue_depth"] == 2 and busy["batch_jobs_by_status"]["running"] == 1,
                  "metrics missed the busy CPU and running batch")
            # Rotate the active stream's key while the other clients hit all four routes.
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(rotate_once())
                for i, headers in enumerate(keys[1:]):
                    for route in ("speech", "batch", "clone", "list"):
                        tasks.create_task(burst(route, headers, i))
            check(await anext(frames), "rotation interrupted the current stream")
        finally:
            expect(await client.delete(f"/api/batch/{job}", headers=second), 202)
            await wait_job(client, second, job, "cancelled")
            check((await snapshot(client, admin))["cpu_queue_depth"] == 1,
                  "only the active stream should retain a CPU slot")
    # Leaving the stream context closes a real TCP connection midway through PCM.
    await check_recovery(api, client, keys[0])
    # Also cancel a batch while it owns the lock, not only while waiting for it.
    job = expect(await client.post("/api/batch", headers=second, data=payload), 202).json()["id"]
    await wait_job(client, second, job, "running")
    deadline = time.monotonic() + 5
    while not api.STATE.cpu_lock.locked():
        check(time.monotonic() < deadline, "batch never acquired the CPU lock")
        await asyncio.sleep(0.01)
    expect(await client.delete(f"/api/batch/{job}", headers=second), 202)
    await wait_job(client, second, job, "cancelled")
    await check_recovery(api, client, keys[0])
    clone = await client.post("/api/voices", headers=second,
                              data={"name": f"clone-{index}"}, files=reference())
    check(expect(clone, 200).json()["ok"], "voice clone failed")
    return counts, timings


async def run(args):
    counts = Counter()
    timings = []
    with sandbox() as (api, admin):
        async with listen(api.app) as base, httpx.AsyncClient(
                base_url=base, timeout=10, trust_env=False) as client:
            async def create(name, rpm):
                response = await client.post("/api/admin/keys", headers=admin,
                                             json={"client_id": name, "rate_limit_rpm": rpm})
                return {"X-API-Key": expect(response, 201).json()["api_key"]}

            keys = [await create(f"load-{i}", 6000) for i in range(args.clients)]
            limited = await create("load-rpm", 1)
            expect(await client.get("/api/voices", headers=limited), 200)
            blocked = expect(await client.get("/api/voices", headers=limited), 429)
            check(blocked.json()["code"] == "rate_limit_exceeded" and
                  int(blocked.headers["Retry-After"]) >= 1, "missing RPM signal")
            expect(await client.get(METRICS, headers=keys[0]), 403)
            for index in range(args.rounds):
                hits, latency = await round_trip(api, client, admin, keys, index)
                counts.update(hits)
                timings.extend(latency)
                total_429 = await verify_metrics(client, admin, args.clients, index + 1)
    print(json.dumps(dict(clients=args.clients, rounds=args.rounds, burst=dict(counts),
                          burst_p95_ms=round(float(np.percentile(timings, 95)), 2),
                          rate_limit_429=True, cpu_recovered=True, metrics_429=total_429,
                          rotations=args.rounds, batches_cancelled=2 * args.rounds), indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=6)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if not 3 <= args.clients <= 24 or not 1 <= args.rounds <= 20:
        parser.error("choose 3–24 clients and 1–20 rounds")
    asyncio.run(run(args))
