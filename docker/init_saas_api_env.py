"""Extend the ignored local .env.saas without replacing existing credentials."""
from pathlib import Path
from secrets import token_hex
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env.saas"


def main():
    if not ENV.is_file():
        raise SystemExit("Run python docker/init_saas_env.py first.")
    ignored = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", ".env.saas"], cwd=ROOT
    )
    if ignored.returncode != 0:
        raise SystemExit("Ensure .env.saas is ignored and untracked before adding secrets.")

    text = ENV.read_text(encoding="utf-8-sig")
    def matches(name):
        return re.findall(rf"(?m)^[ \t]*{re.escape(name)}[ \t]*=[ \t]*([^\r\n]*)", text)

    required = ("VIENEU_DATABASE_URL", "VIENEU_REDIS_URL")
    for name in required:
        values = matches(name)
        if len(values) != 1 or not values[0].strip() or "GENERATE_" in values[0]:
            raise SystemExit(f"Invalid/missing {name}; check .env.saas privately.")

    keys = matches("SAAS_ADMIN_KEY")
    ports = matches("SAAS_API_PORT")
    if keys and (len(keys) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", keys[0].strip())):
        raise SystemExit("Invalid/duplicate SAAS_ADMIN_KEY; fix privately.")
    if ports and (len(ports) != 1 or not ports[0].strip().isdigit()
                  or not 1 <= int(ports[0]) <= 65535):
        raise SystemExit("Invalid/duplicate SAAS_API_PORT; fix privately.")

    additions = []
    if not keys:
        additions.append("SAAS_ADMIN_KEY=" + token_hex(32))
    if not ports:
        additions.append("SAAS_API_PORT=18765")
    if additions:
        with ENV.open("a", encoding="utf-8", newline="\n") as file:
            file.write("\n# Local Mini-SaaS API (never commit credentials)\n")
            file.write("\n".join(additions) + "\n")
        print("[OK] Mini-SaaS API settings added; existing credentials unchanged.")
    else:
        print("[OK] Mini-SaaS API settings already exist; left unchanged.")


if __name__ == "__main__":
    main()
