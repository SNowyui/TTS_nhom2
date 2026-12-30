"""Local opt-in load-balancing smoke test. Does not print any credentials.
Creates/revokes only its own temporary Free key. --failover checks after the
operator deliberately stops ONLY vieneu-api-replica; it never stops containers.
"""
import argparse
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, ProxyHandler, HTTPSHandler
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "--env-file", ".env.saas"]
for filename in ("docker-compose.saas.yml", "docker-compose.saas-api.yml",
                 "docker-compose.saas-worker.yml", "docker-compose.saas-gateway.yml",
                 "docker-compose.monitoring.yml", "docker-compose.saas-replica.yml"):
    COMPOSE += ["-f", "docker/" + filename]
PRIMARY = "vieneu-api:8765"
REPLICA = "vieneu-api-replica:8765"

class SmokeFailure(RuntimeError):
    pass

def require(condition, label):
    if not condition:
        raise SmokeFailure(label)
    print("[PASS] " + label, flush=True)

def wait_for(label, check, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if check():
                print("[PASS] " + label, flush=True)
                return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(3)
    raise SmokeFailure(label + " (timed out)")

def env_value(name, default=None):
    if name in os.environ:
        return os.environ[name]
    for line in (ROOT / ".env.saas").read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip()
    return default

def run(failover):
    https_port = int(env_value("SAAS_HTTPS_PORT", "18443"))
    prom_port = int(env_value("SAAS_PROMETHEUS_PORT", "19090"))
    base = f"https://localhost:{https_port}"
    prom = f"http://127.0.0.1:{prom_port}"
    with tempfile.TemporaryDirectory() as directory:
        cert = Path(directory) / "root.crt"
        result = subprocess.run(COMPOSE + ["cp", "caddy-saas:/data/caddy/pki/authorities/local/root.crt", str(cert)],
                                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        require(result.returncode == 0 and cert.is_file(), "Caddy public CA exported")
        context = ssl.create_default_context(cafile=str(cert))
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))

        def http(url, headers=None, payload=None):
            head = dict(headers or {})
            body = None
            if payload is not None:
                head["Content-Type"] = "application/json"
                body = json.dumps(payload).encode("utf-8")
            request = Request(url, headers=head, data=body)
            try:
                with opener.open(request, timeout=10) as response:
                    return response.status, response.headers, response.read()
            except HTTPError as exc:
                with exc:
                    return exc.code, exc.headers, exc.read()

        def health_pool():
            seen = set()
            for _ in range(6):
                code, head, body = http(base + "/lb/api/health")
                if code != 200 or not json.loads(body).get("ok"):
                    return False
                seen.add((head.get("X-VieNeu-Upstream") or "").removeprefix("tcp/"))
            return seen == ({PRIMARY} if failover else {PRIMARY, REPLICA})

        wait_for("HTTPS ready; " + ("all demo requests use primary" if failover else
                  "round-robin reaches both API instances"), health_pool)

        def both_scrapes():
            query = urlencode({"query": 'up{job="vieneu-api"}'})
            code, _, body = http(prom + "/api/v1/query?" + query)
            if code != 200:
                return False
            samples = json.loads(body)["data"]["result"]
            actual = {sample["metric"]["instance"]: sample["value"][1] for sample in samples}
            return actual == {PRIMARY: "1", REPLICA: "0" if failover else "1"}

        wait_for("Prometheus observes primary UP and replica " + ("DOWN" if failover else "UP"), both_scrapes)
        if failover:
            print("[PASS] Replica failure isolated; demo routes remain available via primary.")
            return

        admin_key = env_value("SAAS_ADMIN_KEY")
        if not admin_key:
            raise SmokeFailure("SAAS_ADMIN_KEY is missing")
        admin = {"X-Admin-Key": admin_key}
        cid = "replica-smoke-" + uuid4().hex[:16]
        code, _, body = http(base + "/api/admin/keys", admin, {
            "client_id": cid, "project": "Docker replica smoke test", "plan_id": "free", "scopes": ["tts"]})
        require(code == 201, "Temporary Free key created on primary")
        try:
            client = {"X-API-Key": json.loads(body)["api_key"]}
            seen = set()
            for _ in range(5):
                code, head, _ = http(base + "/lb/api/status", client)
                if code != 200:
                    raise SmokeFailure("Five Free status requests must return HTTP 200; check configured plan limits")
                seen.add((head.get("X-VieNeu-Upstream") or "").removeprefix("tcp/"))
            require(seen == {PRIMARY, REPLICA}, "Both replicas authenticate the same client key from PostgreSQL")
            code, head, _ = http(base + "/lb/api/status", client)
            require(code == 429 and int(head.get("Retry-After", "0")) > 0,
                    "Shared Redis rate limit rejects sixth request across replicas (default Free=5 RPM)")
        finally:
            code, _, _ = http(base + "/api/admin/keys/" + cid + "/revoke", admin, {})
            require(code == 200, "Only the temporary smoke-test key was revoked")
        print("[PASS] API replica smoke tests completed. Preset speech/throughput testing is separate.")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--failover", action="store_true")
    args = parser.parse_args()
    try:
        run(args.failover)
    except Exception as exc:
        # Unexpected exceptions may carry local configuration details; do not print them.
        print("[FAIL] " + (str(exc) if isinstance(exc, SmokeFailure) else type(exc).__name__))
        raise SystemExit(1)

if __name__ == "__main__":
    main()
