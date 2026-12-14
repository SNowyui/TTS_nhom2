# AGENTS.md — vieneu-tts-app

This file gives AI coding agents the architecture, invariants, commands, and team conventions needed to work safely in this repository.

## 1. Project Overview

**Architecture: 1 Core – 2 Outputs**
- **Shared Core:** Python (`FastAPI` + `vieneu` SDK over ONNX Runtime on CPU or PyTorch/CUDA on GPU) + Vanilla HTML/CSS/JS frontend (no frontend build step).
- **Output 1 — Windows Desktop App:** Frozen with PyInstaller + Inno Setup (`packaging/build.ps1`), targeting end users. Opens the local Web UI on `http://127.0.0.1:8765` in the user's browser. Supports thin installer (downloads ONNX weights on first launch) and `-Full` offline installer.
- **Output 2 — Multi-user Server:** Docker (`Dockerfile.cpu` / `Dockerfile.gpu` + `docker-compose.yml`), exposing Web UI and HTTP API with optional API key auth, CORS, and CPU queue limiting.

For the 4-week roadmap and 5-intern task split, see `docs/ke-hoach-4-tuan.md` and `docs/ke-hoach-tuan-1.tex`.

---

## 2. Repository Layout

### Active Application Code
- `run.py` — CLI launcher (`--backend auto|cpu|gpu`, `--host`, `--port`, `--model-dir`, `--no-browser`). Detects already-running instance via `/api/health`, resolves offline model bundle, sets `HF_HUB_OFFLINE=1` when local weights are ready, and starts `uvicorn`.
- `app/server.py` — FastAPI app, lifespan model loading thread, HTTP endpoints (`/`, `/api/status`, `/api/voices`, `/api/speech`, `/api/health`), and `_user_data_dir()` (`DATA`).
- `app/backend.py` — Engine selection (`detect_backend`, `probe_gpu`), `Runtime` lifecycle (`load`, `warmup`, `voices`, `synth`, `open_stream`, `add_voice`), and thread-isolated `Stream` producer.
- `app/download.py` — Resumable ONNX model downloader and `model-manifest.json` integrity checker (`bundle_ready`, `write_manifest`, `ensure_models`).
- `app/static/index.html` — Web UI (being split into `app/static/css/` and `app/static/js/` without a bundler).
- `packaging/` — Windows build pipeline: `build.ps1`, `vieneu.spec`, `installer.iss`, `runtime_hook.py`.
- `docker/` — CPU server image and Compose deployment; `.dockerignore` keeps local data and weights out of the build context.
- `tests/` — Existing automated tests (`test_backend.py`, `test_streaming.py`, `test_download.py`, `test_wav_name.mjs`).
- `requirements.txt` — Core runtime dependencies (CPU-safe, **no** `torch`, **no** desktop-only packages).

### Reference & Generated Directories (Do Not Edit Directly)
- `VieNeu-TTS/` — Upstream reference repo. **Read-only reference** (useful examples: `apps/srt_speech.py`, `apps/user_voices.py`, `docker/Dockerfile.cpu`, `docker/Dockerfile.gpu`). Do not modify files inside `VieNeu-TTS/`.
- `build/`, `dist/`, `release/`, `models/`, `data/`, `.venv/` — Local build outputs, weights, runtime data, and virtualenv. Never commit these.
- `scripts/` — Manual smoke tests and diagnostic scripts.
- `benchmarks/` — Docker performance and RTF benchmarks.

---

## 3. Setup, Run & Verification Commands

All Python commands use the workspace `.venv`:

```powershell
# Run existing test suite (MUST pass before every PR/merge)
.venv\Scripts\python.exe -m unittest discover -s tests -v
node tests\test_wav_name.mjs

# Run app locally (CPU or auto GPU)
.venv\Scripts\python.exe run.py --backend cpu --port 8765

# Run the CPU server container (VIENEU_API_KEY is optional on trusted networks)
docker compose -f docker\docker-compose.yml up --build

# Build Windows installer (thin / full)
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Full
```

---

## 4. Critical Invariants (Do Not Break)

1. **Never hold `_cpu_lock` inside an async/HTTP generator.**
   - ONNX CPU inference is single-tenant (`Runtime._cpu_lock`). On CUDA, `Runtime._guard()` returns `nullcontext()`.
   - `Stream` in `app/backend.py` runs generation in a worker thread that always exits and releases `_guard()` when `Stream.close()` is called (Stop button, tab reload, dropped connection).
   - Any new synthesis or batch pipeline touching `Runtime` **must** acquire `Runtime._guard()` inside a worker thread/context that is guaranteed to release on cancellation.

2. **Never write runtime state into the install/app directory.**
   - Installed Windows apps live in a read-only directory. All writable data (`user_voices.json`, `settings.json`, downloaded models, batch temp files) **must** go under `DATA` (`_user_data_dir()` in `app/server.py`, or `VIENEU_DATA_DIR` when configured for Docker).

3. **Keep Desktop packaging dependencies out of `requirements.txt`.**
   - `pyinstaller` belongs only in `requirements-desktop.txt`. `requirements.txt` must stay clean and Linux/Docker-friendly (and CPU-only by default; CUDA `torch` is installed separately).

4. **Preserve `HF_HUB_DISABLE_SYMLINKS=1` on Windows.**
   - Set at the top of `app/backend.py` before `vieneu`/`huggingface_hub` are imported. Windows Hub symlinks break ONNX Runtime external-data loading.

5. **Keep `model-manifest.json` integrity intact.**
   - `bundle_ready()` in `app/download.py` verifies every required ONNX file exists at its exact recorded size so interrupted downloads self-repair. Do not bypass `bundle_ready()`.

6. **Keep heavy work off the FastAPI event loop.**
   - Voice cloning (`rt.add_voice`) and batch synthesis take seconds; run them via `run_in_threadpool` or background worker threads so `/api/status` and `/api/health` never stall.
7. **Keep server middleware bounded and cancellation-safe.**
   - In server mode, protect API routes with `X-API-Key` when configured; exempt only `/api/health` and CORS preflight. CPU admission covers synthesis and voice cloning and is released only after the full response, including a stream, completes.

---

## 5. Current HTTP API Surface (`app/server.py`)

| Method & Path | Purpose |
|---|---|
| `GET /` | Serves `app/static/index.html` (mount `/static` for split CSS/JS). |
| `GET /api/health` | Liveness/readiness check (`{"ok": bool, "state": "loading"|"ready"|"error"}`). |
| `GET /api/status` | Full runtime status: `state`, `engine`, `device`, `precision`, `gpu`, `load_seconds`, `sample_rate` (48000), `voices`, `error`, `download`. |
| `GET /api/voices` | Lists available preset + cloned voices (`[{"id", "label"}]`). |
| `POST /api/voices` | Multipart form (`name`, `audio`) to clone a voice and persist to `VOICES_FILE`. |
| `POST /api/speech` | JSON `{text, voice, stream}`. Returns `audio/pcm` (`s16le`, 48kHz, mono) when `stream=true`, or `audio/wav` when `stream=false`. |

Implemented server-mode options: optional `X-API-Key` auth, origin allowlisting via `VIENEU_CORS_ORIGINS`, and bounded CPU inference admission via `VIENEU_CPU_QUEUE_SIZE`. Batch synthesis and settings endpoints are implemented. See `docs/API_CONTRACT.md` for the current API contract.

---

## 6. Team Ownership & Git Workflow

| Member | Ownership |
|---|---|
| **TTS-1** | `app/backend.py`, `app/server.py`, Auth/CORS/Queue, `docs/API_CONTRACT.md` |
| **TTS-2** | `app/static/` (HTML/CSS/Vanilla JS, 4-tab UI, Web Audio, mic recording) |
| **TTS-3** | `app/text_proc.py`, `app/batch.py` (Vietnamese text chunking, `.txt`/`.srt`/`.docx`, WAV/ZIP merge) |
| **TTS-4** | `run.py`, `requirements-desktop.txt`, `packaging/`, `docker/` |
| **TTS-5** | `docs/TEST_CASES.md`, `.github/workflows/`, manual QA, integration, benchmark, `README.md` |

- Never push directly to `main`; branch as `feat/<name>-<task>` and require at least 1 reviewer before merge.
- Always run the existing test commands in Section 3 after edits; no new unit tests are required unless fixing a regression in core locking/downloading.

---

## 7. Internal TTS Microservice Roadmap & Conventions

For the next phase transitioning `vieneu-tts-app` into a shared **Internal TTS Microservice** (see `internal_docs/ke-hoach-giao-viec-microservice.pdf`), follow these conventions:

- **Server-mode only:** Multi-key auth, per-client rate limiting, usage logging, and the Admin UI panel activate only when `VIENEU_MODE=server`; `desktop` mode must keep its existing behavior unchanged.
- **API Keys & Storage:** Store client keys in `DATA` as SHA-256 hashes (never store or log plain-text keys), while keeping single-key `VIENEU_API_KEY` backward compatible.
- **Admin Endpoints (`X-Admin-Key` vs `VIENEU_ADMIN_KEY`):**
  - `POST /api/admin/keys`, `GET /api/admin/keys`, `POST /api/admin/keys/{client_id}/revoke`, and `GET /api/admin/usage` (disabled with `403` when `VIENEU_ADMIN_KEY` is unset).
- **Audio Formats & CPU Queue:** `mp3` and `ogg` outputs apply only to `stream=false` (or Batch results); return `400` if `POST /api/speech` receives `stream=true` with `format` `mp3`/`ogg`. `POST /api/batch` must share the CPU admission policy with `POST /api/speech` and `POST /api/voices`.
- **Batch Webhooks:** When `webhook_url` is provided, POST status JSON (`job_id`, `state`, `result_url`, `error`, `timestamp`) with optional `X-VieNeu-Signature: sha256=<hex>` (HMAC-SHA256 over the raw body).
