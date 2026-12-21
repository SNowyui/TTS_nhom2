"""Run with python -m benchmarks.tts5_load from the checkout.

A private loopback server uses real auth, middleware, queues, streams and locks.
Only the model is synthetic. No client keys or voices survive the run.
"""
import argparse
import asyncio
import io
import json
import math
import os
import re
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
        return FRAME[:round(len(FRAME) / options.get("speed", 1.0))]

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
            with patch.dict(os.environ, env):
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


def metrics(response):
    """Read numeric samples, retaining labels so per-route counters can be compared."""
    expect(response, 200)
    media = response.headers.get("content-type", "").split(";")[0]
    check(media in ("text/plain", "application/openmetrics-text"), "invalid metrics MIME")
    values = {}
    for line in response.text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        sample = re.fullmatch(r'([a-zA-Z_:][\w:]*(?:\{.*?\})?)\s+(\S+)(?:\s+.*)?', line)
        check(sample, "invalid Prometheus sample")
        key, raw = sample.groups()
        check(key not in values, "duplicate metric series")
        values[key] = float(raw)
    check(values, "empty scrape")
    return values


def http_429_total(values):
    series = [v for k, v in values.items()
              if re.search(r'(?i)(?:_429(?:_total)?$|(?:status|status_code|code)="429")', k)
              and "_bucket" not in k]
    check(all(math.isfinite(v) and v >= 0 for v in series), "invalid 429 metric")
    return sum(series)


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


async def round_trip(api, client, admin, keys, index, rotate, scrape):
    first, second = keys[:2]
    payload = {"voice": VOICE, "text": "Kiểm thử tải"}
    timings = []
    counts = Counter()

    async def burst(i, headers):
        start = time.monotonic()
        mode = i % 4
        if mode == 0:
            response = await client.post("/api/speech", headers=headers, json={**payload, "stream": False})
        elif mode == 1:
            response = await client.post("/api/batch", headers=headers, data=payload)
        elif mode == 2:
            response = await client.post("/api/voices", headers=headers,
                                         data={"name": f"busy-{i}"}, files=reference())
        else:
            response = await client.get("/api/voices", headers=headers)
        timings.append(1000 * (time.monotonic() - start))
        expect(response, 200 if mode == 3 else 429)
        if mode != 3:
            check(response.headers.get("Retry-After") == "1" and
                  response.json()["detail"] == "CPU request queue is full", "unexpected 429")
        counts[f"{response.request.method} {response.request.url.path} {response.status_code}"] += 1

    async def rotate_once():
        previous = keys[-1]
        response = await client.post(ROTATE.format(client_id=f"load-{len(keys)-1}"), headers=admin)
        expect(response, 200)
        new = {"X-API-Key": response.json()["api_key"]}
        expect(await client.get("/api/voices", headers=previous), 401)
        expect(await client.get("/api/voices", headers=new), 200)
        keys[-1] = new

    before = metrics(await client.get(METRICS, headers=first)) if scrape else {}
    async with client.stream("POST", "/api/speech", headers=first,
                             json={**payload, "stream": True}) as stream:
        expect(stream, 200)
        # Retain the iterator so async finalization cannot close the stream early.
        frames = stream.aiter_bytes()
        check(await anext(frames), "no PCM frame")
        job = expect(await client.post("/api/batch", headers=second, data=payload), 202).json()["id"]
        try:
            await wait_job(client, second, job, "running")
            check(api.CPU_QUEUE._admitted == api.CPU_QUEUE.capacity and api.STATE.cpu_lock.locked(),
                  "expected one stream and one admitted batch")
            # The rotating key is reserved so concurrent requests never race its revocation.
            active = keys[:-1] if rotate else keys
            work = [burst(i, active[i // 4]) for i in range(4 * len(active))]
            if rotate:
                work.append(rotate_once())
            results = await asyncio.gather(*work, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    raise result
        finally:
            expect(await client.delete(f"/api/batch/{job}", headers=second), 202)
            await wait_job(client, second, job, "cancelled")
    # Leaving the stream context closes a real TCP connection midway through PCM.
    await check_recovery(api, client, first)
    # Also cancel a batch while it owns the lock, not only while waiting for it.
    job = expect(await client.post("/api/batch", headers=second, data=payload), 202).json()["id"]
    await wait_job(client, second, job, "running")
    deadline = time.monotonic() + 5
    while not api.STATE.cpu_lock.locked():
        check(time.monotonic() < deadline, "batch never acquired the CPU lock")
        await asyncio.sleep(0.01)
    expect(await client.delete(f"/api/batch/{job}", headers=second), 202)
    await wait_job(client, second, job, "cancelled")
    await check_recovery(api, client, first)
    clone = await client.post("/api/voices", headers=second,
                              data={"name": f"clone-{index}"}, files=reference())
    check(expect(clone, 200).json()["ok"], "voice clone failed")
    if scrape:
        after = metrics(await client.get(METRICS, headers=first))
        check(http_429_total(after) > http_429_total(before), "no increase in 429 series")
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
            paths = api.app.openapi()["paths"]
            rotate = ROTATE in paths or hasattr(api.KEY_STORE, "rotate_key")
            probe = await client.get(METRICS, headers=keys[0])
            scrape = METRICS in paths or probe.status_code != 404
            if scrape:
                metrics(probe)
            for index in range(args.rounds):
                hits, latency = await round_trip(api, client, admin, keys, index, rotate, scrape)
                counts.update(hits)
                timings.extend(latency)
            await check_recovery(api, client, keys[0])
            for i in range(args.clients):
                response = await client.get("/api/admin/usage", headers=admin,
                                            params={"client_id": f"load-{i}"})
                check(expect(response, 200).json()["total_calls"] > 0, "missing per-client usage")
    missing = [name for name, enabled in (("rotate", rotate), (METRICS, scrape)) if not enabled]
    print(json.dumps(dict(clients=args.clients, rounds=args.rounds, burst=dict(counts),
                          burst_p95_ms=round(float(np.percentile(timings, 95)), 2),
                          rate_limit_429=True, cpu_recovered=True,
                          rotations=args.rounds if rotate else 0, scrapes=1 + args.rounds * 2 if scrape else 0,
                          unavailable=missing), indent=2))
    return 2 if args.strict and missing else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=6)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--strict", action="store_true", help="fail on missing rotation or metrics")
    args = parser.parse_args()
    if not 3 <= args.clients <= 24 or not 1 <= args.rounds <= 20:
        parser.error("choose 3–24 clients and 1–20 rounds")
    raise SystemExit(asyncio.run(run(args)))
