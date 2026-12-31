# Hợp đồng HTTP API VieNeu TTS

Hợp đồng cho Desktop và Internal TTS Microservice. Ví dụ dùng `http://127.0.0.1:8765`, địa chỉ mặc định của `run.py`. FastAPI cung cấp giao diện thử API tại `/docs` và schema tại `/openapi.json`.

## Phạm vi kiểm thử Mini-SaaS

[Compose SaaS](../docker/docker-compose.saas.yml) cung cấp PostgreSQL, Redis và
MinIO. Khi hai API dùng chung PostgreSQL và Redis, cả hai đọc gói hiện tại của
client và áp dụng cùng hạn mức. [Bộ kiểm thử TTS-5](../README.md#saas-simulator-mode)
bao gồm các điều kiện nghiệm thu sau. Các ca Batch và tải kết quả cần thêm Worker
và tích hợp lưu trữ.

| Luồng | Điều kiện nghiệm thu |
| --- | --- |
| Hạn mức | Cùng `client_id` trên hai API dùng chung RPM và quota. Chỉ tính `429` có `code` đúng với hạn mức đang thử. Không tính lỗi đầy hàng đợi là vượt quota. |
| Batch | `POST /api/batch` trả `202` và `X-Request-ID` khớp sự kiện sử dụng. Sau khi API khởi động lại, khóa cũ vẫn đọc được job và tổng ký tự. |
| Tải kết quả | Khi job `ready`, kiểm tra URL ký sẵn tuyệt đối trong `result_url` hoặc `presigned_url`. Tải trực tiếp, không gửi khóa API cho MinIO. Sau khi hết hạn, chính URL đó phải trả `403`. |
| Đổi gói | Khi Free đã hết quota, đổi sang Pro rồi gửi lại cùng yêu cầu bằng cùng khóa. Khi hạ về Free, số ký tự đã dùng trong kỳ được tính vào hạn mức Free. |

## Tra cứu yêu cầu bằng X-Request-ID

Ở chế độ server, máy chủ tạo một mã mới cho mỗi yêu cầu HTTP tới `/api/` và trả mã trong header `X-Request-ID`, kể cả khi API trả lỗi. Gửi lại yêu cầu sẽ nhận mã mới. Giao diện web có thể đọc header này khi gọi từ một origin được cho phép.

Khi nhận phản ánh từ người dùng, tìm `request_id=<mã>` trong log của API. Dòng log ghi phương thức HTTP, mẫu đường dẫn và mã trạng thái. Nếu yêu cầu kết thúc trước khi khớp với một route, log dùng `<unmatched>`. Với các lượt có ghi thống kê, cùng mã được lưu trong `usage_events.request_id` (PostgreSQL) hoặc `usage.request_id` (SQLite). Dữ liệu cũ có thể có giá trị `NULL`. Các lượt kiểm tra sức khỏe, quản trị và CORS preflight vẫn nhận mã để tra log.

## Cấu hình khi khởi động

| Biến môi trường | Hành vi |
| --- | --- |
| `VIENEU_MODE` | Nhận `desktop` (mặc định) hoặc `server`. `run.py` tự mở trình duyệt ở `desktop` trừ khi có `--no-browser`. `server` chạy không mở trình duyệt. Chọn địa chỉ lắng nghe bằng `--host`. |
| `VIENEU_DATA_DIR` | Ghi đè thư mục dữ liệu. Đường dẫn tương đối tính từ thư mục làm việc. Mặc định là `data/` trong checkout khi chạy từ mã nguồn hoặc `%LOCALAPPDATA%\VieNeuTTS` trong bản đóng gói. Dữ liệu gồm `user_voices.json`, `api_keys.json`, `usage.db`, tệp tạm và model do bản thin tải xuống. |
| `VIENEU_API_KEY` | Key client dùng chung trước đây, tiếp tục gửi qua `X-API-Key`. Server ghi nhận key này dưới client ID `legacy`. |
| `VIENEU_ADMIN_KEY` | Key quản trị trong server mode, gửi qua `X-Admin-Key`. Nếu bỏ trống, các endpoint quản trị trong server mode trả `403`. |
| `VIENEU_DEFAULT_RPM` | Hạn mức mặc định của khóa cục bộ và khóa `legacy`, mặc định `60` lượt/phút. |
| `VIENEU_METRICS_INCLUDE_CLIENT_ID` | Mặc định `true`. Đặt `false` để gộp các series Prometheus theo endpoint/status, không xuất nhãn `client_id`. Phản hồi JSON giữ nguyên cấu trúc và dữ liệu client. |
| `VIENEU_DATABASE_URL` | Chế độ server dùng PostgreSQL cho khóa, gói và lịch sử. Khi bỏ trống, dùng JSON và SQLite. |
| `VIENEU_REDIS_URL` | Chế độ server dùng Redis cho giới hạn lượt theo client và IP. Khi có cả PostgreSQL, Redis còn dùng chung hạn mức ký tự giữa các API. |
| `VIENEU_IP_RPM` | Số lượt tối đa trong 60 giây mỗi IP khi bật Redis. Mặc định `120`, phải là số nguyên dương. |
| `VIENEU_CORS_ORIGINS` | Danh sách origin trình duyệt được phép, phân cách bằng dấu phẩy (ví dụ `https://app.example,https://admin.example`). Mặc định rỗng, không cho phép cross-origin. Không thêm dấu `/` sau hostname. |
| `VIENEU_CPU_QUEUE_SIZE` | Số request được chờ ngoài một request CPU đang chạy; mặc định `4`, nhận số nguyên không âm. `POST /api/speech`, `POST /api/voices` và `POST /api/batch` dùng chung giới hạn này trong server mode trên CPU. Hết chỗ trả `429` và `Retry-After: 1`. Giá trị `0` cho phép một tác vụ CPU đang giữ suất. |
| `VIENEU_WEBHOOK_ORIGINS` | Danh sách origin đích cho batch webhook, phân cách bằng dấu phẩy. Ví dụ `https://learning.example,http://worker:9000`. Chế độ desktop cũng chấp nhận đích loopback. |
| `VIENEU_WEBHOOK_TIMEOUT` | Thời gian chờ kết nối và đọc phản hồi cho mỗi lần gửi webhook, tính bằng giây. Mặc định `5`. |

`GET /` trả giao diện HTML. Đặt tài nguyên giao diện trong `app/static/` và tham chiếu qua `/static/<đường-dẫn-tương-đối>`.

Docker CPU: chạy `docker compose -f docker/docker-compose.yml up --build -d`.

Cấu hình `VIENEU_ADMIN_KEY` để bật chức năng quản trị API Key.
Mỗi client sử dụng khóa riêng qua header `X-API-Key`.
`VIENEU_DEFAULT_RPM` mặc định là 60 request/phút.

Model cache được lưu trong named volume. Dữ liệu runtime,
thư viện giọng, API Key và thống kê sử dụng được lưu trong
thư mục dữ liệu được mount vào container.

Khi triển khai dịch vụ ra ngoài mạng tin cậy, cần cấu hình
xác thực và reverse proxy có TLS.

## Trạng thái

| Endpoint | Phản hồi `200 OK` |
| --- | --- |
| `GET /api/health` | `{"ok": true, "state": "ready", "mode": "server"}`. `mode` nhận `server` hoặc `desktop`. Khi `state` là `loading` hoặc `error`, `ok` là `false` và HTTP vẫn trả `200`. |
| `GET /api/status` | `mode`, `state`, `engine`, `device`, `precision`, `reason`, `gpu`, `load_seconds`, `sample_rate`, `voices`, `error`, `voice_library_error`, `download` và `japanese`. |

- `state` nhận `loading`, `ready` hoặc `error`. `error` là chuỗi mô tả lỗi hoặc `null`.
- `engine` nhận `onnx` hoặc `pytorch`, `device` nhận `cpu` hoặc `cuda`, và `precision` nhận `fp32`, `int8` hoặc `bf16/fp16`. Ba trường này có thể là `null` trước khi chọn xong backend. `reason` mô tả lý do chọn backend, `gpu` là tên GPU hoặc chuỗi rỗng, `load_seconds` là số giây nạp model hoặc `null`.
- `available_cpu_precisions` liệt kê các mức có thể dùng với nguồn trọng số hiện tại. `env_precision_locked`, `env_precision` và `precision_locked_reason` cho biết lý do khóa tùy chọn. Sau một lần đổi mức thất bại, `precision_reload_error` lưu lỗi để giao diện thông báo khi mô hình cũ đã được nạp lại.
- `sample_rate` là `48000`. `voices` là số giọng hiện có khi `ready`.
- `voice_library_error` là thông báo khi thư viện giọng tùy chỉnh không đọc được, hoặc `null` khi bình thường. Model vẫn có thể ở trạng thái `ready` và tổng hợp bằng giọng hệ thống.
- `download` có `active` (boolean), `done` và `total` (byte), `file` (tên tệp hoặc chuỗi rỗng), `error` (chuỗi hoặc `null`).
- `japanese.state` nhận `disabled`, `not_loaded`, `loading`, `ready` hoặc `error`. Ở trạng thái `disabled`, cập nhật bản chạy từ mã nguồn bằng `python -m pip install -r requirements.txt` rồi khởi động lại ứng dụng. Kokoro chỉ tải khi nhận yêu cầu tiếng Nhật hợp lệ đầu tiên; `japanese.download` có `done` và `total` (byte) cho từng tệp đang tải.

## API key và quản trị

Trong `server` mode, xác thực client được bật khi cấu hình PostgreSQL, có `VIENEU_API_KEY`, có `VIENEU_ADMIN_KEY` hoặc kho key đã có bản ghi. Gửi key client qua `X-API-Key` cho các API thông thường. Key thiếu, sai hoặc đã thu hồi trả `401` với `WWW-Authenticate: ApiKey`. `/api/health` và CORS preflight được truy cập công khai. Chế độ `desktop` bỏ qua cấu hình PostgreSQL và Redis. Các endpoint quản trị trên Desktop trả `404`.

Gửi `X-Admin-Key` cho các thao tác dưới đây. Key quản trị lấy từ `VIENEU_ADMIN_KEY`. Key quản trị thiếu, sai hoặc chưa được cấu hình trả `403` trên server.

| Endpoint | Yêu cầu và phản hồi |
| --- | --- |
| `GET /api/metrics` | Trả metrics dạng Prometheus text; dùng `?format=json` hoặc `Accept: application/json` để nhận JSON. Mặc định giới hạn tối đa 1.000 `client_id` riêng biệt; client vượt ngưỡng được gộp thành `other`. Có thể tắt nhãn `client_id` của Prometheus bằng `VIENEU_METRICS_INCLUDE_CLIENT_ID=false`; JSON không đổi. |
| `POST /api/admin/keys` | JSON gồm `client_id`, tùy chọn `project` (mặc định `default`) và `scopes`. Với PostgreSQL, gửi thêm `plan_id` (`free` mặc định hoặc `pro`). Với JSON cục bộ, có thể đặt riêng `rate_limit_rpm`, `daily_char_quota`, `monthly_char_quota`. Trả `201` với `api_key` và thông tin client, kèm `Cache-Control: no-store`. |
| `GET /api/admin/keys` | Trả `200` với `{"keys": [...]}`. Mỗi mục gồm `client_id`, `project`, `status`, `rate_limit_rpm`, `created_at`, `scopes`, `daily_char_quota` và `monthly_char_quota`. |
| `POST /api/admin/keys/{client_id}/plan` | Gửi `{"plan_id":"pro"}` hoặc `{"plan_id":"free"}`. Trả `200` với bản ghi công khai của client, cùng cấu trúc với một mục trong danh sách khóa. Chọn lại gói hiện tại cũng trả `200`. |
| `POST /api/admin/keys/{client_id}/rotate` | Gửi yêu cầu không có body. Trả `200` với `api_key` mới và thông tin client, kèm `Cache-Control: no-store`. Client chưa có trong kho trả `404`. Client đã bị thu hồi trả `409`. |
| `POST /api/admin/keys/{client_id}/revoke` | Trả `200` với thông tin client và `status: "revoked"`. Client chưa có trong kho trả `404`. |
| `GET /api/admin/usage` | Trả thống kê sử dụng. Xem mục [Thống kê sử dụng](#thống-kê-sử-dụng). |

`client_id` dùng ASCII, dài tối đa 128 ký tự và phải khác rỗng sau khi cắt khoảng trắng. ID đã có hoặc ID dành riêng `legacy` trả `400` khi tạo key. Giá trị `api_key` chỉ xuất hiện trong phản hồi tạo hoặc xoay key. Kho JSON hoặc PostgreSQL lưu bản băm SHA-256 cùng thông tin client. Key `legacy` được cấu hình và thay thế qua `VIENEU_API_KEY`.

Với [PostgreSQL và Redis](saas/README.md), ví dụ tạo khóa là `{"client_id":"demo-01","plan_id":"free","scopes":["tts","batch"]}`. Các bản ghi công khai có thêm `plan_id` (`null` cho `legacy`). Đặt giới hạn riêng khác `null` khi dùng PostgreSQL hoặc gửi gói khi dùng JSON trả `400`. Gói không hợp lệ trả `422`. Nếu gói không cho nhân bản giọng, các thao tác cần `voices:clone` trả `403 plan_restricted`. Tạo Batch vượt `max_batch_chars` trả `413`. Lỗi truy cập kho khóa hoặc bộ giới hạn trả `503`.

Sau khi đổi gói thành công, yêu cầu kế tiếp dùng cùng API key được áp dụng RPM và quota mới. Số lượt trong cửa sổ 60 giây và số ký tự đã dùng trong ngày/tháng tiếp tục được tính. Khi hạ gói, yêu cầu vượt hạn mức mới trả `429`. Đổi gói yêu cầu PostgreSQL (`400` khi dùng kho JSON). Client chưa tồn tại hoặc `legacy` trả `404`, khóa đã thu hồi trả `409`.

Máy chủ tiếp tục phục vụ trong khi xoay key. Sau khi xoay thành công, yêu cầu mới dùng key cũ trả `401`. Key mới giữ nguyên `client_id`, quyền, quota, giới hạn RPM và mức sử dụng đã ghi nhận. Nếu kho key không lưu được thay đổi, API trả `503` và key hiện tại vẫn có hiệu lực.

Khi dùng kho JSON, lệnh dưới đây tạo key cho dịch vụ chỉ dùng Speech, với quota 10.000 ký tự mỗi ngày và 200.000 ký tự mỗi tháng.

```bash
curl --fail-with-body -X POST http://127.0.0.1:8765/api/admin/keys \
  -H "X-Admin-Key: $VIENEU_ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"client_id":"elearning","project":"Lop hoc","rate_limit_rpm":60,"scopes":["tts"],"daily_char_quota":10000,"monthly_char_quota":200000}'
```

Lệnh dưới đây xoay key của client `elearning`. Sau khi tạo hoặc xoay key, lưu giá trị `api_key` từ phản hồi ở nơi lưu bí mật của client.

```bash
curl --fail-with-body -X POST http://127.0.0.1:8765/api/admin/keys/elearning/rotate \
  -H "X-Admin-Key: $VIENEU_ADMIN_KEY"
```

### Quyền của key

`scopes` là danh sách quyền trong chế độ server. Bỏ qua trường này hoặc gửi `null` cấp đủ ba quyền để giữ tương thích với các key đã cấp trước đây. Gửi `[]` không cấp quyền nào trong bảng. Các API chỉ đọc như `GET /api/status` và `GET /api/voices` vẫn dùng được với key hợp lệ.

| Scope | API yêu cầu quyền |
| --- | --- |
| `tts` | `POST /api/speech`. |
| `batch` | Xem trước và tạo Batch, lấy trạng thái, tải kết quả và hủy Batch. |
| `voices:clone` | `POST /api/voices`, `PATCH /api/voices/{id}` và `DELETE /api/voices/{id}`. |

Key hợp lệ thiếu quyền nhận `403`. Ví dụ khi gọi Speech với key thiếu quyền `tts`.

```json
{"detail":"API key lacks the required scope","code":"insufficient_scope","required_scope":"tts"}
```

### Quota ký tự

`daily_char_quota` và `monthly_char_quota` nhận số nguyên không âm. Khi dùng kho JSON, bỏ qua hoặc gửi `null` để bỏ giới hạn tương ứng. Khi dùng PostgreSQL, hai giá trị lấy từ gói. Giá trị `0` chặn yêu cầu sử dụng ký tự trong kỳ. Quota ngày đặt lại lúc `00:00` UTC, quota tháng đặt lại lúc `00:00` UTC ngày đầu tháng.

Speech và Batch dùng chung quota theo `client_id`. Speech tính độ dài văn bản sau khi cắt khoảng trắng đầu cuối và ghi nhận khi phản hồi `2xx` hoàn tất. Batch tính tổng độ dài các đoạn đã phân tích và ghi nhận khi tạo job trả `202`. Kỳ quota được xác định theo thời điểm bắt đầu yêu cầu. Khi có cả PostgreSQL và Redis, máy chủ giữ chỗ đồng thời cho cả hai kỳ qua Redis và hoàn lại khi yêu cầu thất bại. Các cấu hình khác giữ chỗ trong từng tiến trình. Xem [Lỗi chung](#lỗi-chung) để phân biệt các mã `429`.

## Giám sát máy chủ

`GET /api/metrics` chỉ có trong chế độ `server`. Dùng `X-Admin-Key` kể cả khi
client đã có đủ ba quyền. Chỉ gửi `X-API-Key` sẽ nhận `403`. Chế độ desktop
trả `404`. Xem [cách cấu hình Prometheus](../README.md#prometheus-scraping).

- Mặc định trả `200` và văn bản Prometheus `text/plain; version=0.0.4`.
- Dùng `?format=json` hoặc `Accept: application/json` để đọc cùng số liệu bằng JSON.
- Các bộ đếm trong bộ nhớ bắt đầu lại khi tiến trình khởi động lại. Việc đọc
  metrics không tự tăng bộ đếm HTTP của metrics. Dùng `/api/admin/usage` khi
  cần thống kê ký tự theo khoảng thời gian từ SQLite hoặc PostgreSQL.

| Trường JSON | Dữ liệu Prometheus | Cách đọc |
| --- | --- | --- |
| `requests` | `http_requests_total` | Số phản hồi theo `endpoint`, `status_code` và `client_id`. Nhãn endpoint là đường dẫn, không phân biệt GET và POST cùng đường dẫn. |
| `requests_429` | `http_requests_429_total` | Số phản hồi 429 theo `endpoint` và `client_id`. Các lượt này đã nằm trong `requests`. Xem [lỗi chung](#lỗi-chung) để phân biệt nguyên nhân. |
| `latency_by_endpoint` | `http_request_latency_seconds_avg`, `http_request_latency_seconds_sum`, `http_request_latency_seconds_count` | Thời gian trung bình, tổng số giây và số lượt đo theo đường dẫn. Với PCM stream, thời gian tính đến khi kết thúc hoặc ngắt kết nối. |
| `cpu_queue_depth` | `cpu_queue_depth` | Số suất CPU đã cấp, gồm tác vụ đang chạy và đang chờ. Khi không còn tác vụ, giá trị phải về 0. |
| `batch_jobs_by_status` | `batch_jobs_by_status{status="running"}` và các trạng thái khác | Số job hiện có ở mỗi trạng thái. Job đã hủy vẫn được đếm ở `cancelled` trong thời gian lưu kết quả. |
| `webhooks_total` | `webhooks_total{outcome="success"}` hoặc `outcome="failure"` | Số lần giao webhook theo kết quả cuối cùng. |

### Xoay khóa và hủy khi đang tải

Một luồng PCM đã xác thực tiếp tục phát khi xoay khóa. Các yêu cầu mới
phải dùng khóa mới. Để dừng Speech, đóng kết nối đang đọc PCM. Nếu phản hồi
`200` đã bắt đầu, client không nhận mã HTTP thứ hai. Máy chủ có thể ghi nhận
`499` khi kết nối ngắt trước khung cuối.

Với Batch, `DELETE /api/batch/{id}` trả `202` khi tiếp nhận yêu cầu hủy.
Đợi `GET /api/batch/{id}` trả `cancelled` rồi kiểm tra lại số suất CPU.
Khi một luồng Speech đang chạy và Batch chờ khóa, `cpu_queue_depth` bằng 2
trên máy chủ thử nghiệm có `VIENEU_CPU_QUEUE_SIZE=1`. Hủy xong cả hai thì
giá trị trở về 0 và yêu cầu tổng hợp tiếp theo phải tạo được âm thanh.
Xem [kịch bản kiểm thử tải](../README.md#tts-5-load-and-integration-tests).

## Thống kê sử dụng

`GET /api/admin/usage` nhận các tham số query tùy chọn `client_id`, `start` và `end`. Mốc thời gian dùng ISO 8601. Giá trị thiếu múi giờ được hiểu là UTC. Khoảng lọc gồm `start` và loại `end`. Nếu `start >= end`, API trả `400`.

Phản hồi mẫu.

```json
{"total_calls": 2, "total_chars": 9, "error_rate": 0.5}
```

`total_calls` gồm cả lượt thành công và lượt lỗi. `total_chars` cộng ký tự từ phản hồi HTTP `2xx` hoàn tất. Batch tính ký tự khi API nhận job và trả `202`. `error_rate` là tỷ lệ lượt lỗi trên tổng lượt, từ `0` đến `1`. Dữ liệu lưu trong `DATA/usage.db` và có thời gian lưu tối đa 90 ngày trong thống kê. Với key hợp lệ, bản ghi dùng `client_id` gắn với key.

## Thư viện giọng

`GET /api/voices` trả một đối tượng có mảng `voices`. Trường `lang` nhận
`vi` cho giọng Việt và `ja` cho giọng Nhật.

```json
{
  "voices": [
    {"id": "Mai Anh", "label": "Mai Anh", "is_custom": false, "lang": "vi"},
    {"id": "ja:jf_alpha", "label": "日本語 · Alpha (女性)", "is_custom": false, "lang": "ja"},
    {"id": "ja:jm_kumo", "label": "日本語 · Kumo (男性)", "is_custom": false, "lang": "ja"},
    {"id": "ja:jf_gongitsune", "label": "日本語 · Gongitsune (女性)", "is_custom": false, "lang": "ja"},
    {"id": "ja:jf_nezumi", "label": "日本語 · Nezumi (女性)", "is_custom": false, "lang": "ja"},
    {"id": "ja:jf_tebukuro", "label": "日本語 · Tebukuro (女性)", "is_custom": false, "lang": "ja"},
    {"id": "Giọng của tôi", "label": "Giọng của tôi", "is_custom": true, "lang": "vi"}
  ]
}
```

`id` dùng trong `POST /api/speech` và các thao tác sửa/xóa. `label` dùng để hiển thị. Chỉ các mục có `is_custom: true` hỗ trợ sửa và xóa. Khi đưa ID vào URL, mã hóa đoạn đường dẫn bằng `encodeURIComponent(id)` hoặc hàm tương đương.

| Endpoint | Dữ liệu yêu cầu | Kết quả |
| --- | --- | --- |
| `POST /api/voices` | `multipart/form-data` có `name` và tệp `audio` | Nhân bản giọng từ tệp tham chiếu. |
| `PATCH /api/voices/{id}` | `application/json` với `{"name": "Tên mới"}` | Đổi tên giọng. ID mới là tên mới. Dùng mảng `voices` trong phản hồi để cập nhật mục đang chọn. |
| `DELETE /api/voices/{id}` | Không có body | Xóa giọng tùy chỉnh. |

Cả ba thao tác trả `200 OK` với `{"ok": true, "voices": [...]}`. Tên được cắt khoảng trắng đầu/cuối. Tên rỗng, `.`, `..` hoặc chứa `/` hay `\` trả `400`. Trùng ID hoặc bí danh giọng hệ thống, hay trùng ID giọng tùy chỉnh khác, trả `409`. Đổi tên về chính tên hiện tại trả `200`. Giọng hệ thống được bảo vệ bằng `403`, và sửa/xóa ID chưa tồn tại trả `404`. Tệp âm thanh SDK không xử lý được trả `400`.

`POST /api/voices` nhận tệp `audio` tối đa **10 MiB** (10.485.760 byte). Tổng body multipart được phép thêm 64 KiB cho biểu mẫu và metadata. Vượt một trong hai giới hạn trả `413` với `{"detail": "audio upload is too large"}`.

Giọng tùy chỉnh được nạp lại từ `user_voices.json` khi khởi động. Dùng một tiến trình ứng dụng cho mỗi `VIENEU_DATA_DIR` để các thao tác ghi thư viện được tuần tự hóa.

Nếu `user_voices.json` bị hỏng, sai cấu trúc hoặc không đọc được, ứng dụng giữ nguyên tệp, tiếp tục cung cấp giọng hệ thống và trả `503` cho các thao tác tạo, sửa hoặc xóa giọng. Để khôi phục, sửa tệp hoặc thay bằng bản sao hợp lệ rồi khởi động lại. Khi cần tạo thư viện mới, có thể chuyển bản hỏng sang một vị trí lưu riêng trước khi khởi động lại.

## Tổng hợp giọng nói

`POST /api/speech` nhận JSON. Hệ thống hỗ trợ 5 giọng đọc tiếng Nhật.
Có thể truyền `lang:"ja"` để sử dụng giọng Nhật mặc định.
Nếu bỏ qua `lang`, ngôn ngữ được suy ra từ tiền tố của `voice`.
Nếu `lang` và tiền tố giọng đều không chỉ định tiếng Nhật, ứng dụng dùng
tiếng Việt. `lang: "vi"` đi cùng giọng có tiền tố `ja:` trả `400`.

### Danh sách giọng đọc tiếng Nhật

| Voice ID | Tên giọng | Giới tính |
|---|---|---|
| `ja:jf_alpha` | Alpha | Nữ |
| `ja:jm_kumo` | Kumo | Nam |
| `ja:jf_gongitsune` | Gongitsune | Nữ |
| `ja:jf_nezumi` | Nezumi | Nữ |
| `ja:jf_tebukuro` | Tebukuro | Nữ |

### Điều chỉnh tốc độ đọc (Speed)

Tham số `speed` cho phép điều chỉnh tốc độ tổng hợp giọng nói tiếng Nhật
thông qua Kokoro ONNX.

| Thuộc tính | Giá trị |
|---|---|
| Tên tham số | `speed` |
| Kiểu dữ liệu | `float` |
| Giá trị mặc định | `1.0` |
| Giá trị tối thiểu | `0.7` |
| Giá trị tối đa | `1.5` |
| Bắt buộc | Không |
| Ngôn ngữ hỗ trợ điều chỉnh | Tiếng Nhật (`ja`) |

- `speed = 0.7` đọc chậm hơn bình thường.
- `speed = 1.0` đọc với tốc độ mặc định.
- `speed = 1.5` đọc nhanh hơn bình thường.
- Hỗ trợ cả Streaming PCM và xuất tệp âm thanh.
- Nếu không truyền `speed`, hệ thống sử dụng giá trị `1.0`.
- Giá trị ngoài khoảng `[0.7, 1.5]` trả về HTTP `422`.
- Với tiếng Việt, giá trị hợp lệ khác `1.0` trả về HTTP `400`.

Ví dụ yêu cầu tổng hợp giọng nói tiếng Nhật:

```json
{
  "text": "こんにちは。",
  "voice": "ja:jf_alpha",
  "lang": "ja",
  "speed": 1.2,
  "stream": true
}
```

`text` bắt buộc và dài 1–3000 ký tự. Nội dung chỉ gồm khoảng trắng trả `400`. Khi bỏ qua `voice`, ứng dụng dùng `default_voice` hoặc giọng Nhật mặc định, tùy ngôn ngữ. `format` nhận `wav`, `mp3`, `ogg` hoặc `pcm`.

Yêu cầu hợp lệ đầu tiên tới `/api/speech` hoặc `/api/batch` dùng giọng Nhật khởi động một luồng tải Kokoro trong nền. Trong khi chờ, hai endpoint trả `503` với `Retry-After: 2`. `/api/status` tiếp tục trả trạng thái và tiến độ qua `japanese`. Gửi lại yêu cầu khi `japanese.state` là `ready`. Nếu lần tải thất bại, yêu cầu tiếng Nhật tiếp theo bắt đầu lượt tải mới. Tệp cấu hình, trọng số và giọng tải về đều được kiểm tra SHA-256 trước khi đưa vào bộ nhớ đệm.

| `format` | Với `stream: true` | Với `stream: false` |
| --- | --- | --- |
| Bỏ qua | PCM stream `audio/pcm` | Tệp WAV `audio/wav` |
| `pcm` | PCM stream `audio/pcm` | Toàn bộ PCM trong một phản hồi `audio/pcm` |
| `wav` | `400` | Tệp WAV `audio/wav` |
| `mp3` | `400` | Tệp MP3 `audio/mpeg` |
| `ogg` | `400` | Tệp OGG `audio/ogg` |

Khi bỏ qua `stream`, yêu cầu tự chọn stream nếu thiếu `format` hoặc dùng `pcm`. Các định dạng `wav`, `mp3` và `ogg` tự chọn xuất tệp cho trường hợp bỏ qua `stream`. Âm thanh đầu ra mono 48 kHz. Phản hồi PCM dùng signed 16-bit little-endian và có `X-Sample-Rate: 48000`, `X-Channels: 1`, `X-Sample-Format: s16le`. Ghép byte lẻ ở cuối một chunk mạng với chunk kế tiếp. Hủy request để dừng stream. Khi bộ mã hóa âm thanh không thực hiện được yêu cầu, API trả `503`.

### Thời gian xử lý và thời lượng âm thanh

Hai header sau chỉ có khi tổng hợp thành công và trả toàn bộ âm thanh trong
một phản hồi, kể cả `format: "pcm"` với `stream: false`. Giá trị là số giây
với sáu chữ số sau dấu thập phân. PCM phát trực tiếp và phản hồi lỗi không
có hai header này.

| Header | Ý nghĩa |
| --- | --- |
| `X-Inference-Seconds` | Thời gian gọi hàm tổng hợp, gồm thời gian đợi khóa bên trong hàm. Không gồm mã hóa tệp và truyền qua mạng. |
| `X-Audio-Duration` | Thời lượng dựa trên mẫu âm thanh mono 48 kHz trước khi nén. Ví dụ 4.800 byte PCM 16-bit tương ứng 2.400 mẫu, tức `0.050000` giây. |

Ví dụ xuất MP3 dưới đây dùng chế độ trả toàn bộ tệp.

```python
import os
from pathlib import Path

import requests

response = requests.post(
    "http://127.0.0.1:8765/api/speech",
    headers={"X-API-Key": os.environ["VIENEU_CLIENT_KEY"]},
    json={"text": "Xin chào.", "stream": False, "format": "mp3"},
    timeout=60,
)
response.raise_for_status()
Path("speech.mp3").write_bytes(response.content)
```

## Lỗi chung

Các API về giọng và tổng hợp yêu cầu model sẵn sàng. Model đang tải trả `425`, model tải lỗi trả `503`. Lỗi do ứng dụng kiểm tra có dạng `{"detail": "thông báo"}`. Dữ liệu yêu cầu sai schema hoặc thiếu trường bắt buộc trả `422` với `detail` là mảng lỗi của FastAPI.

CORS cho phép các origin trong `VIENEU_CORS_ORIGINS`. Trình duyệt có thể đọc `Retry-After` và các header hạn mức trong phản hồi CORS hợp lệ.

| Nguyên nhân HTTP `429` | Dấu hiệu | Cách thử lại |
| --- | --- | --- |
| Client hoặc IP (khi dùng Redis) hết lượt trong cửa sổ trượt 60 giây | `{"detail":"Rate limit exceeded","code":"rate_limit_exceeded"}`, `X-RateLimit-Remaining: 0` | Chờ số giây trong `Retry-After`. |
| Yêu cầu Speech hoặc Batch vượt quota ký tự | `{"detail":"Character quota exceeded","code":"character_quota_exceeded","period":"daily"}`. `period` là `daily` hoặc `monthly`. | `Retry-After` là số giây đến khi kỳ quota bị vượt đặt lại. Giảm số ký tự nếu riêng yêu cầu đã lớn hơn quota. |
| Hết suất CPU | `{"detail":"CPU request queue is full"}` | Thử lại theo `Retry-After: 1`. Speech, Clone Voice và Batch dùng chung số suất CPU. |

`X-RateLimit-Remaining` cho biết số lượt còn lại của client. `X-RateLimit-Reset` là Unix timestamp theo giây khi lượt cũ nhất trong cửa sổ hiện tại hết hạn. Phản hồi của client đã xác thực có thể mang các header hạn mức kể cả khi bước xử lý sau đó trả lỗi. Batch giữ suất CPU đến khi job kết thúc hoặc hủy có hiệu lực. Việc đóng stream giải phóng suất sau khi phản hồi stream kết thúc.

## Đọc tài liệu và phụ đề

| Endpoint | Yêu cầu và phản hồi |
| --- | --- |
| `POST /api/batch/preview` | Multipart với `file` (`.txt`, `.srt`, `.docx`) hoặc `text` (văn bản dán). Trả `200` với `format` và mảng `segments`. Có thể preview trong khi model đang tải. |
| `POST /api/batch` | Cùng trường `file` hoặc `text` như preview. Nhận `voice`, `output` (`wav` cho một tệp hoặc `zip` cho một tệp mỗi đoạn), `format` (`wav`, `mp3` hoặc `ogg`), `webhook_url` và `webhook_secret` tùy chọn. `output` và `format` mặc định là `wav`. Trả `202` với trạng thái tác vụ. |
| `GET /api/batch/{id}` | Trả `id`, `state`, `completed`, `total`, `cancel_requested`, `overflow_cues` và `error`. Trạng thái gồm `queued`, `running`, `ready`, `cancelled` và `error`. Khi `ready`, trả thêm `result_url`. |
| `GET /api/batch/{id}/result` | Trả tệp tải xuống với MIME `audio/wav`, `audio/mpeg`, `audio/ogg` hoặc `application/zip`. Tác vụ chưa có kết quả trả `409`. |
| `DELETE /api/batch/{id}` | Nhận yêu cầu hủy và trả `202` với trạng thái tác vụ. Kiểm tra lại `GET /api/batch/{id}` để xác nhận `cancelled`. Tác vụ đã ở `ready` hoặc `error` trả `409`. |

ID chưa tồn tại hoặc đã hết hạn trả `404`. Upload file quá 10 MiB trả `413`. Batch có một worker và giới hạn job đang hoạt động bằng `VIENEU_CPU_QUEUE_SIZE + 1`. Batch dùng cùng khóa CPU với tổng hợp và nhân bản giọng. Khi hàng đợi job hoặc hàng đợi webhook đầy, API có thể trả `429` với `detail` lần lượt là `batch queue is full` hoặc `batch webhook queue is full`. Hủy dừng sau khung inference đang chạy, hoặc dừng ngay khi job đang chờ khóa. Kết quả và bản ghi hết hạn sau một giờ kể từ khi job kết thúc. File đang được tải giữ đến khi tải xong. Kết quả được lưu tạm trong `DATA/batch`.

### Cảnh báo tràn thời lượng phụ đề SRT (overflow_cues)

Khi tổng hợp giọng nói từ tệp phụ đề SRT thành một tệp âm thanh,
hệ thống kiểm tra thời lượng âm thanh của từng mục phụ đề (cue)
so với khoảng thời gian được khai báo trong tệp SRT.

Nếu âm thanh được tạo dài hơn thời lượng cho phép, hệ thống sẽ:

- Cắt phần âm thanh vượt quá thời gian kết thúc của cue.
- Giữ nguyên mốc thời gian của phụ đề.
- Tăng bộ đếm `overflow_cues` thêm 1 cho mỗi cue bị tràn.
- Tiếp tục xử lý các cue tiếp theo.

| Thuộc tính | Giá trị |
|---|---|
| Tên trường | `overflow_cues` |
| Kiểu dữ liệu | `integer` |
| Giá trị mặc định | `0` |
| Giá trị nhỏ nhất | `0` |
| API trả về | `GET /api/batch/{id}` |

- `overflow_cues = 0` nghĩa là chưa phát hiện cue bị tràn.
- `overflow_cues > 0` cho biết số lượng cue bị tràn thời lượng.
- Đoạn vừa đủ thời lượng không bị tính tràn. Nếu âm thanh còn dữ liệu sau
  mốc kết thúc, đoạn đó chỉ được tính một lần dù có nhiều khung dư. Ví dụ
  một cue dài 50 ms chứa vừa 2.400 mẫu ở 48 kHz. Có 2.401 mẫu là tràn.
- Với `output=zip`, mỗi đoạn được giữ trọn trong tệp riêng và `overflow_cues`
  luôn bằng 0. Đợi `state=ready` để đọc kết quả cuối cùng.
- Bộ đếm áp dụng khi ghép SRT thành một tệp WAV, MP3 hoặc OGG.
- Cảnh báo tràn thời lượng không làm tác vụ chuyển sang trạng thái lỗi.

Ví dụ một phần phản hồi khi có 2 cue bị tràn trong 10 cue:

```json
{
  "id": "example-batch-id",
  "state": "ready",
  "completed": 10,
  "total": 10,
  "cancel_requested": false,
  "overflow_cues": 2,
  "error": null,
  "result_url": "/api/batch/example-batch-id/result"
}
```

### Webhook khi batch kết thúc

Trong server mode, origin của `webhook_url` phải có trong `VIENEU_WEBHOOK_ORIGINS`. Origin gồm giao thức, tên máy chủ và cổng. Desktop còn chấp nhận đích loopback. URL có thông tin đăng nhập hoặc đoạn fragment trả `400`. Gửi `webhook_secret` yêu cầu có `webhook_url`.

Khi job đạt `ready` hoặc `error`, server gửi `POST` với `Content-Type: application/json` và các trường `job_id`, `state`, `result_url`, `error`, `timestamp`. `timestamp` dùng ISO 8601 UTC. Với `ready`, `result_url` là đường dẫn tương đối và `error` là `null`. Dùng `X-API-Key` khi tải kết quả ở chế độ server có xác thực. Với `error`, `result_url` là `null` và `error` mô tả lỗi. Các job đã hủy không phát webhook.

Nếu có `webhook_secret`, server gửi `X-VieNeu-Signature: sha256=<hex>`. Bên nhận tính HMAC-SHA256 từ **byte thô của body** và so sánh chữ ký trước khi xử lý JSON. Webhook có tối đa ba lần gửi cùng body và chữ ký. Lỗi kết nối, timeout, HTTP `408`, `429` và `5xx` được thử lại. Phản hồi `2xx` kết thúc lượt giao. Các mã khác, gồm chuyển hướng, kết thúc mà không thử lại. Gửi webhook dùng worker riêng, nên kết quả Batch đã sẵn sàng vẫn có thể tải khi đích callback lỗi.

Ví dụ Node.js tạo một Batch OGG trong ZIP. `VIENEU_WEBHOOK_URL` là địa chỉ callback đã được cho phép, nếu cần callback.

```javascript
const form = new FormData();
form.set('text', 'Xin chào.');
form.set('output', 'zip');
form.set('format', 'ogg');
if (process.env.VIENEU_WEBHOOK_URL) {
  form.set('webhook_url', process.env.VIENEU_WEBHOOK_URL);
  if (process.env.VIENEU_WEBHOOK_SECRET) {
    form.set('webhook_secret', process.env.VIENEU_WEBHOOK_SECRET);
  }
}
const response = await fetch('http://127.0.0.1:8765/api/batch', {
  method: 'POST',
  headers: { 'X-API-Key': process.env.VIENEU_CLIENT_KEY },
  body: form,
});
if (!response.ok) throw new Error(await response.text());
const { id } = await response.json();
console.log(id);
```

### Đoạn văn bản và mốc thời gian

TXT và SRT dùng UTF-8 và chấp nhận BOM. Preview và batch chia văn bản qua `app/text_proc.py`, giữ chữ viết tắt như `TP.` và bỏ thẻ HTML trong nội dung SRT. DOCX lấy văn bản từ thân tài liệu theo thứ tự xuất hiện, kể cả trong bảng.

Văn bản tiếng Nhật được tách theo dấu `。！？`, kể cả khi các câu viết liền nhau. Câu dài ưu tiên ngắt ở dấu câu, khoảng trắng hoặc ranh giới từ trước khi chia theo giới hạn ký tự. Các mốc thời gian SRT được giữ nguyên.

| Định dạng | Mục trong `segments` | Đơn vị tiến độ |
| --- | --- | --- |
| TXT, DOCX và văn bản dán | `index` bắt đầu từ 1, `text` tối đa 250 ký tự và hai mốc thời gian là `null`. | Một đoạn văn bản. |
| SRT | `index` là số thứ tự gốc, `start_ms` và `end_ms` là mốc mili giây, `text` đã chuẩn hóa. | Một mục phụ đề. |

Ví dụ một mục SRT sau khi phân tích.

```json
{"index": 1, "start_ms": 1000, "end_ms": 4000, "text": "Xin chào!"}
```

- WAV là PCM 16-bit little-endian mono 48 kHz. Với TXT và DOCX, các đoạn được nối tiếp. Với SRT, WAV đặt từng mục vào khoảng `[start_ms, end_ms)`, giữ khoảng trống bằng im lặng và cắt phần âm thanh vượt mốc kết thúc. Các mục chồng thời gian được trộn và giới hạn biên độ PCM. Quy tắc nối đoạn và giữ mốc SRT cũng áp dụng khi xuất một tệp MP3 hoặc OGG. ZIP chứa một tệp độc lập cho mỗi đoạn hoặc mục phụ đề theo thứ tự nguồn, đặt tên `0001.<format>`, `0002.<format>` và tiếp tục như vậy.
- Backend kiểm tra đầu vào trước khi trả `202`. Định dạng tệp sai, UTF-8 lỗi, SRT sai cú pháp hoặc thời gian, đầu vào rỗng, hoặc gửi đồng thời `file` và `text` trả `400`. Giá trị `output` sai schema trả `422`.
- Khi sinh âm thanh lỗi sau lúc nhận job, endpoint trạng thái trả `200` với `state` là `error` và trường `error` giải thích nguyên nhân.

## Cài đặt và tắt ứng dụng

- `GET /api/settings` trả cấu hình đã lưu gồm `default_voice` và `precision`. Giá trị mặc định là `Thục Đoan` và `fp32`. Khi giọng đã lưu không có trong mô hình đang chạy, ứng dụng thử giọng mặc định rồi dùng giọng khả dụng đầu tiên.
- `PUT /api/settings` lưu cấu hình vào `DATA/settings.json` và trả `200` với cấu hình đã lưu, `reloaded` và `message`. Gửi cả hai trường khi cập nhật. Giọng mới áp dụng cho yêu cầu tiếp theo có bỏ qua `voice`.
- Trên CPU, khi chọn một mức Precision khả dụng khác với mức đang chạy, API trả `reloaded: true` và nạp mô hình trong nền. Theo dõi `state` và `precision` ở `GET /api/status`. Yêu cầu đổi mức trong lúc đang nạp trả `409`. Nếu không nạp được mức mới, máy chủ thử khôi phục mức đã chạy trước đó.
- GPU dùng `bf16/fp16`. Trên CPU, `VIENEU_PRECISION=fp32|int8` được ưu tiên hơn cấu hình đã lưu. Cả hai trường hợp vẫn cho phép đổi giọng mặc định và giữ lựa chọn Precision CPU đã lưu.
- Với một bộ trọng số cục bộ, yêu cầu chọn mức thiếu trọng số trả `400`. Khi khởi động với lựa chọn đã lưu không có trong bộ cục bộ, máy chủ dùng mức có sẵn và báo mức thực tế qua `GET /api/status`. Một giá trị `VIENEU_PRECISION` hợp lệ mà bộ cục bộ không hỗ trợ sẽ báo lỗi rõ ràng khi nạp mô hình.
- `POST /api/shutdown` nhận lệnh từ địa chỉ loopback khi chạy Desktop bằng `run.py` và trả `202` với `{"ok": true}` trước khi tắt. Chế độ server và yêu cầu từ origin khác trả `403`. Nếu chạy bằng launcher không cung cấp callback tắt app thì trả `503`.
