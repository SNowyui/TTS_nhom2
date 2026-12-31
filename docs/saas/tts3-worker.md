# Bàn giao Batch và Worker của TTS-3

## Phạm vi TTS-3

Các route Batch dùng `SaaSBatchManager` ở server mode khi cấu hình đủ PostgreSQL, Redis và S3. Các cấu hình còn lại dùng `BatchManager` local. Ghép Compose hạ tầng, API và worker để khởi tạo cơ sở dữ liệu và bucket rồi chạy hai container. [Hướng dẫn Docker Compose](../../docker/README.saas-worker.md)

## Chạy worker riêng ngoài Compose

1. Áp dụng `migrations/003_batch_jobs.sql` sau hai migration của TTS-1. Chạy psql với `-X -v ON_ERROR_STOP=1 --single-transaction`.
2. Worker dùng image nền CPU của API và cài thêm `requirements-batch.txt`. Build từ thư mục gốc của repo, hoặc truyền tên image CPU có sẵn qua `--build-arg VIENEU_CPU_IMAGE=<image>`.

   ```powershell
   docker build -f docker/Dockerfile.cpu -t vieneu-api-base:local .
   docker build -f docker/Dockerfile.worker -t vieneu-worker:local .
   ```

3. Cấp cho worker và tiến trình tạo job cùng cấu hình PostgreSQL, Redis, MinIO và quyền đọc, ghi, xóa object trong bucket riêng. Worker chạy bằng `python worker.py` và dùng `VIENEU_DATA_DIR` để ghi tệp tạm. Nếu dùng bundle model trên đĩa, cấp cho worker `VIENEU_MODEL_DIR` và cùng cấu hình `VIENEU_PRECISION` với API. Worker dùng CPU.

| Biến | Cách dùng |
| --- | --- |
| `VIENEU_DATABASE_URL`, `VIENEU_REDIS_URL` | Adapter và worker dùng chung cơ sở dữ liệu và Redis. Hàng đợi dùng Redis Streams với stream `queue:batch`. |
| `VIENEU_S3_ENDPOINT`, `VIENEU_S3_BUCKET` | Origin nội bộ và bucket riêng. Bucket mặc định là `vieneu-audio`. SDK dùng bộ biến xác thực AWS có sẵn trong cấu hình SaaS. |
| `VIENEU_S3_PUBLIC_ENDPOINT` | Origin MinIO mà trình duyệt truy cập được, ví dụ `http://127.0.0.1:19000` khi kiểm thử local. API ký link ngay trên origin này. Mặc định dùng `VIENEU_S3_ENDPOINT`. |
| `VIENEU_S3_PRESIGN_SECONDS` | Hạn của một link tải. Mặc định `300`, demo dùng `30`. |
| `VIENEU_BATCH_WEBHOOK_KEY` | Khóa Fernet dùng chung giữa API và worker. Cần đặt khi client gửi `webhook_secret`. Cấp qua cấu hình bí mật của dịch vụ và giữ khóa đến khi các callback đã được xử lý. |
| `VIENEU_WEBHOOK_ORIGINS` | Danh sách origin callback cho phép trên API. Worker gửi tới URL đã được API kiểm tra. |

Worker mở `GET /health` và `GET /metrics` trên cổng nội bộ 8766. Prometheus có thể lấy `batch_jobs_by_status`, `batch_queue_depth` và `webhooks_total` từ instance worker trong mạng Compose.

## Adapter dùng trong Batch API

Cài `requirements-batch.txt` trong môi trường cần adapter. `BatchSaaSConfig.from_env()` đọc cấu hình nối dịch vụ. Tạo `SaaSBatchManager` với thư mục tạm ghi được và sức chứa Batch. Gọi `close()` khi tiến trình tích hợp dừng.

| Phương thức | Đầu vào và kết quả |
| --- | --- |
| `start(client_id, document, voice, output, ...)` | Nhận `client_id` từ lớp xác thực, tài liệu đã phân tích, thông tin giọng, format và tùy chọn webhook. Trả snapshot `queued` sau khi ghi job vào PostgreSQL. |
| `status(job_id, client_id)` | Kiểm tra chủ job. Khi `ready`, cấp `result_url` và `expires_in`. Gọi lại để cấp link mới trong thời gian lưu kết quả. Client tải trực tiếp từ MinIO bằng URL này. |
| `cancel(job_id, client_id)` | Hủy ngay job đang chờ hoặc ghi yêu cầu hủy cho job đang chạy. Job đã hủy bỏ qua callback. |
| `borrow_result(job_id, client_id)` | Trả đường dẫn file tạm và hàm dọn file để tích hợp route tương thích `/api/batch/{id}/result`. |

Batch API trả `404` khi job không tồn tại hoặc thuộc client khác, `409` khi thao tác xung đột với trạng thái job và `503` khi kho dữ liệu không khả dụng. Hàng đợi đầy trả `429` với `code=queue_full` và `Retry-After: 1`. PostgreSQL giữ tối đa `VIENEU_CPU_QUEUE_SIZE + 1` job đang hoạt động dùng chung cho các API. API kiểm tra quyền `batch`, origin webhook và quota khi tiếp nhận job.

Worker dùng lease trong PostgreSQL để chỉ lượt còn quyền được công bố kết quả. Worker đọc lại các job PostgreSQL chưa đưa được vào Redis và nhận lại job có lease hết hạn. Callback có tối đa ba lượt gửi. Bên nhận có thể dùng `job_id` để xử lý lặp an toàn khi worker dừng giữa lúc gửi callback và lúc ghi nhận phản hồi.

## Kiểm thử TTS-3

Chạy bộ test mặc định để kiểm tra đường dẫn local. Để chạy thêm kiểm thử Batch với dịch vụ thật, đặt `VIENEU_TTS3_TEST_DATABASE_URL`, `VIENEU_TTS3_TEST_REDIS_URL`, `VIENEU_TTS3_TEST_S3_ENDPOINT` và các biến xác thực AWS trỏ đến stack kiểm thử. Các ca tích hợp gọi cả adapter và Batch API để kiểm tra xử lý của worker, quyền truy cập và trạng thái job sau khi khởi tạo lại API. Mỗi ca tạo schema, stream và bucket riêng rồi dọn chúng khi kết thúc.

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -p test_batch_saas.py -v
```
