"""Smoke test for one local Mini-SaaS API, PostgreSQL and Redis.

Runs inside the existing API container, so no credentials are copied to the
host command line. Test issues a unique Free key and revokes it at the end.
It retains the corresponding revoked key and usage history as evidence.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
from uuid import uuid4


class SmokeFailure(RuntimeError):
    """Only messages explicitly constructed by this test are safe to show."""


def require(condition, label):
    if not condition:
        raise SmokeFailure(label)
    print(f"[PASS] {label}", flush=True)


def inside():
    import psycopg
    from redis import Redis

    admin = os.environ["VIENEU_ADMIN_KEY"]
    db_url = os.environ["VIENEU_DATABASE_URL"]
    redis_url = os.environ["VIENEU_REDIS_URL"]
    opener = build_opener(ProxyHandler({}))
    origin = "http://127.0.0.1:8765"

    def req(path, headers=None, body=None):
        hdr = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdr["Content-Type"] = "application/json"
        request = Request(origin + path, data=data, headers=hdr)
        try:
            with opener.open(request, timeout=20) as response:
                return response.status, response.headers, response.read()
        except HTTPError as exc:
            with exc:
                return exc.code, exc.headers, exc.read()

    auth = {"X-Admin-Key": admin}
    code, _, data = req("/api/health")
    health = json.loads(data)
    require(code == 200 and health.get("ok") is True and health.get("mode") == "server",
            "API health ready, server mode")
    require(req("/api/admin/keys")[0] == 403, "Admin endpoints require admin key")
    require(req("/api/status")[0] == 401, "Client endpoints require API key")
    code, _, data = req("/api/admin/keys", auth)
    require(code == 200 and isinstance(json.loads(data).get("keys"), list),
            "Authenticated administrative listing")

    cid = "saas-smoke-" + uuid4().hex[:16]
    code, _, data = req("/api/admin/keys", auth, {
        "client_id": cid, "project": "Docker smoke test", "plan_id": "free", "scopes": ["tts"]
    })
    # Even on error, never print the response: successful key bodies are secret.
    if code != 201:
        raise SmokeFailure(f"Create test key returned HTTP {code} (expected 201)")
    record = json.loads(data)
    try:
        raw = record["api_key"]
        require(record.get("plan_id") == "free" and record.get("client_id") == cid,
                "Free client key created")

        with psycopg.connect(db_url, connect_timeout=5) as db:
            actual = db.execute(
                "SELECT key_hash, status, plan_id FROM api_keys WHERE client_id=%s", (cid,)
            ).fetchone()
            require(actual == (hashlib.sha256(raw.encode()).hexdigest(), "active", "free"),
                    "PostgreSQL stores hashed client key and plan")
            rpm = db.execute(
                "SELECT rate_limit_rpm FROM plans WHERE id='free'"
            ).fetchone()[0]
        if rpm != 5:
            raise SmokeFailure("Smoke test expects the default Free plan of 5 requests/minute; "
                               "do not overwrite customized limits to run this test.")
        client = {"X-API-Key": raw}
        codes = [req("/api/status", client)[0] for _ in range(5)]
        require(codes == [200] * 5, "Five authorized Free requests return HTTP 200")
        code, headers, data = req("/api/status", client)
        require(code == 429 and json.loads(data).get("code") == "rate_limit_exceeded"
                and int(headers.get("Retry-After", "0")) > 0,
                "Sixth request rejected by rate limit (429 + Retry-After)")

        with Redis.from_url(redis_url, socket_timeout=5) as redis:
            require(redis.zcard("rl:" + cid) == 5, "Redis contains five admitted requests")

        with psycopg.connect(db_url, connect_timeout=5, autocommit=True) as db:
            # UsageMiddleware commits after sending the response.
            for _ in range(30):
                count = db.execute(
                    "SELECT COUNT(*) FROM usage_events WHERE client_id=%s AND status_code=200",
                    (cid,),
                ).fetchone()[0]
                if count >= 5:
                    break
                time.sleep(0.2)
            require(count >= 5, "PostgreSQL usage history contains successful requests")

        require(req("/api/metrics")[0] == 403, "Metrics requires admin key")
        code, _, data = req("/api/metrics", auth)
        require(code == 200 and b"http_requests" in data, "Authenticated Prometheus metrics")
    finally:
        revoke_code, _, _ = req(f"/api/admin/keys/{cid}/revoke", auth, {})
        require(revoke_code == 200, "Only the generated smoke-test key was revoked")
    require(req("/api/status", client)[0] == 401, "Revoked key returns HTTP 401")
    print("[PASS] All Mini-SaaS API smoke tests completed.", flush=True)


def main():
    root = Path(__file__).resolve().parents[1]
    if not (root / ".env.saas").is_file():
        raise SystemExit("Generate .env.saas first.")
    command = [
        "docker", "compose", "--env-file", ".env.saas",
        "-f", "docker/docker-compose.saas.yml",
        "-f", "docker/docker-compose.saas-api.yml",
        "exec", "-T", "vieneu-api", "python", "-", "--inside",
    ]
    result = subprocess.run(
        command, cwd=root, input=Path(__file__).read_bytes()
    )
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    if "--inside" in sys.argv:
        try:
            inside()
        except Exception as exc:
            # Driver exceptions can contain connection parameters. Show only
            # deliberately generated diagnostics, or the generic exception type.
            if isinstance(exc, SmokeFailure):
                print("[FAIL]", str(exc), file=sys.stderr)
            else:
                print("[FAIL]", type(exc).__name__, file=sys.stderr)
            sys.exit(1)
    else:
        main()
