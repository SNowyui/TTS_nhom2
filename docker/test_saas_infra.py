"""Readiness and integration smoke tests for the isolated local SaaS stack."""
import subprocess
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "--env-file", ".env.saas", "-f", "docker/docker-compose.saas.yml"]


def run(*args: str, capture: bool = True) -> str:
    result = subprocess.run(
        [*COMPOSE, *args],
        cwd=ROOT,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout.strip() if capture else ""


def require(actual: str, expected: str, label: str) -> None:
    if actual != expected:
        raise RuntimeError(f"{label}: expected {expected!r}, got {actual!r}")
    print(f"[PASS] {label}", flush=True)


def main() -> None:
    if not (ROOT / ".env.saas").is_file():
        raise SystemExit("Run python docker/init_saas_env.py first.")

    require(run("exec", "-T", "postgres", "sh", "-ec",
                'PGPASSWORD="$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT 1"'),
            "1", "PostgreSQL authenticated SELECT 1")

    require(run("exec", "-T", "redis", "redis-cli", "--raw", "PING"), "PONG", "Redis PING")
    key = "saas:smoke:" + uuid4().hex
    try:
        require(run("exec", "-T", "redis", "redis-cli", "--raw", "SET", key, "ok", "EX", "60"), "OK", "Redis SET")
        require(run("exec", "-T", "redis", "redis-cli", "--raw", "GET", key), "ok", "Redis GET")
    finally:
        run("exec", "-T", "redis", "redis-cli", "DEL", key)

    # Idempotent bucket initialization, also checks authenticated listing.
    run("run", "--rm", "--no-deps", "minio-init", capture=False)

    # Sample object, unique key; delete on exit even if assertion fails.
    # This deliberately checks the internal S3 endpoint, not presigned URLs.
    script = """
mc alias set saas http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
target="saas/$VIENEU_S3_BUCKET/$SMOKE_OBJECT"
trap 'mc rm "$target" >/dev/null 2>&1 || true' EXIT
printf '%s' 'smoke-ok' | mc pipe "$target" >/dev/null
test "$(mc cat "$target")" = smoke-ok
echo '[PASS] MinIO object upload and download'
"""
    run("run", "--rm", "--no-deps", "--env", "SMOKE_OBJECT=infra-smoke-" + uuid4().hex,
        "--entrypoint", "/bin/sh", "minio-init", "-ec", script, capture=False)
    print("[PASS] All infrastructure smoke tests completed.", flush=True)


if __name__ == "__main__":
    main()
