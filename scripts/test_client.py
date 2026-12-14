"""End-to-end check against a running app: status -> stream -> wav -> clone."""
import io
import sys
import time
import wave

import requests

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
TEXT = "Xin chào, đây là ứng dụng bọc ngoài cho VieNeu, chạy được cả trên CPU và GPU."

# 1) wait for the model
deadline = time.time() + 240
s = {}
while time.time() < deadline:
    try:
        s = requests.get(f"{BASE}/api/status", timeout=5).json()
        if s.get("state") in ("ready", "error"):
            break
    except requests.RequestException:
        pass
    time.sleep(1)
print("[status]", s)
assert s.get("state") == "ready", f"not ready: {s}"

# 2) streaming PCM
t0 = time.time()
first = None
total = 0
with requests.post(f"{BASE}/api/speech", json={"text": TEXT, "voice": "Mai Anh", "stream": True}, stream=True) as r:
    r.raise_for_status()
    for chunk in r.iter_content(4096):
        if first is None:
            first = time.time() - t0
        total += len(chunk)
print(f"[stream] ttfa={first*1000:.0f}ms audio={total/2/48000:.2f}s bytes={total}")

# 3) non-streaming WAV
r = requests.post(f"{BASE}/api/speech", json={"text": TEXT, "voice": "Mai Anh", "stream": False})
r.raise_for_status()
open("out_app.wav", "wb").write(r.content)
with wave.open(io.BytesIO(r.content)) as w:
    print(f"[wav] sr={w.getframerate()} ch={w.getnchannels()} dur={w.getnframes()/w.getframerate():.2f}s")

# 4) clone a voice over HTTP
ref = r"D:\Project\tts\VieNeu-TTS\examples\audio_ref\example.wav"
with open(ref, "rb") as fh:
    r = requests.post(f"{BASE}/api/voices", files={"audio": ("ref.wav", fh, "audio/wav")}, data={"name": "Test Clone"})
print("[clone]", r.status_code, r.json().get("voices", r.text)[:3] if r.ok else r.text[:300])
r.raise_for_status()
print("[OK] app verified")
