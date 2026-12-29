# Mini-SaaS · Khóa, lịch sử và hạn mức của TTS-1

Tuần 7 dùng [Compose của TTS-4](../../docker/README.saas.md) để chạy PostgreSQL 16 và Redis 7. API Python có thể chạy trên máy hoặc trong mạng Compose. Desktop vẫn dùng các tệp và bộ nhớ cục bộ.

## Gói nhóm đã thống nhất

| Gói | Lượt/phút/client | Ký tự/ngày | Ký tự/tháng | Ký tự/Batch | Nhân bản giọng |
|---|---:|---:|---:|---:|---|
| Free | 5 | 1.000 | 10.000 | 1.000 | Không |
| Pro | 60 | 100.000 | 1.000.000 | 50.000 | Cần thêm quyền `voices:clone` |

Tạo khóa ở chế độ PostgreSQL với `POST /api/admin/keys`, header `X-Admin-Key` và JSON như dưới đây. Bỏ `plan_id` để dùng Free. Để trống các ô giới hạn riêng trên giao diện hiện tại.

```json
{"client_id":"demo-01","plan_id":"free","scopes":["tts","batch"]}
```

Gói quyết định hạn mức, còn `scopes` quyết định các quyền được cấp. Cho phép nhân bản giọng khi cả hai điều kiện đều đạt. Khóa `legacy` lấy từ `VIENEU_API_KEY` có `plan_id` bằng `null`. [Hợp đồng API](../API_CONTRACT.md) mô tả các phản hồi, mã lỗi và cách dùng khóa.

## Chạy từ PowerShell

Mở terminal tại thư mục chứa `run.py`, kích hoạt môi trường Python 3.11 của dự án. Các lệnh sử dụng cấu hình mặc định do script của TTS-4 tạo. Không chia sẻ `.env.saas` hoặc ghi giá trị của các biến chứa mật khẩu vào log.

### 1. Cài phụ thuộc và khởi động hai dịch vụ

```powershell
python -m pip install -r requirements.txt -r requirements-saas.txt httpx
python docker/init_saas_env.py
git check-ignore .env.saas
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml up -d --wait postgres redis
```

### 2. Khởi tạo cơ sở dữ liệu

Chạy trên cơ sở dữ liệu Mini-SaaS đã chọn. Lệnh dùng mặc định `vieneu` cho user và tên cơ sở dữ liệu. Nếu đã đổi hai giá trị này, hãy dùng đúng cấu hình của bạn.

```powershell
Get-Content -Encoding utf8 -Path migrations/001_auth_usage.sql,migrations/002_plans.sql |
    docker compose --env-file .env.saas -f docker/docker-compose.saas.yml exec -T postgres psql -X -U vieneu -d vieneu -v ON_ERROR_STOP=1 --single-transaction -f -
```

- [001_auth_usage.sql](../../migrations/001_auth_usage.sql) tạo ba bảng `plans`, `api_keys`, `usage_events` và chỉ mục lịch sử. [002_plans.sql](../../migrations/002_plans.sql) thêm hai gói nếu chưa có. Chạy lại với cùng cấu trúc giữ nguyên dữ liệu và hạn mức đã chỉnh.
- Dữ liệu cũ trong `api_keys.json` và `usage.db` vẫn ở máy. Việc chuyển sang PostgreSQL không tự nhập dữ liệu cũ. Dùng `VIENEU_ADMIN_KEY` để tạo khóa đầu tiên.
- [schema.preview.sql](schema.preview.sql) là ví dụ của buổi chốt ngày 1. Nó tạo bảng tạm rồi hoàn tác. TTS-3 phụ trách bảng `batch_jobs` chính thức.

### 3. Kiểm thử tích hợp

Chỉ đặt hai biến `VIENEU_TEST_*` trỏ tới **dịch vụ dành cho thử nghiệm**. Test tạo và dọn một schema PostgreSQL riêng cho từng ca, cần quyền tạo schema. Redis dùng khóa có mã ngẫu nhiên. Nếu không đặt biến, test cần dịch vụ tương ứng sẽ được bỏ qua.

```powershell
$cfg = Get-Content -Raw -Encoding utf8 .env.saas | ConvertFrom-StringData
$env:VIENEU_TEST_DATABASE_URL = $cfg.VIENEU_DATABASE_URL.Replace('@postgres:5432/', "@127.0.0.1:$($cfg.SAAS_POSTGRES_PORT)/")
$env:VIENEU_TEST_REDIS_URL = $cfg.VIENEU_REDIS_URL.Replace('@redis:6379/', "@127.0.0.1:$($cfg.SAAS_REDIS_PORT)/")
python -m unittest discover -s tests -p test_saas_stores.py -v
python -m unittest discover -s tests -v
node tests/test_wav_name.mjs
node tests/test_batch_retry.mjs
```

### 4. Mở máy chủ thử với cùng hai dịch vụ

Sau bước 3, mở máy chủ trên loopback bằng các biến tạm trong phiên PowerShell này. Lệnh tạo khóa quản trị ngẫu nhiên nếu phiên chưa có khóa. Dùng `Set-Clipboard -Value $env:VIENEU_ADMIN_KEY` trước khi khởi động nếu cần dán khóa vào giao diện.

```powershell
$env:VIENEU_MODE = 'server'
$env:VIENEU_DATABASE_URL = $env:VIENEU_TEST_DATABASE_URL
$env:VIENEU_REDIS_URL = $env:VIENEU_TEST_REDIS_URL
$env:VIENEU_IP_RPM = '120'
if (-not $env:VIENEU_ADMIN_KEY) { $env:VIENEU_ADMIN_KEY = [guid]::NewGuid().ToString('N') }
python run.py --backend cpu --host 127.0.0.1 --port 8771 --no-browser
```

Trong container dùng URL nội bộ từ `.env.saas` với tên dịch vụ `postgres` và `redis`. API cần cài thêm `requirements-saas.txt`. TTS-4 chỉ nên cho Uvicorn tin địa chỉ của proxy thực sự qua `FORWARDED_ALLOW_IPS`. Middleware lấy địa chỉ client do ASGI cung cấp.

Dừng máy chủ bằng Ctrl+C. Đóng phiên PowerShell để kết thúc các biến tạm. Dùng lệnh sau nếu muốn dừng dịch vụ thử và giữ volume.

```powershell
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml stop postgres redis
```

## Quy tắc hoạt động và ca bàn giao

- `VIENEU_DATABASE_URL` bật kho khóa và lịch sử PostgreSQL. API truy vấn lại gói khi xác thực. Xoay khóa giữ `client_id`, quyền và lịch sử. Chỉ lưu SHA-256 của khóa.
- `VIENEU_REDIS_URL` bật cửa sổ trượt 60 giây theo client và IP cho các yêu cầu đã xác thực. Redis kiểm tra cả hai bộ đếm trước khi ghi lượt. Khi hết lượt, trả `429 rate_limit_exceeded` kèm `Retry-After`.
- Khi có cả hai URL, Redis giữ trước hạn mức theo ngày và tháng UTC trong cùng một thao tác Lua. Khi bộ đếm trống, API đọc lại số ký tự thành công từ PostgreSQL. Yêu cầu hỏng hoặc luồng ngắt trước khi hoàn tất sẽ được hoàn nếu Redis còn hoạt động. Batch được tính khi API trả `202`.
- Nếu thiếu một URL, chỉ phần tương ứng dùng cách lưu cục bộ. Các lượt ký tự đang xử lý chỉ được giữ chung giữa nhiều tiến trình khi có cả hai dịch vụ. Lỗi truy cập kho khóa hoặc kiểm tra hạn mức trả `503`. Dữ liệu Redis và PostgreSQL không nằm trong một giao dịch chung. Nếu tiến trình bị dừng đột ngột khi đang xử lý hoặc Redis mất dữ liệu giữa lượt, có thể cần đối soát số ký tự.
- TTS-5 có thể thử hai API dùng cùng database và Redis. Dùng khóa Free mới, gửi ba yêu cầu vào mỗi API trong 60 giây. Khi IP còn lượt, năm yêu cầu được chấp nhận và một yêu cầu nhận `429`. Xoay trên B, kiểm tra khóa cũ trả `401` ở A. Khởi động lại B, xác minh khóa mới và lịch sử vẫn có.
- TTS-2 có thể gọi `POST /api/admin/keys/{client_id}/plan` với `X-Admin-Key` theo mẫu `change_plan_request` và `change_plan_response` trong [examples.json](examples.json). Dùng thông tin gói trong phản hồi để cập nhật giao diện. Mẫu `batch_ready` dành cho bước tích hợp Worker và MinIO.
