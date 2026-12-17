r"""Launcher: starts the local backend and opens the UI.

    VieNeuTTS.exe                 # auto: CUDA if present, otherwise CPU/ONNX
    VieNeuTTS.exe --backend cpu   # force CPU
    VieNeuTTS.exe --backend gpu   # require GPU (falls back to CPU with a reason)
    VieNeuTTS.exe --port 9000 --no-browser

When frozen into a distributable build, a model bundle next to the executable is
used automatically. A thin install (the default) downloads it once into
%LOCALAPPDATA%\VieNeuTTS and runs offline from there.
"""
from __future__ import annotations
import math
import argparse
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import uvicorn

from app.download import bundle_ready
from app.settings import DEFAULT_PRECISION, environment_precision, read_settings

FROZEN = getattr(sys, "frozen", False)


def bundled_model_dir(root: Path | None = None, *, precision: str | None = None) -> Path | None:
    """models/bundle next to the executable, but only if it is usable.

    A thin install ships without weights and a half-finished copy is not an
    error: returning None lets the app download what is missing instead of
    failing later with a cryptic ONNX Runtime error.
    """
    if root is None:
        if not FROZEN:
            return None
        root = Path(sys.executable).parent
    candidate = Path(root) / "models" / "bundle"
    return candidate if bundle_ready(candidate, precision or environment_precision() or DEFAULT_PRECISION) else None


def resolve_model_dir(configured: str | None, data_dir: Path, saved_precision: str) -> Path | None:
    if configured:
        return Path(configured)
    if not FROZEN:
        return None

    requested = environment_precision() or saved_precision
    bundled = bundled_model_dir(precision=requested)
    if bundled is not None:
        return bundled

    cached = data_dir / "models" / "bundle"
    if bundle_ready(cached, requested):
        return cached

    # Prefer a complete installed bundle to starting a download. The server
    # selects the available precision or reports an incompatible env override.
    alternate = "int8" if requested == DEFAULT_PRECISION else DEFAULT_PRECISION
    return bundled_model_dir(precision=alternate)


def check_japanese_dependencies() -> None:
    from importlib.metadata import version

    from kokoro_onnx.tokenizer import Tokenizer

    from app.japanese import _japanese_g2p, japanese_installed

    if not japanese_installed() or not _japanese_g2p().tagger("こんにちは。"):
        raise RuntimeError("Japanese text processing dependencies are incomplete")
    version("kokoro-onnx")
    Tokenizer()
    print("[vieneu] Japanese engine and dictionary are available.")


def already_running(host: str, port: int, timeout: float = 1.5) -> bool:
    """True when *our* app (not some other program) answers on the port."""
    try:
        with urlopen(f"http://{host}:{port}/api/health", timeout=timeout) as response:
            return response.status == 200
    except (URLError, OSError):
        return False


def start_background(host: str, port: int, data_dir: Path) -> None:
    command = [sys.executable]
    if not FROZEN:
        command.append(str(Path(__file__).resolve()))
    command.extend(arg for arg in sys.argv[1:] if arg != "--background")

    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "server.log"
    options = {
        "cwd": str(Path(__file__).resolve().parent),
        "stdin": subprocess.DEVNULL,
        "stdout": None,
        "stderr": None,
        "close_fds": True,
    }
    if os.name == "nt":
        options["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        options["start_new_session"] = True

    with log_path.open("ab") as log:
        options["stdout"] = log
        options["stderr"] = subprocess.STDOUT
        process = subprocess.Popen(command, **options)

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if already_running(host, port, timeout=0.25):
            print(f"[vieneu] running in background at http://{host}:{port}")
            print(f"[vieneu] log: {log_path}")
            return
        if process.poll() is not None:
            raise RuntimeError(
                f"Background server exited during startup. Check {log_path}"
            )
        time.sleep(0.25)

    print(f"[vieneu] background server started (PID {process.pid})")
    print(f"[vieneu] startup is still in progress; log: {log_path}")


def stop_background(host: str, port: int) -> None:
    url = f"http://{host}:{port}"
    if not already_running(host, port):
        print(f"[vieneu] no server is running at {url}")
        return

    request = Request(f"{url}/api/shutdown", data=b"", method="POST")
    try:
        with urlopen(request, timeout=3) as response:
            if response.status != 202:
                raise RuntimeError(
                    f"Unexpected shutdown response: HTTP {response.status}"
                )
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"Could not stop the server (HTTP {exc.code}): {detail}"
        ) from exc
    except URLError as exc:
        raise RuntimeError(f"Could not contact the server at {url}: {exc}") from exc

    print(f"[vieneu] shutdown requested for {url}")


def main() -> None:
    p = argparse.ArgumentParser(description="VieNeu-TTS wrapper app")
    p.add_argument("--backend", choices=["auto", "cpu", "gpu"],
                   default=os.environ.get("VIENEU_BACKEND_MODE", "auto"))
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("VIENEU_APP_PORT", "8765")))
    p.add_argument("--model-dir", default=os.environ.get("VIENEU_MODEL_DIR") or None)
    p.add_argument("--no-browser", action="store_true")
    lifecycle = p.add_mutually_exclusive_group()
    lifecycle.add_argument("--background", action="store_true",
                           help="run the server in the background")
    lifecycle.add_argument("--stop", action="store_true",
                           help="stop a background server")
    lifecycle.add_argument("--check-japanese", action="store_true",
                           help="verify Japanese runtime dependencies without downloading models")
    p.add_argument(
        "--default-rpm",
        type=int,
        default=None,
        help="Default requests per minute for API clients",
    )

    p.add_argument(
        "--webhook-timeout",
        type=float,
        default=None,
        help="Batch webhook timeout in seconds",
    )
    args = p.parse_args()
    if args.default_rpm is not None:
        if args.default_rpm < 1:
            p.error("--default-rpm must be positive")

        os.environ["VIENEU_DEFAULT_RPM"] = str(args.default_rpm)

    if args.webhook_timeout is not None:
        if not math.isfinite(args.webhook_timeout) or args.webhook_timeout <= 0:
            p.error("--webhook-timeout must be positive and finite")

        os.environ["VIENEU_WEBHOOK_TIMEOUT"] = str(args.webhook_timeout)

    if args.stop:
        stop_background(args.host, args.port)
        return

    if args.check_japanese:
        check_japanese_dependencies()
        return

    from app.server import DATA, MODE, app

    url = f"http://{args.host}:{args.port}"
    open_browser = MODE == "desktop" and not args.no_browser

    if already_running(args.host, args.port):
        print(f"[vieneu] already running at {url}")
        if open_browser:
            webbrowser.open(url)
        return

    if args.background:
        start_background(args.host, args.port, DATA)
        return

    settings = read_settings(DATA)
    model_dir = resolve_model_dir(args.model_dir, DATA, settings.precision)

    if model_dir is not None:
        # Everything the engine opens is on disk, so a Hub call would only add a
        # network round-trip; the SDK still asks for the optional voices file on
        # every launch, which costs a timeout before ready on offline machines.
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        source = str(model_dir)
    elif FROZEN:
        source = "download on first launch"
    else:
        source = "hf-cache"

    app.state.prefer = args.backend
    app.state.model_dir = model_dir

    print(f"[vieneu] backend={args.backend} models={source} -> {url}")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="info"))
    app.state.shutdown = lambda: setattr(server, "should_exit", True)
    server.run()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        # A packaged app is usually started by double-click: keep the window
        # open so the error is readable instead of vanishing.
        import traceback

        traceback.print_exc()
        print(f"\n[vieneu] failed to start: {exc}")
        if FROZEN and "--check-japanese" not in sys.argv and sys.stdin is not None and sys.stdin.isatty():
            input("Press Enter to close…")
        raise
