
import argparse
import io
import json
import os
import statistics
import time
import urllib.request
import wave


def main():
    parser = argparse.ArgumentParser(
        description="VieNeu-TTS Docker benchmark"
    )

    parser.add_argument(
        "--url",
        default=os.getenv(
            "VIENEU_BASE_URL",
            "http://127.0.0.1:8765"
        )
    )

    parser.add_argument(
        "--backend",
        choices=["cpu", "gpu"],
        default="cpu"
    )

    parser.add_argument("--voice", default="Mai Anh")

    parser.add_argument(
        "--text",
        default=(
            "Xin chào, đây là bài kiểm thử hiệu năng "
            "tổng hợp giọng nói tiếng Việt trên Docker."
        )
    )

    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=300)

    args = parser.parse_args()

    if args.runs < 1:
        parser.error("--runs must be at least 1")

    if args.warmup < 0:
        parser.error("--warmup cannot be negative")

    if args.timeout < 1:
        parser.error("--timeout must be positive")

    base = args.url.rstrip("/")

    headers = {"Content-Type": "application/json"}

    api_key = os.getenv("VIENEU_API_KEY")
    if api_key:
        headers["X-API-Key"] = api_key

    payload = json.dumps({
        "text": args.text,
        "voice": args.voice,
        "stream": False
    }).encode("utf-8")

    results = []

    print(f"Server: {base}")
    print(f"Backend label: {args.backend.upper()}")
    print(f"Voice: {args.voice}")
    print(f"Runs: {args.runs}")
    print(f"Warm-up: {args.warmup}")
    print()

    for i in range(args.warmup + args.runs):
        req = urllib.request.Request(
            f"{base}/api/speech",
            data=payload,
            headers=headers,
            method="POST"
        )

        start = time.perf_counter()

        with urllib.request.urlopen(
            req, timeout=args.timeout
        ) as response:
            audio = response.read()

        elapsed = time.perf_counter() - start

        with wave.open(io.BytesIO(audio)) as wav:
            duration = wav.getnframes() / wav.getframerate()

        if duration <= 0:
            raise RuntimeError("Invalid audio duration")

        rtf = elapsed / duration

        if i < args.warmup:
            print(f"[Warm-up {i + 1}] RTF = {rtf:.4f}")
        else:
            results.append(rtf)
            test_id = i - args.warmup + 1

            print(
                f"[Test {test_id}] "
                f"Time={elapsed:.2f}s | "
                f"Audio={duration:.2f}s | "
                f"RTF={rtf:.4f}"
            )

    print(f"\n===== DOCKER {args.backend.upper()} BENCHMARK =====")
    print(f"Average RTF: {statistics.mean(results):.4f}")
    print(f"Min RTF: {min(results):.4f}")
    print(f"Max RTF: {max(results):.4f}")
    print("[OK] Benchmark completed")


if __name__ == "__main__":
    main()
