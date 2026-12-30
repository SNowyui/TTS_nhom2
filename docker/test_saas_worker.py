"""Local integration smoke test: real adapter -> PostgreSQL/Redis -> actual worker -> MinIO.

The HTTP Batch routes are not yet attached to this adapter at commit 082d4aa.
Test only the disposable local SaaS stack. Retains the generated job and object
for verification and revokes only its own temporary API key.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
from uuid import uuid4
import wave


class SmokeFailure(RuntimeError):
    pass


def require(condition, label):
    if not condition:
        raise SmokeFailure(label)
    print("[PASS] " + label, flush=True)


def inside():
    import psycopg
    from app.batch import parse_document
    from app.batch_saas import BatchSaaSConfig, SaaSBatchManager

    opener = build_opener(ProxyHandler({}))
    api = "http://127.0.0.1:8765"
    worker = "http://vieneu-worker:8766"
    admin = {"X-Admin-Key": os.environ["VIENEU_ADMIN_KEY"]}

    def http(url, headers=None, payload=None):
        hdr = dict(headers or {})
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdr["Content-Type"] = "application/json"
        req = Request(url, data=data, headers=hdr)
        try:
            with opener.open(req, timeout=15) as response:
                return response.status, response.read()
        except HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    health, body = http(worker + "/health")
    require(health == 200 and body.strip() == b"ready", "Worker health ready on internal port")
    with psycopg.connect(os.environ["VIENEU_DATABASE_URL"], connect_timeout=5) as db:
        exists = db.execute("SELECT to_regclass('public.batch_jobs') IS NOT NULL").fetchone()[0]
        require(exists, "PostgreSQL migration 003 created batch_jobs")
    config = BatchSaaSConfig.from_env()
    cid = "worker-smoke-" + uuid4().hex[:16]
    code, body = http(api + "/api/admin/keys", admin, {
        "client_id": cid, "project": "Docker Worker smoke test", "plan_id": "free",
        "scopes": ["tts", "batch"],
    })
    require(code == 201, "Temporary client key created for voice lookup")
    job_id = None
    try:
        client = {"X-API-Key": json.loads(body)["api_key"]}
        status, body = http(api + "/api/voices", client)
        require(status == 200, "Authenticated API voice listing")
        voice = next((v["id"] for v in json.loads(body)["voices"]
                      if not v.get("is_custom") and v.get("lang", "vi") == "vi"), None)
        require(bool(voice), "Vietnamese preset voice available")
        with tempfile.TemporaryDirectory(prefix="worker-smoke-") as tmp:
            manager = SaaSBatchManager(Path(tmp), 5, config)
            try:
                doc = parse_document(None, None, "Xin chào, đây là kiểm thử Docker Batch Worker.")
                job = manager.start(cid, doc, voice, "wav", audio_format="wav",
                                    japanese=False, webhook_url=None, webhook_secret=None)
                job_id = job["id"]
                require(job["state"] == "queued", "Adapter submitted a real queued Batch job")
                deadline = time.monotonic() + 240
                while time.monotonic() < deadline:
                    result = manager.status(job_id, cid)
                    if result["state"] in ("ready", "error", "cancelled"):
                        break
                    time.sleep(2)
                require(result["state"] == "ready", "Separate Worker consumed job and marked it ready")
                require(result["completed"] == result["total"], "All Batch segments completed")
                require(bool(result.get("result_url")) and result.get("expires_in", 0) > 0,
                        "Adapter produced a time-limited MinIO download URL (not printed)")
                with psycopg.connect(config.database_url, connect_timeout=5) as db:
                    row = db.execute("SELECT state, object_key FROM batch_jobs WHERE id=%s AND client_id=%s",
                                     (job_id, cid)).fetchone()
                    require(bool(row and row[0] == "ready" and row[1]),
                            "PostgreSQL stores completed Batch and MinIO object key")
                path, cleanup = manager.borrow_result(job_id, cid)
                try:
                    with wave.open(str(path), "rb") as wav:
                        require(wav.getnframes() > 0 and wav.getframerate() > 0,
                                "Actual WAV downloaded from MinIO and contains audio frames")
                finally:
                    cleanup()
            finally:
                if job_id:
                    try:
                        current = manager.status(job_id, cid)
                        if current["state"] in ("queued", "running"):
                            manager.cancel(job_id, cid)
                    except Exception:
                        print("[WARN] Check own smoke-test job if cancellation failed.", flush=True)
                manager.close()
        status, body = http(worker + "/metrics")
        require(status == 200 and b"batch_jobs_by_status" in body and b"batch_queue_depth" in body,
                "Worker exports Batch metrics")
    finally:
        code, _ = http(api + "/api/admin/keys/" + cid + "/revoke", admin, {})
        require(code == 200, "Only the temporary smoke-test key was revoked")
    print("[PASS] Real adapter/Worker/MinIO smoke test completed. HTTP Batch route integration is separate.")


def main():
    root = Path(__file__).resolve().parents[1]
    command = ["docker", "compose", "--env-file", ".env.saas",
               "-f", "docker/docker-compose.saas.yml",
               "-f", "docker/docker-compose.saas-api.yml",
               "-f", "docker/docker-compose.saas-worker.yml",
               "exec", "-T", "vieneu-api", "python", "-", "--inside"]
    result = subprocess.run(command, cwd=root, input=Path(__file__).read_bytes())
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    if "--inside" in sys.argv:
        try:
            inside()
        except Exception as exc:
            print("[FAIL]", str(exc) if isinstance(exc, SmokeFailure) else type(exc).__name__,
                  file=sys.stderr)
            sys.exit(1)
    else:
        main()
