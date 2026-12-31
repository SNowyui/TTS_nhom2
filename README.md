# VieNeu-TTS wrapper app

A local wrapper around [VieNeu-TTS](https://github.com/pnnbao97/VieNeu-TTS): one
FastAPI sidecar + one static UI, running on **CPU (ONNX Runtime, torch-free)** or
**GPU (PyTorch + CUDA)** with the same code path. The backend picks the engine at
startup and reports what it got, so the UI can show it honestly.

## Install on another PC (no Python needed)

| Windows package | Vietnamese weights | Japanese support |
|---|---|---|
| `VieNeuTTS-Setup-1.0.0.exe` (thin) | Downloads on first launch | Includes UniDic Lite. Downloads Kokoro on first use. |
| `VieNeuTTS-Setup-1.0.0-full.exe` | Bundles Vietnamese fp32 | Same Japanese setup as thin |
| `VieNeuTTS-win64-cpu.zip` / `-full.zip` | Matches the corresponding installer | Same as above |

For a fully offline Japanese setup, copy all three verified files from a working
`DATA/models/ja/` cache to the same location on the destination PC. The Japanese
weights are separate from the installer and the Vietnamese bundle.

The download shows real progress in the UI ("downloading model… 42%",
`done/total MB`) and resumes if it is interrupted; a bundle that does not match
the recorded `model-manifest.json` is repaired on the next launch, so a killed
download cannot leave the app permanently broken. Weights land in
`%LOCALAPPDATA%\VieNeuTTS\models\bundle` (kept across upgrades and uninstall),
so the install directory stays read-only.

The Windows packaging workflow reports the actual thin installer, ZIP, unpacked
folder and dictionary sizes in MiB in its run summary. The dictionary is already
included in the unpacked folder. For a full build, check the output of
`packaging/build.ps1 -Full` with your local Vietnamese weights.

Both contain the Python runtime and every dependency — the target machine needs
nothing installed. Install location: `%LOCALAPPDATA%\Programs\VieNeuTTS`
(per-user, **no admin rights**).

**Unsigned binary warning:** the executable has no code-signing certificate, so
Windows SmartScreen shows *"Windows protected your PC"* on first run — *More
info → Run anyway*. Signing it (or buying a certificate) removes that prompt;
nothing else changes.

### Rebuilding

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1        # thin (default), downloads on first run
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Full  # bundled weights, offline install
```

Each run freezes the app, zips it, and compiles the matching installer. It needs
the venv from `requirements-desktop.txt`; Inno Setup 6 is required only for the `.exe`
(without it you still get the zip). Both installers share one AppId, so installing
one over the other replaces it cleanly. `-Full` writes the model manifest next to
the copied weights, which is how the app tells a complete bundle from a truncated
one.

**What the CPU build cannot do:** it excludes torch/transformers, so it reports
`CPU only: torch not installed`. For GPU on a packaged app you would need a
second `[cuda]` build (torch + CUDA ≈ +3 GB).

## Run it

```powershell
# CPU (no torch needed)
.venv\Scripts\python.exe run.py

# Keep the model loaded in the background between browser sessions
.venv\Scripts\python.exe run.py --background
.venv\Scripts\python.exe run.py --stop

# Force CPU, fully offline from a local weights bundle
.venv\Scripts\python.exe run.py --backend cpu --model-dir models\bundle

# GPU box: install CUDA torch first, then run normally
pip install torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
pip install "transformers==4.57.6"
python run.py --backend gpu
```

The normal command runs in the foreground and stops with **Ctrl+C**. Use
`--background` to keep the model loaded after closing the browser; `--stop`
gracefully shuts it down. Background logs are written to `data/server.log`
(or `%LOCALAPPDATA%\VieNeuTTS\server.log` in the packaged app).
Opens `http://127.0.0.1:8765` (`--port`, `--host`, `--no-browser` available).

## 3.1. Gợi ý lựa chọn model tiếng Nhật

| Model / Engine | Runtime | Đánh giá và khuyến nghị |
| --- | --- | --- |
| [Kokoro-82M (kokoro-onnx)](https://huggingface.co/hexgrad/Kokoro-82M) | ONNX Runtime. Dự án dùng CPU cho giọng Nhật. | **Lựa chọn chính.** Model 82 triệu tham số, giấy phép Apache-2.0, dùng Misaki để chuyển chữ Nhật sang âm vị. Phù hợp với mục tiêu chạy trên CPU và dùng lại model đã tải khi không có mạng. |
| [VOICEVOX Core](https://github.com/VOICEVOX/voicevox_core) | ONNX Runtime qua C API hoặc Python, hỗ trợ CPU và GPU. | Có nhiều giọng nhân vật tiếng Nhật, phù hợp khi cần thêm lựa chọn giọng. Kiểm tra điều khoản của từng giọng trước khi sử dụng. |
| [Style-Bert VITS2](https://github.com/litagin02/Style-Bert-VITS2) | PyTorch. GPU phù hợp cho huấn luyện và tinh chỉnh mô hình. | Phù hợp khi cần điều khiển biểu cảm hoặc tinh chỉnh giọng. Cân nhắc cho nhánh Server GPU khi có nhu cầu. |

## 3.2. Chạy Kokoro-82M trong dự án

Japanese speech uses Kokoro ONNX on CPU and Misaki's Japanese G2P. Run these
commands with the same Python environment you use to start the app:

```sh
python -m pip install -r requirements.txt
python run.py --backend cpu
```

The standard requirements install UniDic Lite with its dictionary included.
Use the commands above when updating an existing source installation.
The Windows build checks the packaged dictionary with `VieNeuTTS.exe --check-japanese`.

1. Cài `requirements.txt` để có Kokoro ONNX, Misaki và từ điển UniDic Lite.
   Yêu cầu tiếng Nhật đầu tiên tải `config.json`, `kokoro-v1.0.onnx` và `voices-v1.0.bin`
   (tổng khoảng 354 MB) vào `DATA/models/ja/`, kiểm tra SHA-256 rồi dùng lại
   các tệp đã tải. Khi Kokoro đang nạp, API trả `503` kèm `Retry-After: 2`.
   Giao diện tự chờ và gửi lại nội dung khi `/api/status` báo `japanese.state`
   là `ready`. Nếu tải lỗi, kiểm tra `japanese.error` rồi thử lại.
2. `JapaneseRuntime` trong `app/japanese.py` nạp Kokoro theo nhu cầu và dùng
   chung khóa CPU của VieNeu để hai engine không suy luận đồng thời trong cùng
   tiến trình. Tải tệp model diễn ra ngoài khóa. Âm thanh Kokoro được lấy mẫu
   lại từ 24 kHz lên 48 kHz, mono PCM 16-bit.
3. `GET /api/voices` trả trường `lang` cho cả giọng Việt (`vi`) và Nhật (`ja`).
   `POST /api/speech` chọn Kokoro khi ID giọng bắt đầu bằng `ja:` hoặc yêu cầu
   có `lang: "ja"`.

In the **TTS** tab, set **Ngôn ngữ** to **Tiếng Nhật (日本語)**, choose
**Alpha** or **Kumo** under **Giọng đọc**, and press **Nghe giọng mẫu** to hear
a sample. To read your own Japanese text, enter it and press **Đọc ngay**.
The endpoint also accepts
`{"text":"こんにちは。","lang":"ja","stream":true}`; callers may pass
`voice:"ja:jf_alpha"` or `voice:"ja:jm_kumo"`. Output keeps the app's existing
48 kHz, mono, signed 16-bit PCM contract. Kokoro currently synthesizes a full
Japanese utterance before returning its first audio chunk, so Japanese first
audio can take longer than the Vietnamese stream. Voice cloning remains
Vietnamese-only.

The Kokoro model, Python package and voice assets have separate licensing
terms. Check the current terms for the exact model and voice pack before
redistributing them in an installer or Docker image.

## Backend selection

| `--backend` | CUDA present | Result |
|---|---|---|
| `auto` (default) | yes | `pytorch` / `cuda`, bf16 (fp16 on cards without bf16) |
| `auto` | no | `onnx` / `cpu`, fp32 |
| `cpu` | yes or no | `onnx` / `cpu` |
| `gpu` | no | falls back to `onnx` / `cpu` **and says why** in `/api/status` |

`VIENEU_PRECISION=int8` switches the CPU engine to int8 — only on CPUs with
VNNI (AVX-512 VNNI / AVX-VNNI). On older chips it degrades quality, so fp32 is
the default.

## API

| Route | Purpose |
|---|---|
| `GET /api/status` | `state` (`loading`/`ready`/`error`), engine, device, precision, reason, load time |
| `GET /api/voices` | preset + cloned voices |
| `POST /api/speech` | `{text, voice, lang, stream, format, speed}` → streaming PCM or a PCM, WAV, MP3 or OGG file. Custom speed is Japanese-only. |
| `POST /api/voices` | multipart `name` + `audio` → clone a voice, persisted to `data/user_voices.json` |
| `GET /api/health` | liveness for a shell/supervisor |
| `POST /api/batch` | submit text, TXT, DOCX or SRT and poll the returned job ID |
| `GET /api/metrics` | server metrics in Prometheus text or JSON, requires `X-Admin-Key` |

The UI streams with `fetch` + Web Audio: buffers are scheduled as they arrive, so
playback starts in ~0.5–0.9 s instead of waiting for the whole clip.

**Stop** stops the engine too: the request is cancelled, the model stops within
one chunk and the lock is released, so the next Generate starts immediately. A
reloaded tab or a dropped connection behaves the same way.

**Save WAV** uses the name in the *File name* field: it is sanitised for Windows
(illegal characters replaced, `.wav` appended, 80-char cap) and defaults to a
timestamp. Chromium browsers open a native Save-As dialog so the folder is
selectable; others fall back to a download with that name.


## Server mode with Docker

The CPU Docker image runs VieNeu-TTS in server mode. Model files are
cached in a persistent Hugging Face volume, while runtime data and
cloned voices are stored in a persistent data directory.

### 1. Standard Docker deployment

Run the CPU server with PowerShell:

```powershell
if (-not $env:VIENEU_API_KEY) {
    $env:VIENEU_API_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
}

if (-not $env:VIENEU_ADMIN_KEY) {
    $env:VIENEU_ADMIN_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
}

$env:VIENEU_DEFAULT_RPM = "60"
$env:VIENEU_CPU_QUEUE_SIZE = "4"

docker compose -f docker/docker-compose.yml up -d --build
```

Open `http://localhost:8765` to use the web interface.

The backend is bound to `127.0.0.1` by default and is accessible only
from the Docker host. Set `PORT` to change the published backend port.

### 2. Production profile with HTTPS

The `prod` profile starts Caddy as a reverse proxy in front of the
VieNeu-TTS backend.

```powershell
docker compose -f docker/docker-compose.yml --profile prod up -d --build
```

Open `https://localhost` to access the application through Caddy.

Caddy automatically redirects HTTP requests to HTTPS and waits for
the backend health check before starting through Docker Compose.
The reverse proxy is configured to support long-running synthesis
requests and streaming audio responses.

By default, both the backend and reverse proxy are bound to loopback
interfaces for local testing.

### 3. Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `PORT` | `8765` | Published backend port |
| `VIENEU_API_KEY` | Empty | Legacy client API key |
| `VIENEU_ADMIN_KEY` | Empty | Administrator authentication key |
| `VIENEU_DEFAULT_RPM` | `60` | Default per-client request limit |
| `VIENEU_CPU_QUEUE_SIZE` | `4` | Maximum waiting CPU requests |
| `VIENEU_CORS_ORIGINS` | Empty | Allowed browser origins |
| `VIENEU_TLS_HOST` | `localhost` | HTTPS hostname used by Caddy |
| `VIENEU_PROXY_BIND` | `127.0.0.1` | Host address for the reverse proxy |
| `HTTP_PORT` | `80` | Published HTTP port |
| `HTTPS_PORT` | `443` | Published HTTPS port |
| `VIENEU_WEBHOOK_ORIGINS` | Empty | Allowed webhook origins |
| `VIENEU_WEBHOOK_TIMEOUT` | `5` | Webhook timeout in seconds |

Environment variables can also be stored in a private `.env` file
at the repository root.

When using this file, start Compose explicitly with:

```powershell
docker compose --env-file .env -f docker/docker-compose.yml --profile prod up -d
```

Keep existing administrator and client keys when recreating containers.
Never commit real credentials or private environment files to Git.

### 4. API authentication and rate limiting

Server mode supports per-client API keys and the legacy
`VIENEU_API_KEY` configuration.

Configure `VIENEU_ADMIN_KEY` to enable administrator endpoints
and API key management.

- Client requests use the `X-API-Key` header.
- Administrator requests use the `X-Admin-Key` header.
- Invalid or revoked client keys return HTTP 401.
- Unauthorized administrator requests return HTTP 403.
- Rate limits and CPU queue overload return HTTP 429.

The `/api/health` endpoint and CORS preflight requests do not
require authentication.

The CPU queue supports four waiting requests by default, in
addition to one active request. When the queue is full, synthesis
and voice cloning requests return HTTP 429 with `Retry-After: 1`.

Desktop mode is unchanged, and the CPU queue limit does not
apply to CUDA.

### 5. Local HTTPS verification

For localhost deployments, Caddy uses an internal certificate
authority. The client must trust the corresponding root certificate.

Export the local root certificate:

```powershell
$ca = Join-Path $env:TEMP "vieneu-caddy-root.crt"

docker compose -f docker/docker-compose.yml --profile prod cp caddy:/data/caddy/pki/authorities/local/root.crt $ca
```

Verify the HTTP-to-HTTPS redirect:

```powershell
curl.exe -4 -I http://localhost
```

Verify the HTTPS health endpoint on Windows:

```powershell
curl.exe -4 --ssl-revoke-best-effort --cacert "$ca" https://localhost/api/health
```

Expected response:

```json
{"ok":true,"state":"ready","mode":"server"}
```

The `--ssl-revoke-best-effort` option is intended here for local
certificate testing with Windows Schannel. Do not disable TLS
certificate verification.

### 6. Metrics verification

The Prometheus metrics endpoint is available at `/api/metrics`
and requires administrator authentication.

Without an administrator key, the request must return HTTP 403:

```powershell
curl.exe -4 --ssl-revoke-best-effort --cacert "$ca" -i https://localhost/api/metrics
```

With the administrator key configured in the current PowerShell
session, verify metrics using:

```powershell
curl.exe -4 --ssl-revoke-best-effort --cacert "$ca" -H "X-Admin-Key: $env:VIENEU_ADMIN_KEY" https://localhost/api/metrics
```

A successful authenticated request returns HTTP 200 and
Prometheus-compatible metrics.

#### Prometheus scraping

For a Prometheus service running directly on the Docker host, scrape the
loopback port published by Compose. Adjust `8765` if you changed `PORT`.
In a separate container, `127.0.0.1` refers to that container.

Use a Prometheus release supporting [custom HTTP headers](https://prometheus.io/docs/prometheus/latest/configuration/configuration/).
Have your secret manager write the raw `VIENEU_ADMIN_KEY` value to
`/etc/prometheus/secrets/vieneu-admin`, readable only by the service account
and administrators. This credential also grants key management access.
Keep it out of Git, URLs, labels and dashboards. Add the job under the existing
`scrape_configs` list in `/etc/prometheus/prometheus.yml`.

```yaml
scrape_configs:
  - job_name: vieneu
    scheme: http
    metrics_path: /api/metrics
    scrape_interval: 15s
    scrape_timeout: 5s
    follow_redirects: false
    http_headers:
      X-Admin-Key:
        files: ["/etc/prometheus/secrets/vieneu-admin"]
    static_configs:
      - targets: ["127.0.0.1:8765"]
```

For a trusted remote collector, change `scheme` to `https` and the target to
the Caddy hostname and port, for example `tts.example.com:443`. Keep certificate
verification enabled. Restrict access to the collector and keep the Prometheus
UI private. Use the default text response for scraping. JSON is for diagnostics.

Validate as the service account, then reload the running service. Example
for a Linux systemd unit named `prometheus`:

```bash
sudo -u prometheus promtool check config /etc/prometheus/prometheus.yml &&
  sudo systemctl kill --kill-who=main --signal=HUP prometheus.service
```

In **Status → Targets**, check the last scrape and any error. Run these queries
after sending traffic. A successful scrape alone does not indicate model readiness.

| PromQL | Interpretation |
| --- | --- |
| `up{job="vieneu"}` | Expect 1 for each reachable, authenticated target. |
| `cpu_queue_depth{job="vieneu"}` | CPU slots in use, including waiting work. Expect 0 after all work ends. |
| `sum by (endpoint) (increase(http_requests_429_total{job="vieneu"}[5m]))` | Recent rejections by route. A series appears after its first rejection. |
| `batch_jobs_by_status{job="vieneu",status="running"}` | Batch jobs running or waiting for the engine lock. |

For HTTP 403, check the admin secret on both sides and the service account's
file permissions. For 404, verify server mode and the path. If the response is
JSON, remove `?format=json` and any custom `Accept: application/json` header.
See the [metrics contract](docs/API_CONTRACT.md#giám-sát-máy-chủ).

### 7. Audio formats and image optimization

The CPU Docker image uses SoundFile and libsndfile to encode
WAV, MP3 and OGG audio without installing FFmpeg.

The image build checks Python dependencies and validates MP3
and OGG encoding support.

The following functionality has been verified locally:

- WAV, MP3 and OGG encoding at 24 kHz and 48 kHz.
- Audio generation through HTTPS.
- Live PCM streaming through Caddy.
- Administrator-protected Prometheus metrics.
- Automatic HTTP-to-HTTPS redirection.

The CPU image disk usage was reduced from approximately
2.51 GB to 1.89 GB in local Docker Desktop measurements.

FFmpeg remains installed in the GPU Dockerfile. GPU deployment
requires compatible NVIDIA hardware and CUDA support in Docker.

### 8. Persistent data

The deployment uses the following persistent storage:

| Storage | Purpose |
| --- | --- |
| `../data` | Runtime data and cloned voices |
| `vieneu-models` | Hugging Face model cache |
| `caddy-data` | TLS certificates and certificate authority data |
| `caddy-config` | Persistent Caddy configuration |

Do not remove these volumes unless their data is no longer needed.
Keep Caddy's private certificate authority keys secure.

### 9. Deployment beyond localhost

For public HTTPS deployment, configure `VIENEU_TLS_HOST` with
a real domain name and `VIENEU_PROXY_BIND` with the appropriate
public-facing interface.

The domain must resolve to the deployment server, and the
standard HTTP and HTTPS ports must be reachable for the default
Caddy certificate issuance configuration.

Enable client authentication and administrator authentication
before exposing the service to untrusted networks.

Keep the backend port restricted to loopback access so external
clients use the HTTPS reverse proxy.

For example, set the DNS A/AAAA records for your actual hostname, forward
TCP 80 and 443 to Caddy and preserve its data volume for
[automatic HTTPS](https://caddyserver.com/docs/automatic-https).
The supplied Caddyfile proxies all paths, including the admin API and metrics.
Restrict these paths to trusted networks at your gateway before exposing the
service. Use the intended interface address in place of the example below.

```bash
# Bash, from the repository root. Inject the secrets into the environment first.
: "${VIENEU_ADMIN_KEY:?Missing administrator key}"
: "${VIENEU_API_KEY:?Missing client key}"
export VIENEU_ADMIN_KEY VIENEU_API_KEY
export VIENEU_TLS_HOST=tts.example.com VIENEU_PROXY_BIND=192.0.2.10
docker compose -f docker/docker-compose.yml --profile prod up -d --build
docker compose -f docker/docker-compose.yml --profile prod ps
curl -fsS "https://${VIENEU_TLS_HOST}/api/health"
curl -sS -o /dev/null -w '%{http_code}\n' "https://${VIENEU_TLS_HOST}/api/voices"
```

After the first model download, verify `"ok":true` and `"mode":"server"` in
the health response. The call to Voices without credentials should return
401. If TLS fails, check DNS, port forwarding and the Caddy logs before
sending any credentials.

Public-domain certificate issuance and GPU deployment require
separate environment-specific verification.

### 10. Container management

Check service status:

```powershell
docker compose -f docker/docker-compose.yml --profile prod ps
```

View service logs:

```powershell
docker compose -f docker/docker-compose.yml --profile prod logs --tail 100
```

Stop the deployment without deleting persistent volumes:

```powershell
docker compose -f docker/docker-compose.yml --profile prod down
```

Start the deployment again:

```powershell
docker compose -f docker/docker-compose.yml --profile prod up -d
```

Ensure the required environment variables are available before
recreating or starting the deployment.

## SaaS Simulator Mode

The SaaS Compose stack runs the API and Batch worker in separate containers with
PostgreSQL, Redis and MinIO. It applies database migrations and creates the MinIO
bucket before starting the application. Run these commands from the repository root.

```powershell
python docker/init_saas_env.py
python docker/init_saas_api_env.py
python docker/init_saas_worker_env.py
$composeArgs = @(
    "--env-file", ".env.saas",
    "-f", "docker/docker-compose.saas.yml",
    "-f", "docker/docker-compose.saas-api.yml",
    "-f", "docker/docker-compose.saas-worker.yml"
)
docker compose @composeArgs up -d --build vieneu-api vieneu-worker
```

The default API address is `http://127.0.0.1:18765`. See the [SaaS Compose guide](docker/README.saas-worker.md)
for credentials, the Batch API, and restart checks.

### QA and benchmark

From the repository root, use Python 3.11+ with `requirements.txt` installed.

```bash
python -m pip install httpx
python -m unittest discover -s tests -p test_saas.py -v
python -m benchmarks.saas_load local
```

The local run starts one loopback API with real middleware and SQLite accounting,
synthetic speech and 20 CPU slots. A fresh key is used for each 20-request burst.
Only the expected 429 code counts as a limit rejection. A full CPU queue, a
different error code or a missing `Retry-After` fails the run.

| Local baseline on 2026-12-28 | HTTP 200 | HTTP 429 | p95 including rejections |
| --- | ---: | ---: | ---: |
| Speech, 30 characters per day, 3 characters per call | 10 | 10 | 65.87 ms |
| Voices, 10 requests per minute | 10 | 10 | 87.49 ms |

The baseline verifies admission and accounting on one API. Measure the two
replicas separately when available. The negative control in `tests/test_saas.py`
checks that the runner fails when independent budgets allow 20 requests.

The [integration workflow](.github/workflows/saas-integration.yml) starts fresh
PostgreSQL 16 and Redis 7 services. It checks cross-connection visibility,
rollback, a concurrent counter, expiry and FIFO ordering. The same service
checks can run against a disposable database with permission to create a test
table. Set `VIENEU_DATABASE_URL` and `VIENEU_REDIS_URL` first.

```bash
python -m pip install 'psycopg[binary]>=3.2,<4' 'redis>=5,<7'
python tests/saas_services.py -v
```

### Full-stack demo checklist

The Batch check runs against the SaaS Compose stack above. The scale check needs
two API replicas behind the demo gateway, and the monitoring check needs its own
stack. Use a disposable demo environment. The runner creates random client IDs
and revokes its own keys on exit. Usage records, revoked key metadata and
generated objects may remain.

Load `VIENEU_ADMIN_KEY`, `VIENEU_DATABASE_URL`, `VIENEU_REDIS_URL`,
`VIENEU_S3_ENDPOINT`, `VIENEU_S3_BUCKET` and `VIENEU_S3_PRESIGN_SECONDS`
into the test process. Compose's `--env-file` does not export these to Python.
For host tests use the published loopback ports (15432, 16379, 19000) and
the credentials generated for your installation. Configure the signer and
client with the same reachable MinIO origin, bucket and 30-second TTL.
Never edit a signed URL or publish credentials in the report.

Set `GATEWAY` to the trusted Caddy origin and `API_A`, `API_B` to two distinct
replica origins. Use HTTPS with a trusted certificate or HTTP on loopback.
The following examples use Bash.

```bash
python -m benchmarks.saas_load scale --api "$API_A" --api "$API_B"
python -m benchmarks.saas_load batch --api "$GATEWAY"
python -m benchmarks.saas_load plan --api "$GATEWAY"
```

1. **Persistence.** After a job reaches `ready`, restart `vieneu-api` with
   the same Compose files used to start the stack. Confirm the original key
   still reads the same job and usage. [Worker guide](docker/README.saas-worker.md)
2. **Shared limits.** Allow at least 20 CPU slots per replica and sufficient
   IP limits. The scale run alternates calls between replicas. Expect 10
   successes and 10 rejections per burst across both, 30 characters on
   both usage views and matching Redis keys. Confirm both replica logs show
   traffic. Avoid a UTC day boundary during the quota run.
3. **Worker and storage.** Match the request ID to PostgreSQL usage and check
   the Worker log for the job. Confirm the completed object's key matches
   the signed MinIO path. The same URL must return WAV data then 403 after TTL.
4. **Plans.** Configure a demo Free daily quota below 3000 and a higher Pro
   quota. The plan command retries identical speech on the same key after
   upgrading. Expect 429 then 200. Repeat with the Admin UI for the live demo.
5. **Monitoring.** Check both API targets and the Worker in Prometheus.
   In Grafana capture the run window with request rate, 429 and 5xx counts,
   latency, CPU queue depth, job states and webhook outcomes. Cross-check with
   [the metrics contract](docs/API_CONTRACT.md#giám-sát-máy-chủ).

Keep the JSON output, commit, test topology and redacted dashboard evidence
together. A successful local run or service check does not certify this checklist.

## TTS-5 load and integration tests

From the repository root, use Python 3.11+ with `requirements.txt` installed.

```bash
python -m pip install httpx
python -m unittest discover -s tests -p test_tts5.py -v
python -m benchmarks.tts5_load --clients 6 --rounds 3
```

The script starts a private Uvicorn server on an ephemeral loopback port.
It uses temporary data and synthetic audio with the real HTTP handlers,
key store, usage database, metrics, Batch worker and CPU lock. It needs no
production credentials, model weights or running server.

Choose 3–24 clients and 1–20 rounds. In each round one client streams PCM
and rotates its key. The other clients each send four concurrent requests
while Speech and Batch occupy both CPU slots. Three POSTs should return 429
and one GET should return 200. The script cancels a waiting Batch, closes
the stream and cancels another Batch during inference. It reacquires the
CPU lock, generates a WAV and checks voice creation after recovery.

A failed check exits nonzero. `burst_p95_ms` measures response latency during
the burst, including rejections. Use the [Docker benchmark](benchmarks/benchmark_docker.py)
to measure model performance. The script compares JSON and Prometheus counters
per client and route. With the defaults, expect 45 queue rejections plus one
separate RPM rejection (`metrics_429=46`), 3 rotations and 6 cancelled jobs.

## Wrapping it in a desktop shell

The sidecar is shell-agnostic — point any of these at `http://127.0.0.1:8765`:

- **Tauri / Electron**: spawn `run.py --no-browser --port 0`-style child, poll
  `/api/status`, load the URL in a webview. Kill the child on window close.
- **pywebview**: `webview.create_window("VieNeu TTS", "http://127.0.0.1:8765")`.

Two lifecycle rules matter: keep the process warm (model load is ~17 s; a cold
sidecar per launch feels broken), and treat `/api/status` `state` as the splash
condition, not a fixed timer.

## Offline weights bundle

```
models/bundle/
  onnx_update/        # graphs + tokenizer + config (fp32, ~521 MB)
  codec/              # MOSS audio tokenizer ONNX (~86 MB)
  speaker_encoder.onnx
  denoiser.onnx
  model-manifest.json # sizes of the above, written when the download completes
```

`--model-dir` (and the thin install's cache) serves everything from disk: the app
sets `HF_HUB_OFFLINE=1` so the SDK cannot make a Hub call at runtime, and
`HF_HUB_DISABLE_SYMLINKS=1` is set for you — Windows Hub symlinks otherwise make
ONNX Runtime reject the external-data file.

## Known limitations

- **GPU path is code-complete but not executed here** — this machine has no
  NVIDIA GPU. Verify on real hardware with `--backend gpu` and check
  `/api/status` shows `device: cuda`.
- CPU inference is serialized by a lock; the CUDA path allows concurrency
  (`max_streams`), so a GPU build can serve multiple listeners.
- First voice clone pays ~20 s of one-time encoder init. Warm it at startup if
  cloning is a headline feature.
- Single-file SRT export clips speech at cue boundaries. Check `overflow_cues`
  or choose ZIP to retain each complete clip.

## Docker Microservice

See [Server mode with Docker](#server-mode-with-docker)
for CPU deployment, HTTPS configuration, API authentication,
persistent storage, audio format support and operational commands.
