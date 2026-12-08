
import io
import time
import wave
import statistics
import urllib.request
import json

BASE = "http://127.0.0.1:8765"

TEXT = (
    "Xin chào, đây là bài kiểm thử hiệu năng "
    "tổng hợp giọng nói tiếng Việt trên Docker CPU."
)

payload = json.dumps({
    "text": TEXT,
    "voice": "Mai Anh",
    "stream": False
}).encode("utf-8")

results = []

for i in range(4):
    req = urllib.request.Request(
        f"{BASE}/api/speech",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    start = time.perf_counter()

    with urllib.request.urlopen(req, timeout=300) as response:
        audio = response.read()

    elapsed = time.perf_counter() - start

    with wave.open(io.BytesIO(audio)) as wav:
        duration = wav.getnframes() / wav.getframerate()

    rtf = elapsed / duration

    if i == 0:
        print(f"[Warm-up] RTF = {rtf:.4f}")
    else:
        results.append(rtf)
        print(
            f"[Test {i}] "
            f"Time={elapsed:.2f}s | "
            f"Audio={duration:.2f}s | "
            f"RTF={rtf:.4f}"
        )

print("\n===== DOCKER CPU BENCHMARK =====")
print(f"Average RTF: {statistics.mean(results):.4f}")
print(f"Min RTF: {min(results):.4f}")
print(f"Max RTF: {max(results):.4f}")
print("[OK] Benchmark completed")
