"""Verify real preset-voice WAV synthesis through each local Caddy API replica.
Run from project root after test_saas_replica.py passes. No throughput claim:
two short sequential requests, no changes to existing users, no secrets printed.
"""
import io
import json
from pathlib import Path
import ssl
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler, HTTPSHandler
from uuid import uuid4
import wave

from test_saas_replica import COMPOSE, PRIMARY, REPLICA, ROOT, SmokeFailure, env_value, require


def run():
    port = int(env_value("SAAS_HTTPS_PORT", "18443"))
    base = f"https://localhost:{port}"
    admin_key = env_value("SAAS_ADMIN_KEY")
    if not admin_key:
        raise SmokeFailure("SAAS_ADMIN_KEY is missing")
    with tempfile.TemporaryDirectory() as directory:
        cert = Path(directory) / "root.crt"
        result = subprocess.run(COMPOSE + ["cp", "caddy-saas:/data/caddy/pki/authorities/local/root.crt", str(cert)],
                                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        require(result.returncode == 0 and cert.is_file(), "Caddy public CA exported")
        context = ssl.create_default_context(cafile=str(cert))
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))

        def http(path, headers=None, payload=None, timeout=15):
            head = dict(headers or {})
            data = None
            if payload is not None:
                head["Content-Type"] = "application/json"
                data = json.dumps(payload).encode("utf-8")
            request = Request(base + path, data=data, headers=head)
            try:
                with opener.open(request, timeout=timeout) as response:
                    return response.status, response.headers, response.read()
            except HTTPError as exc:
                with exc:
                    return exc.code, exc.headers, exc.read()

        admin = {"X-Admin-Key": admin_key}
        cid = "speech-replica-" + uuid4().hex[:16]
        code, _, body = http("/api/admin/keys", admin, {
            "client_id": cid, "project": "Replica preset speech smoke test", "plan_id": "free", "scopes": ["tts"]})
        require(code == 201, "Temporary Free key created")
        try:
            client = {"X-API-Key": json.loads(body)["api_key"]}
            code, _, body = http("/api/voices", client)
            require(code == 200, "Authenticated voice listing")
            voice = next((v["id"] for v in json.loads(body)["voices"]
                          if not v.get("is_custom") and v.get("lang", "vi") == "vi"), None)
            require(bool(voice), "Vietnamese preset voice selected")
            payload = {"text": "Xin chào, đây là bài kiểm thử cân bằng tải.",
                       "voice": voice, "lang": "vi", "stream": False, "format": "wav"}
            seen = set()
            for i in range(1, 3):
                start = time.perf_counter()
                code, head, audio = http("/lb/api/speech", client, payload, timeout=240)
                elapsed = time.perf_counter() - start
                upstream = (head.get("X-VieNeu-Upstream") or "").removeprefix("tcp/")
                require(code == 200, f"Speech request {i} HTTP 200 (received {code})")
                require(upstream in {PRIMARY, REPLICA}, f"Speech request {i} has expected upstream identity")
                require(head.get_content_type() in {"audio/wav", "audio/x-wav", "audio/wave"},
                        f"Speech request {i} returns WAV content type")
                with wave.open(io.BytesIO(audio), "rb") as wav:
                    frames, rate = wav.getnframes(), wav.getframerate()
                    actual = wav.readframes(frames)
                    require(frames > 0 and rate > 0 and len(actual) == frames * wav.getsampwidth() * wav.getnchannels(),
                            f"Speech request {i} contains complete WAV audio frames")
                    print(f"[INFO] {upstream} | audio={frames/rate:.2f}s | wall={elapsed:.2f}s | {rate} Hz | {len(audio)} bytes", flush=True)
                seen.add(upstream)
            require(seen == {PRIMARY, REPLICA}, "Real preset speech succeeded on both API replicas")
        finally:
            code, _, _ = http("/api/admin/keys/" + cid + "/revoke", admin, {})
            require(code == 200, "Only the temporary smoke-test key was revoked")
        print("[PASS] Real WAV synthesis via both replicas completed. Sequential smoke test; not a throughput benchmark.")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        print("[FAIL] " + (str(exc) if isinstance(exc, SmokeFailure) else type(exc).__name__))
        raise SystemExit(1)
