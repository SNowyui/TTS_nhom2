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
| `POST /api/speech` | `{text, voice, lang, stream, format}` → streaming PCM (48 kHz s16le mono) or a WAV, MP3, OGG or PCM file |
| `POST /api/voices` | multipart `name` + `audio` → clone a voice, persisted to `data/user_voices.json` |
| `GET /api/health` | liveness for a shell/supervisor |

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

The CPU image runs the same API in server mode, downloads model files into a
persistent Hugging Face cache on first start, and stores cloned voices in a
separate persistent data volume.

```powershell
$env:VIENEU_API_KEY = "replace-with-a-long-random-key"
$env:VIENEU_CORS_ORIGINS = "https://your-frontend.example"
$env:VIENEU_CPU_QUEUE_SIZE = "4"
docker compose -f docker/docker-compose.yml up --build -d
```

Setting `VIENEU_API_KEY` enables request authentication; omit it for a trusted
local network. Without a key, anyone who can reach the published port can use
the API, so do not expose it to the public internet. Use a TLS reverse proxy
and a key for public deployments. The container listens on port `8765` and
maps it to the same host port by default. Set `PORT` to change the host port.

In source deployments, set `VIENEU_MODE=server` to enable server behavior.
Server mode supports per-client API keys and the legacy
`VIENEU_API_KEY` configuration.

Configure `VIENEU_ADMIN_KEY` to enable API key management.
Clients authenticate using `X-API-Key`, while administrator
endpoints require `X-Admin-Key`.

`VIENEU_DEFAULT_RPM` sets the default per-client rate limit
(default: 60 requests per minute). Invalid or revoked client keys
return HTTP 401. Rate limits and CPU queue overload return HTTP 429.

The `/api/health` endpoint and CORS preflight requests do not
require authentication. Set
`VIENEU_CORS_ORIGINS` to a comma-separated allowlist of browser origins; it is
empty by default. `VIENEU_CPU_QUEUE_SIZE` defaults to `4` waiting CPU requests,
in addition to one request being processed. When full, synthesis and voice
cloning requests receive `429 Too Many Requests` with `Retry-After: 1`.
Desktop mode is unchanged, and the CPU queue limit does not apply to CUDA.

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
- For document and SRT uploads, use the [Batch API](docs/API_CONTRACT.md#đọc-tài-liệu-và-phụ-đề).

## Docker Microservice

Run the CPU server with PowerShell:

```powershell
$env:VIENEU_ADMIN_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:VIENEU_DEFAULT_RPM = "60"

docker compose -f docker/docker-compose.yml up -d --build
```

Open http://localhost:8765 and navigate to Settings to manage
client API keys and view usage statistics.

The administrator can create, list and revoke API keys,
with a separate request-per-minute limit for each client.

The server supports live PCM streaming and WAV, MP3 and OGG
file generation. FFmpeg is included in both Dockerfiles.

Model caches and runtime data are persisted through Docker
volumes and bind mounts. Do not remove volumes unless their
data is no longer needed.

GPU deployment requires a compatible NVIDIA GPU and CUDA
support in Docker. CPU deployment does not require CUDA.

Keep administrator and client API keys private. Do not commit
secrets to Git. Use HTTPS when exposing the service to untrusted
networks.

## TTS-5

### Kiểm thử tải cục bộ

Chạy từ thư mục gốc trong môi trường Python 3.11+ đã cài `requirements.txt`.
Bài tải tự mở Uvicorn trên một cổng loopback trống, tạo khóa trong thư mục tạm
và xóa dữ liệu sau khi chạy. Không cần khóa production hoặc tải trọng số.

```bash
python -m pip install httpx
python -m unittest discover -s tests -p test_tts5.py -v
python -m benchmarks.tts5_load --clients 6 --rounds 3
```

Chọn 3–24 client và 1–20 vòng. Mỗi vòng giữ một luồng PCM, cho Batch chờ
khóa CPU, rồi gọi đồng thời Speech, Batch, tải giọng và đọc danh sách giọng.
Script hủy cả Batch đang chờ lẫn Batch đang tổng hợp, ngắt kết nối PCM và
thử tạo WAV mới. Một client riêng kiểm tra giới hạn một lượt/phút.

- `burst` đếm phản hồi trong đợt gọi đồng thời. Ba loại POST phải nhận
  `429` khi hàng đợi đầy, còn GET phải nhận `200`.
- `burst_p95_ms` là phân vị 95 của thời gian phản hồi trong đợt đó. Mô hình
  giả lập chỉ phục vụ kiểm thử đồng thời. Đo tốc độ model thật bằng
  [benchmark Docker](benchmarks/benchmark_docker.py).
- `cpu_recovered` xác nhận lấy lại được khóa và hàng đợi đã trống.
  `unavailable` liệt kê API chưa thể kiểm tra. Khi có API xoay khóa, script
  dành riêng client cuối để đổi khóa trong lúc các client còn lại gửi tải.

Sáu [tính năng dự kiến](docs/API_CONTRACT.md#hợp-đồng-dự-kiến-cho-tts-5)
có thể hiện `skipped` trên phiên bản chưa hỗ trợ. Khi nghiệm thu đầy đủ, dùng
các lệnh sau trong Bash. Bộ test sẽ thất bại nếu còn thiếu tính năng. Script
tải trả mã 2 nếu thiếu xoay khóa hoặc metrics, mã 1 khi kiểm tra hành vi thất bại.

```bash
TTS5_STRICT=1 python -m unittest discover -s tests -p test_tts5.py -v
python -m benchmarks.tts5_load --strict
```

### HTTPS cho production

Ví dụ dùng Docker Compose cho TTS, Caddy 2 và Prometheus chạy trực tiếp trên
cùng máy Linux. Trỏ DNS của tên miền thật về máy chủ, mở TCP 80 và 443 cho
[Caddy tự cấp và gia hạn chứng chỉ](https://caddyserver.com/docs/automatic-https).
Giữ cổng 8765, 9180, 9090 và giao diện quản trị Caddy trong mạng riêng.

1. Nạp `VIENEU_ADMIN_KEY` từ kho bí mật của máy chủ. Dùng khóa riêng cho từng
   client theo [hướng dẫn cấp khóa](docs/API_CONTRACT.md#api-key-và-quản-trị).
   Chạy từ thư mục gốc, kiểm tra Docker chỉ công bố cổng trên loopback và
   đợi `/api/health` trả `"ok":true` cùng `"mode":"server"`.

   ```bash
   : "${VIENEU_ADMIN_KEY:?VIENEU_ADMIN_KEY is required}"
   export VIENEU_ADMIN_KEY PORT=127.0.0.1:8765
   docker compose -f docker/docker-compose.yml up -d --build
   docker compose -f docker/docker-compose.yml port vieneu-tts 8765
   curl -fsS http://127.0.0.1:8765/api/health
   ```

2. Thay `tts.example.com` bằng tên miền của bạn trong `/etc/caddy/Caddyfile`.
   Ví dụ chỉ công khai Speech và danh sách giọng cho client có khóa. Batch,
   quản trị, giao diện web và metrics dùng đường nội bộ. Giữ cấu hình proxy
   mặc định để việc đóng luồng PCM từ client có thể truyền đến máy chủ.

   ```caddyfile
   {
       metrics
   }

   tts.example.com {
       @speech {
           method POST
           path /api/speech
       }
       @voices {
           method GET
           path /api/voices
       }
       handle @speech {
           reverse_proxy 127.0.0.1:8765 {
               header_up -X-Admin-Key
           }
       }
       handle @voices {
           reverse_proxy 127.0.0.1:8765 {
               header_up -X-Admin-Key
           }
       }
       handle {
           respond 404
       }
   }

   http://127.0.0.1:9180 {
       bind 127.0.0.1
       metrics /metrics
   }
   ```

3. Kiểm tra trước khi nạp lại Caddy. Lệnh gọi thiếu khóa phải trả `401` và
   đường quản trị qua HTTPS phải trả `404`. Nếu khác, kiểm tra cấu hình khóa
   và proxy trước khi mở dịch vụ cho client.

   ```bash
   caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
   curl -si https://tts.example.com/api/voices
   curl -si https://tts.example.com/api/admin/keys
   curl -fsS http://127.0.0.1:9180/metrics | promtool check metrics
   ```

### Prometheus scraping

Thêm job này vào `scrape_configs` trong `/etc/prometheus/prometheus.yml`.
[Metrics của Caddy](https://caddyserver.com/docs/caddyfile/directives/metrics)
cho biết lưu lượng HTTP qua proxy. Để đo hàng đợi và hoạt động bên trong
TTS cần endpoint riêng của ứng dụng.

```yaml
scrape_configs:
  - job_name: vieneu-proxy
    scrape_interval: 15s
    metrics_path: /metrics
    static_configs:
      - targets: ["127.0.0.1:9180"]
```

**Chỉ bật job dưới đây khi máy chủ đã hỗ trợ `GET /api/metrics`.** Kiểm tra
quyền truy cập theo phiên bản triển khai. Ví dụ giả định endpoint nhận
`X-API-Key` và Prometheus hỗ trợ
[`http_headers`](https://prometheus.io/docs/prometheus/latest/configuration/configuration/).
Lưu riêng giá trị khóa client giám sát trong tệp chỉ tài khoản dịch vụ đọc
được. Chèn mục sau vào cùng danh sách `scrape_configs`.

```yaml
  - job_name: vieneu-app
    scrape_interval: 15s
    metrics_path: /api/metrics
    http_headers:
      X-API-Key:
        files: ["/etc/prometheus/secrets/vieneu-key"]
    static_configs:
      - targets: ["127.0.0.1:8765"]
```

```bash
promtool check config /etc/prometheus/prometheus.yml && sudo systemctl reload prometheus
```

Kiểm tra trang **Status → Targets** của Prometheus và truy vấn
`up{job="vieneu-proxy"}`. Giá trị `1` xác nhận thu thập thành công. Kiểm tra
tương tự với `vieneu-app` khi đã bật. Nếu gặp `404`, kiểm tra đường dẫn và
phiên bản máy chủ. Với `401/403`, kiểm tra khóa và quyền đọc tệp. Với `429`,
kiểm tra hạn mức của client giám sát và tăng khoảng cách giữa các lần lấy mẫu.
