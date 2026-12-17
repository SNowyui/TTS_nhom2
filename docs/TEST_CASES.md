# Ca kiểm thử TTS-5 — Internal TTS Microservice

## Baseline trước khi tích hợp TTS-1

- Ngày chạy 16/12/2026 trên Windows, Python 3.11.18, Node.js 24.23.0.
- Nhánh QA **feat/tts5-qa-docs**, tạo từ [main tại 9b5ed5e](https://github.com/SNowyui/TTS_nhom2/commit/9b5ed5ea0c8591f4202dd1e75294e40fb597aa26). Bản này đã có phần usage/audio của TTS-2 và Batch Webhook của TTS-3.

| Bộ kiểm thử | Lệnh | Kết quả |
| --- | --- | --- |
| Python | .venv\Scripts\python.exe -m unittest discover -s tests -v | **Pass — 106 test** |
| Node.js | node tests/test_wav_name.mjs | **Pass — 13 ca đặt tên WAV** |

Bộ test hiện có kiểm tra key đơn, hàng đợi CPU đầy và nhả suất sau khi stream kết thúc trong [test_server_middleware.py](../tests/test_server_middleware.py). [test_batch.py](../tests/test_batch.py) đã kiểm tra hủy job đang chờ khóa và nhả khóa sau khi hủy job đang chạy, ở cấp BatchManager. Các ca HTTP và tích hợp dưới đây có kết quả riêng.

Đợt bổ sung ngày 17/12/2026 tại commit **9997dc9**. AUTH-03 đến AUTH-06 chạy qua HTTP trên server và Desktop với mô hình CPU thật. LIMIT-03 và BATCH-CANCEL-01 đến BATCH-CANCEL-03 chạy qua chính FastAPI, middleware hàng đợi và BatchManager, với engine thử nghiệm được điều khiển bằng tín hiệu đồng bộ để xác định chính xác thời điểm hủy.

## Chuẩn bị môi trường

- Chạy server CPU với dữ liệu thử nghiệm riêng qua VIENEU_DATA_DIR và dùng key thử nghiệm. Xác nhận GET /api/health báo ready trước các ca cần tổng hợp giọng.
- Chuẩn bị hai client A và B, một key tương thích cũ nếu ca yêu cầu, văn bản ngắn và mẫu WAV hợp lệ cho POST /api/voices.
- Với test tự động cần giữ request hoặc job ở một trạng thái, dùng runtime giả và tín hiệu đồng bộ để điều khiển lúc bắt đầu, lúc tiếp tục. Đặt timeout cho các lần chờ.
- Khi chạy một ca, ghi mã commit, mã HTTP, header liên quan, trạng thái job và kết quả Pass hoặc Fail. Che giá trị key và secret trong mọi bằng chứng.

## 1. API key và quyền quản trị

Kiểm thử HTTP ngày 17/12/2026 trên Windows tại commit **9997dc9**. Server QA chạy trên loopback với mô hình CPU thật và dữ liệu riêng. Hai lần khởi động dùng chung kho key thử nghiệm. Kết quả Speech được xác minh bằng tệp WAV mono 48 kHz có dữ liệu âm thanh.

| Mã | Thiết lập và thao tác | Kỳ vọng | Kết quả |
| --- | --- | --- | --- |
| AUTH-01 | Qua POST /api/admin/keys với X-Admin-Key hợp lệ, tạo client A và B. Dùng lần lượt hai key qua X-API-Key để gọi GET /api/voices. | Cả hai key hoạt động. Thiếu key, key sai hoặc key đã thu hồi trả 401 trên route được bảo vệ. GET /api/health vẫn truy cập được. | **Pass**. Tạo A và B đều trả 201. GET /api/voices trả 200 với cả hai key. Speech trả 200 và xuất WAV với cả hai key. Thiếu key, key sai và key B đã thu hồi đều trả 401. Health công khai trả 200. |
| AUTH-02 | Thu hồi B qua POST /api/admin/keys/{client_id}/revoke. Gọi lại bằng A và B, rồi khởi động lại server với cùng DATA và thử lại. | B trả 401 ngay sau thu hồi và sau khi khởi động lại. A vẫn nhận 200. | **Pass**. Thu hồi B trả 200. Trước và sau khi khởi động lại, GET /api/voices trả B = 401 và A = 200. Speech bằng A trả 200 và xuất WAV ở cả hai lần kiểm tra. |
| AUTH-03 | Chạy với VIENEU_API_KEY cũ và một client B trong kho key mới. Gọi API bằng từng key, rồi thử một key khác. | Key cũ và key B nhận 200. Key khác trả 401. | **Pass**. Key cũ từ VIENEU_API_KEY và key vừa tạo đều nhận 200 trên GET /api/voices. Key sai nhận 401. |
| AUTH-04 | Thử các route admin bằng key client hoặc X-Admin-Key sai. Chạy lại với VIENEU_ADMIN_KEY bỏ trống rồi thử các route admin, gồm GET /api/admin/usage. | Chỉ X-Admin-Key hợp lệ có quyền quản trị khi admin được cấu hình. Các route admin trả 403 khi thiếu cấu hình. | **Pass**. Cả bốn thao tác admin trả 403 khi dùng key client, dùng Admin Key sai hoặc để trống VIENEU_ADMIN_KEY. Admin Key hợp lệ gọi danh sách key và usage đều trả 200. |
| AUTH-05 | Tạo key, gọi GET /api/admin/keys, thu hồi key và đọc dữ liệu lưu cùng log của phiên kiểm thử. | Key gốc chỉ xuất hiện trong phản hồi tạo key. Kho key lưu SHA-256 và metadata. Danh sách, phản hồi thu hồi, phản hồi lỗi và log đều giữ kín key gốc. | **Pass**. Phản hồi tạo key trả 201 với Cache-Control: no-store. Xác nhận kho lưu đúng SHA-256. Phản hồi liệt kê, thu hồi, từ chối key và các tệp kho key, usage, log được kiểm tra đều giữ kín key gốc. |
| AUTH-06 | Chạy ở desktop mode với các biến cấu hình server còn đặt, rồi gọi GET /api/voices và thử các route quản trị. | GET /api/voices giữ luồng desktop hiện có. Chức năng quản trị và xác thực nhiều key chỉ hoạt động trong server mode. | **Pass**. Health báo mode desktop. GET /api/voices không cần key và trả 200. Cả bốn route quản trị trả 404. |

## 2. Hai nguyên nhân trả HTTP 429

| Mã | Thiết lập và thao tác | Kỳ vọng | Kết quả |
| --- | --- | --- | --- |
| LIMIT-01 | Đặt client A ở 2 lượt/phút. Trong một cửa sổ hạn mức, gọi GET /api/voices ba lần bằng A và một lần bằng B. Gọi lại bằng A sau khi hết thời gian chờ. | Hai lượt đầu của A qua. Lượt tiếp theo trả 429 do hạn mức, kèm Retry-After, X-RateLimit-Remaining và X-RateLimit-Reset. Remaining bằng 0 ở lượt bị chặn. B và lượt A sau khi hạn mức mở lại đều qua. | **Pass** trên 9997dc9. A ở mức 2 RPM nhận 200, 200, 429 với code rate_limit_exceeded, Retry-After = 60, X-RateLimit-Remaining = 0 và X-RateLimit-Reset là mốc Unix hợp lệ. B vẫn nhận 200. Sau thời gian chờ, A gọi lại trả 200. |
| LIMIT-02 | Đặt RPM cao, VIENEU_CPU_QUEUE_SIZE=0 và giữ một stream CPU đang chạy. Gửi lần lượt yêu cầu Speech, Clone Voice và Batch hợp lệ khi stream còn giữ suất. Thử lại sau khi kết thúc hoặc ngắt stream. | Các yêu cầu trong lúc đầy trả 429 do hàng đợi CPU. Sau khi suất được nhả, yêu cầu hợp lệ tiếp theo được nhận. Kiểm tra nguyên nhân theo hợp đồng lỗi để phân biệt với LIMIT-01. | **Pass** trên 9997dc9, server CPU thật với 300 RPM và VIENEU_CPU_QUEUE_SIZE=0. Khi stream đang chạy, cả Speech, Clone Voice và Batch trả 429 với CPU request queue is full, Retry-After = 1 và hạn mức lượt gọi vẫn còn. Sau khi đóng stream, Speech trả 200 và xuất WAV. Batch trả 202, đạt ready và tải kết quả trả 200. |
| LIMIT-03 | Giữ một job Batch đang inference với cùng cấu hình của LIMIT-02. Trong lúc đó gửi Speech và Clone Voice. Hủy Batch, chờ job chuyển sang cancelled và gửi lại yêu cầu. | Hai API dùng chung chính sách admission với Batch. Sau khi Batch dừng và nhả suất, yêu cầu mới được nhận. | **Pass**. Khi Batch giữ suất CPU, Speech và Clone Voice đều trả 429 do hàng đợi đầy với Retry-After = 1. Hủy Batch trả 202 và job chuyển sang cancelled. Speech và Clone Voice đều được nhận lại, trả 200 với engine thử nghiệm. |

Kiểm tra bổ sung sau LIMIT-02. Lượt Clone Voice sau khi đóng stream chạm giới hạn chờ của trình kiểm thử ở 35 giây và lại chạm giới hạn chờ khi thử với 90 giây. Health vẫn báo ready. Cần kiểm tra riêng thời gian xử lý Clone Voice trên CPU.

Ca hàng đợi dùng Batch với webhook_url để trống nhằm cô lập chính sách admission CPU. Cần đối chiếu trường phân biệt nguyên nhân 429 và định dạng giá trị Reset với hợp đồng của TTS-1 trước khi viết assertion cho các trường này.

## 3. Hủy Batch

| Mã | Thiết lập và thao tác | Kỳ vọng | Kết quả |
| --- | --- | --- | --- |
| BATCH-CANCEL-01 | Dành ít nhất một chỗ chờ, giữ công việc đang chiếm CPU rồi tạo Batch bằng POST /api/batch. Xác nhận job đang ở queued. Gọi DELETE /api/batch/{id} trước khi job bắt đầu inference. | DELETE trả 202. GET /api/batch/{id} chuyển sang cancelled. Runtime giả ghi nhận job chưa chạy inference và chỗ chờ được giải phóng. | **Pass**. Hủy job queued trả 202, trạng thái chuyển sang cancelled với 0 đoạn hoàn tất và 0 lần inference. Batch thay thế được nhận 202 trong lúc job đầu vẫn chạy và sau đó đạt ready. |
| BATCH-CANCEL-02 | Tạo Batch có nhiều đoạn. Khi job đang chạy một đoạn, gọi DELETE /api/batch/{id} rồi cho đoạn đang chạy kết thúc. Sau đó gửi một yêu cầu Speech hợp lệ và tạo một job Batch mới. | DELETE trả 202. Job dừng sau đoạn đang chạy, GET báo cancelled và GET /api/batch/{id}/result trả 409. Speech và Batch mới chạy được, xác nhận worker, khóa CPU và suất admission đã được giải phóng. | **Pass**. Hủy job running trả 202. Engine chỉ vào đoạn đầu trong 3 đoạn rồi nhả khóa CPU. Job chuyển sang cancelled và tải kết quả trả 409. Speech tiếp theo trả 200. Batch mới trả 202 và đạt ready. |
| BATCH-CANCEL-03 | Tạo Batch và đợi job ready. Gọi DELETE /api/batch/{id} rồi tải lại kết quả đã tạo. | DELETE trả 409. GET trạng thái vẫn là ready và tệp kết quả vẫn tải được. | **Pass**. Hủy job ready trả 409. GET trạng thái vẫn báo ready. Tải lại kết quả trả 200 và nội dung WAV trùng từng byte với tệp trước khi thử hủy. |

Mã HTTP và trạng thái Batch dựa trên [hợp đồng API hiện hành](API_CONTRACT.md#đọc-tài-liệu-và-phụ-đề). Khi tích hợp TTS-1, chạy lại LIMIT-02, LIMIT-03, BATCH-CANCEL-01 và BATCH-CANCEL-02 với chính sách admission chung.

## 4. Usage, định dạng âm thanh và Batch Webhook

Kiểm thử tích hợp trên Windows với mã backend tại `9997dc9`, mô hình CPU thật và dữ liệu QA riêng. Bộ nhận webhook chạy trên loopback. Ca lỗi Batch dùng một lỗi tổng hợp được chèn trong phiên thử nghiệm.

| Mã | Thao tác | Kết quả |
| --- | --- | --- |
| USAGE-01 | Gửi yêu cầu bằng hai key khác nhau, trong đó client A có một yêu cầu lỗi. Lọc thống kê theo `client_id` và khoảng thời gian. | **Pass**. A có 2 lượt, 9 ký tự và tỷ lệ lỗi 0,5. B có 1 lượt, 17 ký tự và tỷ lệ lỗi 0. Khoảng thời gian trước khi gửi trả 0 lượt. |
| SPEECH-FORMAT-01 | Xuất MP3 và OGG từ Speech, rồi thử stream MP3. | **Pass**. Cả hai tệp đều giải mã được ở 48 kHz với MIME `audio/mpeg` và `audio/ogg`. Yêu cầu stream MP3 trả 400. |
| BATCH-FORMAT-01 | Xuất tệp đơn MP3/OGG từ văn bản và ZIP MP3/OGG từ SRT hai đoạn. | **Pass**. Hai tệp đơn có MIME đúng. Mỗi ZIP có hai tệp đúng phần mở rộng. Cả sáu tệp âm thanh đều giải mã được ở mono 48 kHz và có mẫu âm thanh. |
| WEBHOOK-01 | Nhận callback khi Batch đến trạng thái `ready`. | **Pass**. Nhận đủ `job_id`, `state`, `result_url`, `error` và `timestamp` UTC. Tải được kết quả từ `result_url`. HMAC-SHA256 khớp trên byte thô của body. |
| WEBHOOK-02 | Mô phỏng lỗi tổng hợp sau khi Batch được nhận. | **Pass**. Callback báo `error`, có mô tả lỗi và `result_url: null`. Chữ ký hợp lệ. API tải kết quả trả 409. |
| WEBHOOK-03 | Bộ nhận trả 503 ở lần đầu, rồi 204 ở lần thứ hai. | **Pass**. Hai lần gửi có nội dung byte và chữ ký giống nhau, rồi lượt giao kết thúc sau khi nhận 204. |

CI tự chạy lại ba ca webhook qua `tests/test_batch_webhook.py`, dùng bộ nhận HTTP cục bộ để đối chiếu body, chữ ký HMAC và lần gửi lại sau `503`.

Sau khi cập nhật theo `main` tại `1d0b964`, chạy lại toàn bộ test theo cấu hình CI. Cả 115 test Python, 13 ca đặt tên WAV và 6 ca Batch retry đều qua.
