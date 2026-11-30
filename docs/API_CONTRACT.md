# Hợp đồng HTTP API VieNeu TTS

Bản Tuần 1 để nhóm duyệt. Ví dụ dùng `http://127.0.0.1:8765`, địa chỉ mặc định của `run.py`. FastAPI cung cấp giao diện thử API tại `/docs` và schema tại `/openapi.json`.

## Cấu hình khi khởi động

| Biến môi trường | Hành vi |
| --- | --- |
| `VIENEU_MODE` | Nhận `desktop` (mặc định) hoặc `server`. `run.py` tự mở trình duyệt ở `desktop` trừ khi có `--no-browser`. `server` chạy không mở trình duyệt. Chọn địa chỉ lắng nghe bằng `--host`. |
| `VIENEU_DATA_DIR` | Ghi đè thư mục dữ liệu. Đường dẫn tương đối tính từ thư mục làm việc. Mặc định là `data/` trong checkout khi chạy từ mã nguồn hoặc `%LOCALAPPDATA%\VieNeuTTS` trong bản đóng gói. Thư mục này chứa thư viện `user_voices.json`, tệp tham chiếu tạm và model do bản thin tải xuống. |

`GET /` trả giao diện HTML. Đặt tài nguyên giao diện trong `app/static/` và tham chiếu qua `/static/<đường-dẫn-tương-đối>`.

## Trạng thái

| Endpoint | Phản hồi `200 OK` |
| --- | --- |
| `GET /api/health` | `{"ok": true, "state": "ready"}`. Khi `state` là `loading` hoặc `error`, `ok` là `false` và HTTP vẫn trả `200`. |
| `GET /api/status` | `mode`, `state`, `engine`, `device`, `precision`, `reason`, `gpu`, `load_seconds`, `sample_rate`, `voices`, `error` và `download`. |

- `state` nhận `loading`, `ready` hoặc `error`. `error` là chuỗi mô tả lỗi hoặc `null`.
- `engine` nhận `onnx` hoặc `pytorch`, `device` nhận `cpu` hoặc `cuda`, và `precision` nhận `fp32`, `int8` hoặc `bf16/fp16`. Ba trường này có thể là `null` trước khi chọn xong backend. `reason` mô tả lý do chọn backend, `gpu` là tên GPU hoặc chuỗi rỗng, `load_seconds` là số giây nạp model hoặc `null`.
- `sample_rate` là `48000`. `voices` là số giọng hiện có khi `ready`.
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

Giọng tùy chỉnh được nạp lại từ `user_voices.json` khi khởi động. Dùng một tiến trình ứng dụng cho mỗi `VIENEU_DATA_DIR` để các thao tác ghi thư viện được tuần tự hóa.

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

## Đề xuất API để nhóm thống nhất cho Tuần 2

| Endpoint | Yêu cầu và phản hồi đề xuất |
| --- | --- |
| `POST /api/batch` | Multipart gồm `file` (`.txt`, `.srt` hoặc `.docx`), `voice` là ID giọng và `output` là `wav` hoặc `zip`. Trả `202` với `id` và `state`. |
| `GET /api/batch/{id}` | Trả `id`, `state`, `completed`, `total` và `error`. Trạng thái đề xuất gồm `queued`, `running`, `ready`, `cancelled`, `error`. Khi `ready`, trả thêm `result_url`. ID chưa tồn tại trả `404`. |
| `GET /api/batch/{id}/result` | Trả `audio/wav` hoặc `application/zip` khi kết quả sẵn sàng. Tác vụ chưa có kết quả trả `409`, ID chưa tồn tại trả `404`. |
| `DELETE /api/batch/{id}` | Yêu cầu hủy tác vụ đang chờ hoặc đang chạy, trả `202` khi nhận yêu cầu. Client đọc `GET /api/batch/{id}` để xác nhận `cancelled`. |
| `GET` và `PATCH /api/settings` | Đọc và cập nhật một phần cấu hình. TTS-4 chốt danh sách trường và giá trị mặc định của `settings.json`. |

Các mục trên đang chờ nhóm duyệt. Với chế độ server, phần triển khai xác thực dự kiến nhận `X-API-Key`, trả `401` khi thiếu hoặc sai khóa nếu đã bật xác thực, cấu hình danh sách origin CORS, và trả `429` khi hàng đợi CPU đầy. Hiện `VIENEU_MODE=server` chỉ tác động tới việc mở trình duyệt và giá trị `mode` trong trạng thái.
