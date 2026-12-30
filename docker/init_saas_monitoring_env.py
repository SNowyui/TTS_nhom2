"""Prepare local Grafana settings without exposing or replacing existing secrets."""
from pathlib import Path
from secrets import token_hex
import os
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env.saas"


def main():
    if not ENV.is_file() or ENV.is_symlink():
        raise SystemExit("Run python docker/init_saas_env.py first.")
    ignored = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", ".env.saas"], cwd=ROOT
    )
    if ignored.returncode != 0:
        raise SystemExit("Ensure .env.saas is ignored and untracked; refusing to write secrets.")
    text = ENV.read_text(encoding="utf-8-sig")

    def values(name):
        return re.findall(rf"(?m)^[ \t]*{re.escape(name)}[ \t]*=[ \t]*([^\r\n]*)", text)

    key = values("SAAS_ADMIN_KEY")
    if len(key) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", key[0].strip()):
        raise SystemExit("Missing/invalid SAAS_ADMIN_KEY; run python docker/init_saas_api_env.py.")
    password = values("GRAFANA_ADMIN_PASSWORD")
    if password and (len(password) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", password[0].strip())):
        raise SystemExit("Invalid/duplicate GRAFANA_ADMIN_PASSWORD; fix privately.")
    for name, found in (("SAAS_ADMIN_KEY", key), ("GRAFANA_ADMIN_PASSWORD", password)):
        if name in os.environ and (not found or os.environ[name] != found[0].strip()):
            raise SystemExit(f"Shell {name} overrides .env.saas; remove the override before continuing.")

    if not password:
        with ENV.open("a", encoding="utf-8", newline="\n") as f:
            f.write("\n# Local Grafana initial administrator password (never commit)\n")
            f.write("GRAFANA_ADMIN_PASSWORD=" + token_hex(24) + "\n")
        print("[OK] Grafana password added; existing API credentials unchanged.")
    else:
        print("[OK] Grafana password already configured; left unchanged.")
    print("[OK] API admin key available for Compose secret; no key printed or copied to config.")


if __name__ == "__main__":
    main()
