"""Validate local redirect, TLS validation and API health through Caddy."""
from pathlib import Path
import http.client
import json
import os
import ssl
import subprocess
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = [
    "docker", "compose", "--env-file", ".env.saas",
    "-f", "docker/docker-compose.saas.yml",
    "-f", "docker/docker-compose.saas-api.yml",
    "-f", "docker/docker-compose.saas-gateway.yml",
]


def port(name, default):
    # Compose shell overrides take precedence over the env file.
    env = {}
    for line in (ROOT / ".env.saas").read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return int(os.environ.get(name, env.get(name, str(default))))


def retry(label, check):
    last = "unavailable"
    for _ in range(30):
        try:
            if check():
                print("[PASS] " + label, flush=True)
                return
            last = "unexpected response"
        except Exception as exc:
            last = type(exc).__name__
        time.sleep(2)
    raise SystemExit("[FAIL] " + label + ": " + last)


def main():
    http_port = port("SAAS_HTTP_PORT", 18080)
    https_port = port("SAAS_HTTPS_PORT", 18443)
    url = f"https://localhost:{https_port}/api/health"

    def redirect_ok():
        conn = http.client.HTTPConnection("127.0.0.1", http_port, timeout=5)
        try:
            conn.request("GET", "/api/health", headers={"Host": f"localhost:{http_port}"})
            response = conn.getresponse()
            return response.status == 308 and response.getheader("Location") == url
        finally:
            conn.close()

    retry("HTTP redirects to the expected HTTPS URL (308)", redirect_ok)
    with tempfile.TemporaryDirectory() as directory:
        cert = Path(directory) / "root.crt"

        def export_cert():
            result = subprocess.run(
                COMPOSE + ["cp", "caddy-saas:/data/caddy/pki/authorities/local/root.crt", str(cert)],
                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
            )
            return result.returncode == 0 and cert.is_file() and cert.stat().st_size > 0

        retry("Caddy local CA certificate available", export_cert)
        context = ssl.create_default_context(cafile=str(cert))
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
        )

        def https_ready():
            with opener.open(url, timeout=5) as response:
                data = json.load(response)
                return response.status == 200 and data.get("ok") is True and data.get("state") == "ready"

        retry("HTTPS certificate verified and API ready via Caddy", https_ready)
    print("[PASS] All Mini-SaaS gateway smoke tests completed.")


if __name__ == "__main__":
    main()
