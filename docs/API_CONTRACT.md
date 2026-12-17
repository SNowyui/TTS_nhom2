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
| `GET /api/health` | `{"ok": true, "state": "ready"}`. Khi `state` là `loading` hoặc `error`, `ok` là `false` và HTTP vẫn trả `200`. |
| `GET /api/status` | `mode`, `state`, `engine`, `device`, `precision`, `reason`, `gpu`, `load_seconds`, `sample_rate`, `voices`, `error`, `voice_library_error`, `download` và `japanese`. |

- `state` nhận `loading`, `ready` hoặc `error`. `error` là chuỗi mô tả lỗi hoặc `null`.
- `engine` nhận `onnx` hoặc `pytorch`, `device` nhận `cpu` hoặc `cuda`, và `precision` nhận `fp32`, `int8` hoặc `bf16/fp16`. Ba trường này có thể là `null` trước khi chọn xong backend. `reason` mô tả lý do chọn backend, `gpu` là tên GPU hoặc chuỗi rỗng, `load_seconds` là số giây nạp model hoặc `null`.
- `available_cpu_precisions` liệt kê các mức có thể dùng với nguồn trọng số hiện tại. `env_precision_locked`, `env_precision` và `precision_locked_reason` cho biết lý do khóa tùy chọn. Sau một lần đổi mức thất bại, `precision_reload_error` lưu lỗi để giao diện thông báo khi mô hình cũ đã được nạp lại.
- `sample_rate` là `48000`. `voices` là số giọng hiện có khi `ready`.
- `voice_library_error` là thông báo khi thư viện giọng tùy chỉnh không đọc được, hoặc `null` khi bình thường. Model vẫn có thể ở trạng thái `ready` và tổng hợp bằng giọng hệ thống.
- `download` có `active` (boolean), `done` và `total` (byte), `file` (tên tệp hoặc chuỗi rỗng), `error` (chuỗi hoặc `null`).
- `japanese.state` nhận `disabled`, `not_loaded`, `loading`, `ready` hoặc `error`. Ở trạng thái `disabled`, cập nhật bản chạy từ mã nguồn bằng `python -m pip install -r requirements.txt` rồi khởi động lại ứng dụng. Kokoro chỉ tải khi nhận yêu cầu tiếng Nhật hợp lệ đầu tiên; `japanese.download` có `done` và `total` (byte) cho từng tệp đang tải.

## Thư viện giọng

`GET /api/voices` trả một đối tượng có mảng `voices`. Trường `lang` nhận
`vi` cho giọng Việt và `ja` cho giọng Nhật.

```json
{
  "voices": [
    {"id": "Mai Anh", "label": "Mai Anh", "is_custom": false, "lang": "vi"},
    {"id": "ja:jf_alpha", "label": "日本語 · Alpha (女性)", "is_custom": false, "lang": "ja"},
    {"id": "ja:jm_kumo", "label": "日本語 · Kumo (男性)", "is_custom": false, "lang": "ja"},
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

`POST /api/speech` nhận JSON. Chọn giọng Nhật bằng ID `ja:jf_alpha` hoặc
`ja:jm_kumo`; cũng có thể truyền `lang:"ja"` để dùng giọng Nhật mặc định.
Nếu bỏ qua `lang`, ngôn ngữ được suy ra từ prefix của `voice`, còn request cũ
không có prefix tiếp tục chạy tiếng Việt.

```json
{"text": "こんにちは。", "voice": "ja:jf_alpha", "lang": "ja", "stream": true}
```

`text` bắt buộc và dài 1–3000 ký tự. Nội dung chỉ gồm khoảng trắng trả `400`. Khi bỏ qua `voice`, ứng dụng dùng `default_voice` trong cài đặt. `stream` mặc định là `true`.

Yêu cầu hợp lệ đầu tiên tới `/api/speech` hoặc `/api/batch` dùng giọng Nhật khởi động một luồng tải Kokoro trong nền. Trong khi chờ, hai endpoint trả `503` với `Retry-After: 2`. `/api/status` tiếp tục trả trạng thái và tiến độ qua `japanese`. Gửi lại yêu cầu khi `japanese.state` là `ready`. Nếu lần tải thất bại, yêu cầu tiếng Nhật tiếp theo bắt đầu lượt tải mới. Tệp cấu hình, trọng số và giọng tải về đều được kiểm tra SHA-256 trước khi đưa vào bộ nhớ đệm.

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

## Đọc tài liệu và phụ đề

| Endpoint | Yêu cầu và phản hồi |
| --- | --- |
| `POST /api/batch/preview` | Multipart với `file` (`.txt`, `.srt`, `.docx`) hoặc `text` (văn bản dán). Trả `200` với `format` và mảng `segments`. Có thể preview trong khi model đang tải. |
| `POST /api/batch` | Cùng trường `file` hoặc `text` như preview. Nhận `voice`, `output` (`wav` cho một tệp hoặc `zip` cho một tệp mỗi đoạn), `format` (`wav`, `mp3` hoặc `ogg`), `webhook_url` và `webhook_secret` tùy chọn. `output` và `format` mặc định là `wav`. Trả `202` với trạng thái tác vụ. |
| `GET /api/batch/{id}` | Trả `id`, `state`, `completed`, `total`, `cancel_requested` và `error`. Trạng thái gồm `queued`, `running`, `ready`, `cancelled` và `error`. Khi `ready`, trả thêm `result_url`. |
| `GET /api/batch/{id}/result` | Trả tệp tải xuống với MIME `audio/wav`, `audio/mpeg`, `audio/ogg` hoặc `application/zip`. Tác vụ chưa có kết quả trả `409`. |
| `DELETE /api/batch/{id}` | Nhận yêu cầu hủy và trả `202` với trạng thái tác vụ. Kiểm tra lại `GET /api/batch/{id}` để xác nhận `cancelled`. Tác vụ đã ở `ready` hoặc `error` trả `409`. |

ID chưa tồn tại hoặc đã hết hạn trả `404`. Upload file quá 10 MiB trả `413`. Batch có một worker với số chỗ chờ bằng `VIENEU_CPU_QUEUE_SIZE`. Khi đầy, thụ lý batch mới trả `429` với `Retry-After: 1`. Batch dùng cùng khóa CPU với tổng hợp và nhân bản giọng. Hủy dừng sau khung inference đang chạy, hoặc dừng ngay khi job đang chờ khóa. Kết quả và bản ghi hết hạn sau một giờ kể từ khi job kết thúc. File đang được tải giữ đến khi tải xong. Kết quả được lưu tạm trong `DATA/batch`.

### Webhook khi batch kết thúc

Khi có `webhook_url`, server gửi `POST` với JSON gồm `job_id`, `state`, `result_url`, `error` và `timestamp` UTC. Các trạng thái phát webhook là `ready` và `error`. `result_url` là đường dẫn tương đối trong ứng dụng khi `ready` và là `null` khi `error`. Nếu có `webhook_secret`, header `X-VieNeu-Signature` chứa `sha256=<hex>` tính bằng HMAC-SHA256 trên đúng bytes của body.

Webhook có tối đa ba lần gửi. Lỗi kết nối, timeout, HTTP `408`, `429` và `5xx` được thử lại. Gửi webhook diễn ra trong worker riêng và kết quả batch vẫn có thể tải nếu đích callback lỗi. Phản hồi chuyển hướng kết thúc lượt gửi. Một yêu cầu có webhook có thể nhận `429` khi hàng đợi gửi webhook đã đầy.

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

- WAV là PCM 16-bit little-endian mono 48 kHz. Với TXT và DOCX, các đoạn được nối tiếp. Với SRT, WAV đặt từng mục vào khoảng `[start_ms, end_ms)`, giữ khoảng trống bằng im lặng và cắt phần âm thanh vượt mốc kết thúc. Các mục chồng thời gian được trộn và giới hạn biên độ PCM. ZIP có một WAV độc lập cho mỗi đoạn hoặc mục phụ đề theo thứ tự nguồn, đặt tên `0001.wav`, `0002.wav` và tiếp tục như vậy.
- Backend kiểm tra đầu vào trước khi trả `202`. Định dạng tệp sai, UTF-8 lỗi, SRT sai cú pháp hoặc thời gian, đầu vào rỗng, hoặc gửi đồng thời `file` và `text` trả `400`. Giá trị `output` sai schema trả `422`.
- Khi sinh âm thanh lỗi sau lúc nhận job, endpoint trạng thái trả `200` với `state` là `error` và trường `error` giải thích nguyên nhân.

## Cài đặt và tắt ứng dụng

- `GET /api/settings` trả cấu hình đã lưu gồm `default_voice` và `precision`. Giá trị mặc định là `Thục Đoan` và `fp32`. Khi giọng đã lưu không có trong mô hình đang chạy, ứng dụng thử giọng mặc định rồi dùng giọng khả dụng đầu tiên.
- `PUT /api/settings` lưu cấu hình vào `DATA/settings.json` và trả `200` với cấu hình đã lưu, `reloaded` và `message`. Gửi cả hai trường khi cập nhật. Giọng mới áp dụng cho yêu cầu tiếp theo có bỏ qua `voice`.
- Trên CPU, khi chọn một mức Precision khả dụng khác với mức đang chạy, API trả `reloaded: true` và nạp mô hình trong nền. Theo dõi `state` và `precision` ở `GET /api/status`. Yêu cầu đổi mức trong lúc đang nạp trả `409`. Nếu không nạp được mức mới, máy chủ thử khôi phục mức đã chạy trước đó.
- GPU dùng `bf16/fp16`. Trên CPU, `VIENEU_PRECISION=fp32|int8` được ưu tiên hơn cấu hình đã lưu. Cả hai trường hợp vẫn cho phép đổi giọng mặc định và giữ lựa chọn Precision CPU đã lưu.
- Với một bộ trọng số cục bộ, yêu cầu chọn mức thiếu trọng số trả `400`. Khi khởi động với lựa chọn đã lưu không có trong bộ cục bộ, máy chủ dùng mức có sẵn và báo mức thực tế qua `GET /api/status`. Một giá trị `VIENEU_PRECISION` hợp lệ mà bộ cục bộ không hỗ trợ sẽ báo lỗi rõ ràng khi nạp mô hình.
- `POST /api/shutdown` nhận lệnh từ địa chỉ loopback khi chạy Desktop bằng `run.py` và trả `202` với `{"ok": true}` trước khi tắt. Chế độ server và yêu cầu từ origin khác trả `403`. Nếu chạy bằng launcher không cung cấp callback tắt app thì trả `503`.
