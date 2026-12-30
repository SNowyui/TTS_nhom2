"""Append only the missing Worker configuration, without changing old secrets."""
import base64
import os
from pathlib import Path
import re
import secrets
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env.saas"


def main():
    if not ENV.is_file() or ENV.is_symlink():
        raise SystemExit("Run python docker/init_saas_env.py first.")
    result = subprocess.run(["git", "check-ignore", "--quiet", "--", ".env.saas"], cwd=ROOT)
    if result.returncode != 0:
        raise SystemExit(".env.saas must be ignored and untracked.")
    values = {}
    for line in ENV.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        if name in values:
            raise SystemExit(f"Duplicate setting {name}; fix privately first.")
        values[name] = value.strip()
    required = ("VIENEU_DATABASE_URL", "VIENEU_REDIS_URL", "VIENEU_S3_ENDPOINT",
                "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "SAAS_ADMIN_KEY")
    for name in required:
        if not values.get(name) or "GENERATE_" in values[name]:
            raise SystemExit(f"Missing or invalid {name}; check .env.saas privately.")
    for name in (*required, "VIENEU_BATCH_WEBHOOK_KEY", "VIENEU_S3_PUBLIC_ENDPOINT",
                 "SAAS_MINIO_PORT"):
        if name in os.environ and os.environ[name] != values.get(name):
            raise SystemExit(f"Shell {name} overrides .env.saas; remove the override first.")
    port = values.get("SAAS_MINIO_PORT", "19000")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise SystemExit("Invalid SAAS_MINIO_PORT.")
    key = values.get("VIENEU_BATCH_WEBHOOK_KEY")
    if key is not None and not re.fullmatch(r"[A-Za-z0-9_-]{43}=", key):
        raise SystemExit("Invalid VIENEU_BATCH_WEBHOOK_KEY; do not rotate an existing key automatically.")
    if key is not None and len(base64.urlsafe_b64decode(key)) != 32:
        raise SystemExit("Invalid VIENEU_BATCH_WEBHOOK_KEY.")
    default_public = f"http://127.0.0.1:{port}"
    if "VIENEU_S3_PUBLIC_ENDPOINT" in values and values["VIENEU_S3_PUBLIC_ENDPOINT"] != default_public:
        raise SystemExit("VIENEU_S3_PUBLIC_ENDPOINT differs from the local MinIO port; check privately.")
    additions = []
    if key is None:
        additions.append("VIENEU_BATCH_WEBHOOK_KEY=" + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"))
    if "VIENEU_S3_PUBLIC_ENDPOINT" not in values:
        additions.append("VIENEU_S3_PUBLIC_ENDPOINT=" + default_public)
    if additions:
        with ENV.open("a", encoding="utf-8", newline="\n") as f:
            f.write("\n# Local Batch Worker (never commit secrets)\n" + "\n".join(additions) + "\n")
        print("[OK] Worker settings added; existing credentials unchanged.")
    else:
        print("[OK] Worker settings already configured; left unchanged.")
    print("[OK] MinIO public endpoint matches the local port; webhook key not printed.")


if __name__ == "__main__":
    main()
