"""Generate a local env file; never overwrite existing credentials."""
from pathlib import Path
from secrets import token_hex
import sys

ROOT = Path(__file__).resolve().parents[1]
example = ROOT / ".env.saas.example"
target = ROOT / ".env.saas"

if target.exists():
    print(".env.saas already exists; left unchanged.")
    sys.exit(0)

config = example.read_text(encoding="utf-8")
for marker in ("GENERATE_POSTGRES_PASSWORD", "GENERATE_REDIS_PASSWORD", "GENERATE_MINIO_PASSWORD"):
    if marker not in config:
        raise SystemExit(f"Missing placeholder: {marker}")
    config = config.replace(marker, token_hex(24))

try:
    # Exclusive creation makes a concurrent invocation safe, too.
    with target.open("x", encoding="utf-8", newline="\n") as f:
        f.write(config)
except FileExistsError:
    print(".env.saas already exists; left unchanged.")
    sys.exit(0)
if sys.platform != "win32":
    target.chmod(0o600)
print("Created .env.saas. Do not commit or share it.")
