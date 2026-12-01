# Hợp đồng HTTP API VieNeu TTS

Bản Tuần 1 để nhóm duyệt. Ví dụ dùng `http://127.0.0.1:8765`, địa chỉ mặc định của `run.py`. FastAPI cung cấp giao diện thử API tại `/docs` và schema tại `/openapi.json`.

## Cấu hình khi khởi động

| Biến môi trường | Hành vi |
| --- | --- |
| `VIENEU_MODE` | Nhận `desktop` (mặc định) hoặc `server`. `run.py` tự mở trình duyệt ở `desktop` trừ khi có `--no-browser`. `server` chạy không mở trình duyệt. Chọn địa chỉ lắng nghe bằng `--host`. |
| `VIENEU_DATA_DIR` | Ghi đè thư mục dữ liệu. Đường dẫn tương đối tính từ thư mục làm việc. Mặc định là `data/` trong checkout khi chạy từ mã nguồn hoặc `%LOCALAPPDATA%\VieNeuTTS` trong bản đóng gói. Thư mục này chứa thư viện `user_voices.json`, tệp tham chiếu tạm và model do bản thin tải xuống. |
| `VIENEU_API_KEY` | Không đặt hoặc để rỗng thì tắt xác thực. Trong `server` mode, nếu có giá trị thì mọi `/api/*` trừ `/api/health` yêu cầu header `X-API-Key` khớp chính xác. Khóa không được ghi vào log hoặc phản hồi. |
| `VIENEU_CORS_ORIGINS` | Danh sách origin trình duyệt được phép, phân cách bằng dấu phẩy (ví dụ `https://app.example,https://admin.example`). Mặc định rỗng, không cho phép cross-origin. Không thêm dấu `/` sau hostname. |
| `VIENEU_CPU_QUEUE_SIZE` | Số request được chờ ngoài một request CPU đang chạy; mặc định `4`, nhận số nguyên không âm. Áp dụng cho `POST /api/speech` và `POST /api/voices` trong server mode trên CPU. Hết chỗ trả `429` và `Retry-After: 1`; `0` chỉ nhận tối đa một request tại một thời điểm. |

`GET /` trả giao diện HTML. Đặt tài nguyên giao diện trong `app/static/` và tham chiếu qua `/static/<đường-dẫn-tương-đối>`.

Docker CPU: chạy `docker compose -f docker/docker-compose.yml up --build -d`.
`VIENEU_API_KEY` là tùy chọn trong Compose; nếu bỏ trống thì API không xác thực,
chỉ nên dùng trong mạng tin cậy. Model cache và dữ liệu giọng được lưu trong
named volumes. Khi công khai dịch vụ, bắt buộc cấu hình khóa và dùng reverse
proxy có TLS.

## Trạng thái

| Endpoint | Phản hồi `200 OK` |
| --- | --- |
| `GET /api/health` | `{"ok": true, "state": "ready"}`. Khi `state` là `loading` hoặc `error`, `ok` là `false` và HTTP vẫn trả `200`. |
| `GET /api/status` | `mode`, `state`, `engine`, `device`, `precision`, `reason`, `gpu`, `load_seconds`, `sample_rate`, `voices`, `error`, `voice_library_error` và `download`. |

- `state` nhận `loading`, `ready` hoặc `error`. `error` là chuỗi mô tả lỗi hoặc `null`.
- `engine` nhận `onnx` hoặc `pytorch`, `device` nhận `cpu` hoặc `cuda`, và `precision` nhận `fp32`, `int8` hoặc `bf16/fp16`. Ba trường này có thể là `null` trước khi chọn xong backend. `reason` mô tả lý do chọn backend, `gpu` là tên GPU hoặc chuỗi rỗng, `load_seconds` là số giây nạp model hoặc `null`.
- `sample_rate` là `48000`. `voices` là số giọng hiện có khi `ready`.
- `voice_library_error` là thông báo khi thư viện giọng tùy chỉnh không đọc được, hoặc `null` khi bình thường. Model vẫn có thể ở trạng thái `ready` và tổng hợp bằng giọng hệ thống.
- `download` có `active` (boolean), `done` và `total` (byte), `file` (tên tệp hoặc chuỗi rỗng), `error` (chuỗi hoặc `null`).

## Thư viện giọng

`GET /api/voices` trả một đối tượng có mảng `voices`.

```json
{
  "voices": [
    {"id": "Mai Anh", "label": "Mai Anh", "is_custom": false},
    {"id": "Giọng của tôi", "label": "Giọng của tôi", "is_custom": true}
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

`POST /api/speech` nhận JSON.

```json
{"text": "Xin chào.", "voice": "Mai Anh", "stream": true}
```

`text` bắt buộc và dài 1–3000 ký tự. Nội dung chỉ gồm khoảng trắng trả `400`. `voice` mặc định là `Minh Quân`, `stream` mặc định là `true`.

| `stream` | Phản hồi `200 OK` |
| --- | --- |
| `true` | `audio/pcm`, mono, PCM signed 16-bit little-endian, 48 kHz. Các header `X-Sample-Rate: 48000`, `X-Channels: 1` và `X-Sample-Format: s16le` mô tả định dạng. Giữ lại byte lẻ ở cuối mỗi chunk mạng để ghép vào chunk tiếp theo. Hủy request để dừng stream. |
| `false` | `audio/wav` hoàn chỉnh, mono, PCM 16-bit, 48 kHz. |

## Lỗi chung

Các API về giọng và tổng hợp yêu cầu model sẵn sàng. Model đang tải trả `425`, model tải lỗi trả `503`. Lỗi do ứng dụng kiểm tra có dạng `{"detail": "thông báo"}`. Dữ liệu yêu cầu sai schema hoặc thiếu trường bắt buộc trả `422` với `detail` là mảng lỗi của FastAPI.

Trong `server` mode khi xác thực được bật, thiếu hoặc sai `X-API-Key` trả `401`
với `WWW-Authenticate: ApiKey`. Hàng đợi CPU đầy trả `429` với header
`Retry-After: 1`. `/api/health` không yêu cầu khóa để Docker có thể kiểm tra
liveness. CORS chỉ cho các origin trong `VIENEU_CORS_ORIGINS`; `OPTIONS`
preflight không cần API key.

## Đề xuất API để nhóm thống nhất cho Tuần 2

| Endpoint | Yêu cầu và phản hồi đề xuất |
| --- | --- |
| `POST /api/batch` | Multipart gồm `file` (`.txt`, `.srt` hoặc `.docx`), `voice` là ID giọng và `output` là `wav` hoặc `zip`. Trả `202` với `id` và `state`. |
| `GET /api/batch/{id}` | Trả `id`, `state`, `completed`, `total` và `error`. Trạng thái đề xuất gồm `queued`, `running`, `ready`, `cancelled`, `error`. Khi `ready`, trả thêm `result_url`. ID chưa tồn tại trả `404`. |
| `GET /api/batch/{id}/result` | Trả `audio/wav` hoặc `application/zip` khi kết quả sẵn sàng. Tác vụ chưa có kết quả trả `409`, ID chưa tồn tại trả `404`. |
| `DELETE /api/batch/{id}` | Yêu cầu hủy tác vụ đang chờ hoặc đang chạy, trả `202` khi nhận yêu cầu. Client đọc `GET /api/batch/{id}` để xác nhận `cancelled`. |
| `GET` và `PATCH /api/settings` | Đọc và cập nhật một phần cấu hình. TTS-4 chốt danh sách trường và giá trị mặc định của `settings.json`. |

### Dữ liệu TXT/SRT để TTS-1 và TTS-3 cùng duyệt

TXT và SRT dùng UTF-8 và chấp nhận BOM. Batch có thể dùng trực tiếp hai kiểu đầu ra trong bảng. [Mã parser của TTS-3](https://github.com/SNowyui/vieneu-tts-app/blob/e47854156bda060b8596a6fdad120f2c438731b2/app/text_proc.py)

| Định dạng | Dữ liệu trả về từ parser | Đơn vị tiến độ đề xuất |
| --- | --- | --- |
| TXT | `parse_txt()` trả `list[str]` theo thứ tự xuất hiện, sau khi chuẩn hóa và chia đoạn. Mỗi đoạn tối đa `max_chars`, mặc định 250 ký tự. | Một đoạn văn bản. |
| SRT | `parse_srt()` trả danh sách mục có `index` (số thứ tự gốc), `start_ms`, `end_ms` và `text` đã chuẩn hóa. | Một mục phụ đề. |

Ví dụ một mục SRT sau khi phân tích.

```json
{"index": 1, "start_ms": 1000, "end_ms": 4000, "text": "Xin chào!"}
```

- `start_ms` và `end_ms` là số nguyên tính bằng mili giây kể từ đầu tài liệu. `00:00:01,000 --> 00:00:04,000` tương ứng từ 1.000 đến 4.000 ms. Parser yêu cầu `end_ms > start_ms`. Hợp đồng đề xuất giữ thứ tự gốc của parser và diễn giải mốc thời gian theo khoảng `[start_ms, end_ms)`.
- Đề xuất đọc và kiểm tra tệp trước khi trả `202`. Trả `400` với `{"detail": "thông báo"}` khi tệp sai định dạng, không giải mã được UTF-8, SRT sai cú pháp/thời gian hoặc không có nội dung có thể đọc. Trả `422` khi thiếu trường multipart hoặc trường yêu cầu sai schema. Lỗi lưu hoặc đọc tệp tạm phía máy chủ trước khi tạo job trả `500`.
- Nếu phát sinh lỗi sau khi đã nhận job, `GET /api/batch/{id}` vẫn trả `200` với `state: "error"` và trường `error` mô tả nguyên nhân. Cách ghép khi các mục phụ đề chồng thời gian hoặc âm thanh dài hơn khung phụ đề là mục cần TTS-1 và TTS-3 thống nhất trước khi tích hợp đầu ra WAV.

Các endpoint batch và settings trong bảng trên vẫn đang chờ nhóm duyệt.
