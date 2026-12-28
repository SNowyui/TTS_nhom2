"""TTS-5 acceptance checks. Run python -m benchmarks.saas_load --help."""
import argparse
import asyncio
import json
import os
import statistics
import time
from contextlib import asynccontextmanager
from unittest.mock import patch
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import uuid4

import httpx

TEXT = "Xin"
REQUESTS = 20
LIMIT = 10


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def expect(response, status):
    # Never put keys, signed URLs or response bodies into a benchmark report.
    require(response.status_code == status, f"expected HTTP {status}, got {response.status_code}")
    return response


def origin(value):
    url = urlsplit(value)
    require(url.hostname and not url.username and not url.password
            and not url.query and not url.fragment and url.path in ("", "/"),
            "supply an origin without credentials, path or query")
    require(url.scheme == "https" or (url.scheme == "http" and
            url.hostname in ("localhost", "127.0.0.1", "::1")), "use HTTPS outside loopback")
    return value.rstrip("/")


@asynccontextmanager
async def account(client, base, admin, **options):
    name = "tts5-" + uuid4().hex
    url = base + "/api/admin/keys"
    response = await client.post(url, headers=admin, json={"client_id": name, **options})
    expect(response, 201)
    try:
        record = response.json()
        require(record["client_id"] == name and record.get("api_key"), "invalid issued key")
        for field, value in options.items():
            require(record.get(field) == value, f"server did not apply {field}")
        yield name, {"X-API-Key": record["api_key"]}
    finally:
        expect(await client.post(f"{url}/{name}/revoke", headers=admin), 200)


async def usage(client, base, admin, name, chars):
    # Usage is written after the last frame, possibly on another replica.
    for _ in range(60):
        response = await client.get(base + "/api/admin/usage", headers=admin,
                                    params={"client_id": name})
        data = expect(response, 200).json()
        if data["total_chars"] == chars:
            return data
        await asyncio.sleep(0.1)
    raise AssertionError(f"expected {chars} characters in usage, got {data['total_chars']}")


async def burst(client, bases, admin, kind, cache=None):
    quota = kind == "quota"
    options = ({"daily_char_quota": LIMIT * len(TEXT), "rate_limit_rpm": 120}
               if quota else {"rate_limit_rpm": LIMIT})
    code = "character_quota_exceeded" if quota else "rate_limit_exceeded"
    gate = asyncio.Event()

    async def request(index):
        base = bases[index % len(bases)]
        await gate.wait()
        start = time.perf_counter()
        if quota:
            r = await client.post(base + "/api/speech", headers=key,
                                  json={"text": TEXT, "stream": False, "format": "wav"})
        else:
            r = await client.get(base + "/api/voices", headers=key)
        ms = (time.perf_counter() - start) * 1000
        if r.status_code == 429:
            require(r.json().get("code") == code, f"429 was not {code} (check CPU/IP limits)")
            require(int(r.headers.get("Retry-After", 0)) > 0, "missing Retry-After")
            if quota:
                require(r.json()["period"] == "daily", "wrong quota period")
        else:
            expect(r, 200)
            require(r.content.startswith(b"RIFF") if quota else "voices" in r.json(),
                    "unexpected successful response")
        return r.status_code, ms

    async with account(client, bases[0], admin, **options) as (name, key):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        tasks = [asyncio.create_task(request(i)) for i in range(REQUESTS)]
        await asyncio.sleep(0)
        start = time.perf_counter()
        gate.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        elapsed = time.perf_counter() - start
        for result in results:
            if isinstance(result, BaseException):
                raise result
        passed = sum(status == 200 for status, _ in results)
        require(passed == LIMIT, f"{kind}: accepted {passed}/{REQUESTS}, expected {LIMIT}")
        require(quota or elapsed < 60, "RPM window elapsed during burst")
        if quota:
            for base in bases:
                await usage(client, base, admin, name, LIMIT * len(TEXT))
        if cache is not None:
            redis_key = f"quota:{name}:day:{day}" if quota else f"rl:{name}"
            require(await cache.exists(redis_key), f"no shared Redis evidence for {kind}")
        latencies = [ms for _, ms in results]
        return {"ok": passed, "429": REQUESTS - passed,
                "p95_ms": round(statistics.quantiles(latencies, n=100, method="inclusive")[94], 2),
                "seconds": round(elapsed, 3)}


async def load(client, bases, admin, cache=None):
    return {kind: await burst(client, bases, admin, kind, cache) for kind in ("quota", "rpm")}


async def local(client):
    from benchmarks.tts5_load import listen, sandbox
    # Keep the local baseline independent of any SaaS adapter configuration.
    with patch.dict(os.environ, VIENEU_DATABASE_URL="", VIENEU_REDIS_URL="",
                    VIENEU_S3_ENDPOINT=""), sandbox() as (api, admin):
        # Leave enough CPU slots to measure quota rather than queue saturation.
        api.CPU_QUEUE.capacity = REQUESTS
        async with listen(api.app) as base:
            return await load(client, [base], admin)


async def ready_job(client, base, key, job_id):
    url = base + "/api/batch/" + quote(job_id, safe="")
    async with asyncio.timeout(180):
        while True:
            response = await client.get(url, headers=key)
            if response.status_code == 429 and response.json().get("code") == "rate_limit_exceeded":
                await asyncio.sleep(max(1, int(response.headers["Retry-After"])))
                continue
            job = expect(response, 200).json()
            require(job["id"] == job_id, "wrong batch job")
            if job["state"] == "ready":
                require(job["completed"] == job["total"] > 0, "incomplete batch")
                return job
            require(job["state"] in ("queued", "running"), "batch did not complete")
            await asyncio.sleep(1)


async def check_object(job, object_key, endpoint, ttl):
    url = job.get("presigned_url") or job["result_url"]
    parsed = urlsplit(url)
    require((parsed.scheme, parsed.netloc) == (urlsplit(endpoint).scheme, urlsplit(endpoint).netloc),
            "result must use the configured client-facing MinIO origin")
    bucket = os.environ.get("VIENEU_S3_BUCKET", "vieneu-audio")
    require(object_key and unquote(parsed.path) == f"/{bucket}/{object_key}", "bucket or object key mismatch")
    params = parse_qs(parsed.query)
    require(params.get("X-Amz-Signature") and params.get("X-Amz-Expires") == [str(ttl)],
            "missing signed URL or unexpected TTL")
    # No API credentials, cookies or redirects. Reuse the exact same URL after expiry.
    async with httpx.AsyncClient(trust_env=False, timeout=30) as storage:
        audio = expect(await storage.get(url), 200)
        require(audio.content.startswith(b"RIFF") and audio.content[8:12] == b"WAVE"
                and len(audio.content) > 44, "invalid MinIO WAV")
        await asyncio.sleep(ttl + 2)
        expect(await storage.get(url), 403)
    return {"download": 200, "expired": 403, "bytes": len(audio.content)}


async def restart_api(client, base):
    process = await asyncio.create_subprocess_exec(
        "docker", "compose", "--env-file", ".env.saas", "-f", "docker/docker-compose.saas.yml",
        "restart", "vieneu-api", stdout=asyncio.subprocess.DEVNULL)
    require(await process.wait() == 0, "API restart failed")
    async with asyncio.timeout(180):
        while True:
            try:
                health = await client.get(base + "/api/health", timeout=3)
                if health.status_code == 200 and health.json().get("ok"):
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(2)


async def batch_e2e(client, base, admin, cache, db, restart):
    endpoint = origin(os.environ["VIENEU_S3_ENDPOINT"])
    ttl = int(os.environ.get("VIENEU_S3_PRESIGN_SECONDS", "300"))
    require(1 <= ttl <= 600, "choose a demo TTL of 1–600 seconds")
    async with account(client, base, admin, daily_char_quota=100) as (name, key):
        active = db.execute("SELECT status FROM api_keys WHERE client_id=%s", (name,)).fetchone()
        require(active == ("active",), "key missing from PostgreSQL")
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        created = await client.post(base + "/api/batch", headers=key, data={"text": TEXT, "format": "wav"})
        job_id = expect(created, 202).json()["id"]
        require(await cache.exists(f"rl:{name}") and await cache.exists(f"quota:{name}:day:{day}"),
                "no rate limit or quota in Redis")
        job = await ready_job(client, base, key, job_id)
        await usage(client, base, admin, name, len(TEXT))
        if restart:
            await restart_api(client, base)
            job = await ready_job(client, base, key, job_id)
            await usage(client, base, admin, name, len(TEXT))
        row = db.execute("SELECT state, object_key FROM batch_jobs WHERE id=%s AND client_id=%s",
                         (job_id, name)).fetchone()
        require(row and row[0] == "ready" and row[1], "no completed PostgreSQL job")
        event = db.execute("SELECT text_chars, request_id FROM usage_events WHERE client_id=%s "
                           "AND endpoint='/api/batch' AND status_code=202", (name,)).fetchone()
        require(event and event[0] == len(TEXT) and event[1]
                and str(event[1]) == created.headers.get("X-Request-ID"), "batch usage/request ID mismatch")
        return {"restart_checked": restart, **await check_object(job, row[1], endpoint, ttl)}


async def upgrade(client, base, admin):
    # Use a deliberately small Free plan on the disposable demo stack.
    async with account(client, base, admin, plan_id="free") as (name, key):
        listing = expect(await client.get(base + "/api/admin/keys", headers=admin), 200)
        record = next(r for r in listing.json()["keys"] if r["client_id"] == name)
        limit = record["daily_char_quota"]
        require(isinstance(limit, int) and 0 <= limit < 3000, "use a Free daily quota below 3000")
        body = {"text": ("Xin " * 750)[:limit] + "a", "stream": False}
        denied = expect(await client.post(base + "/api/speech", headers=key, json=body), 429)
        require(denied.json()["code"] == "character_quota_exceeded", "unexpected Free rejection")
        changed = await client.post(base + f"/api/admin/keys/{name}/plan", headers=admin, json={"plan_id": "pro"})
        expect(changed, 200)
        updated = expect(await client.get(base + "/api/admin/keys", headers=admin), 200)
        require(any(r["client_id"] == name and r.get("plan_id") == "pro"
                    for r in updated.json()["keys"]), "plan change not visible")
        allowed = expect(await client.post(base + "/api/speech", headers=key, json=body), 200)
        require(allowed.content.startswith(b"RIFF"), "missing Pro audio")
        return {"free": 429, "pro": 200}


async def main(args):
    async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
        if args.scenario == "local":
            return await local(client)
        bases = [origin(value) for value in args.api]
        if args.restart_api:
            require(urlsplit(bases[0]).hostname in ("localhost", "127.0.0.1", "::1"),
                    "restart is only for local Compose")
        admin = {"X-Admin-Key": os.environ["VIENEU_ADMIN_KEY"]}
        if args.scenario == "plan":
            return await upgrade(client, bases[0], admin)
        import redis.asyncio as redis
        async with redis.Redis.from_url(os.environ["VIENEU_REDIS_URL"], socket_timeout=5) as cache:
            if args.scenario == "scale":
                require(bases[0] != bases[1], "provide two distinct replica origins")
                return await load(client, bases, admin, cache)
            import psycopg
            with psycopg.connect(os.environ["VIENEU_DATABASE_URL"], autocommit=True,
                                 connect_timeout=5) as db:
                return await batch_e2e(client, bases[0], admin, cache, db, args.restart_api)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=["local", "scale", "batch", "plan"])
    parser.add_argument("--api", action="append", default=[], help="trusted test API origin, twice for scale")
    parser.add_argument("--restart-api", action="store_true", help="restart the local demo Compose API during batch")
    args = parser.parse_args()
    if len(args.api) != {"local": 0, "scale": 2, "batch": 1, "plan": 1}[args.scenario]:
        parser.error("expected zero origins for local, two for scale, one for batch or plan")
    if args.restart_api and args.scenario != "batch":
        parser.error("--restart-api requires batch")
    try:
        print(json.dumps({"scenario": args.scenario, "result": asyncio.run(main(args))}, indent=2))
    except KeyError as exc:
        raise SystemExit(f"FAIL: missing configuration or response field {exc}") from None
    except AssertionError as exc:
        raise SystemExit(f"FAIL: {exc}") from None
    except Exception as exc:
        raise SystemExit(f"FAIL: {type(exc).__name__} during {args.scenario}. Check configuration and services.") from None
