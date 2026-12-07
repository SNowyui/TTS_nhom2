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

import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import uvicorn

from app.download import bundle_ready
from app.settings import read_settings

FROZEN = getattr(sys, "frozen", False)


def _precision() -> str:
    """Same fallback as the backend: anything unknown means fp32."""
    value = os.environ.get("VIENEU_PRECISION", "fp32").strip().lower()
    return value if value in ("fp32", "int8") else "fp32"


def bundled_model_dir(root: Path | None = None) -> Path | None:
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
    return candidate if bundle_ready(candidate, _precision()) else None


def already_running(host: str, port: int) -> bool:
    """True when *our* app (not some other program) answers on the port."""
    try:
        with urlopen(f"http://{host}:{port}/api/health", timeout=1.5) as response:
            return response.status == 200
    except (URLError, OSError):
        return False


def main() -> None:
    p = argparse.ArgumentParser(description="VieNeu-TTS wrapper app")
    p.add_argument("--backend", choices=["auto", "cpu", "gpu"],
                   default=os.environ.get("VIENEU_BACKEND_MODE", "auto"))
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("VIENEU_APP_PORT", "8765")))
    p.add_argument("--model-dir", default=os.environ.get("VIENEU_MODEL_DIR") or None)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args()

    from app.server import DATA, MODE, app

    url = f"http://{args.host}:{args.port}"
    open_browser = MODE == "desktop" and not args.no_browser

    if already_running(args.host, args.port):
        print(f"[vieneu] already running at {url}")
        if open_browser:
            webbrowser.open(url)
        return

    os.environ.setdefault("VIENEU_PRECISION", read_settings(DATA).precision)
    model_dir = Path(args.model_dir) if args.model_dir else bundled_model_dir()

    if model_dir is None and FROZEN:
        cached = DATA / "models" / "bundle"
        if bundle_ready(cached, _precision()):
            model_dir = cached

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
        if FROZEN and sys.stdin is not None and sys.stdin.isatty():
            input("Press Enter to close…")
        raise
