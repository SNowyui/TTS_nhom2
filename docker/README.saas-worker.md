# Mini-SaaS: Docker Batch Worker (TTS-4)

Áp dụng trên main 082d4aa, sau khi đã hoàn thành hạ tầng và API. Không sửa
Dockerfile.worker của TTS-3, app/, migrations/ hoặc Compose CPU/GPU hiện có.
Gói này cập nhật ba migration, cài Batch dependencies trong API, thêm Worker,
cấu hình MinIO, và đưa Worker metrics vào Grafana. Giữ nguyên .env.saas và các
volume cũ; thêm một volume riêng saas-worker-data. API và Worker dùng chung
cache model và image layers, nhưng mỗi tiến trình vẫn nạp model vào RAM riêng.

## 1. Chuẩn bị

Giải nén ở gốc repository, chấp nhận ghi đè các file Docker do TTS-4 tạo trước
đó. Không xóa hoặc thay thế .env.saas. Mở Docker Desktop.

```powershell
python docker/init_saas_worker_env.py
$composeArgs = @("--env-file", ".env.saas", "-f", "docker/docker-compose.saas.yml", "-f", "docker/docker-compose.saas-api.yml", "-f", "docker/docker-compose.saas-worker.yml", "-f", "docker/docker-compose.saas-gateway.yml", "-f", "docker/docker-compose.monitoring.yml")
docker compose @composeArgs config --quiet
```

Không in config không có --quiet vì có thể chứa thông tin bí mật. Script thêm
khóa Fernet webhook và public MinIO endpoint chỉ khi thiếu, giữ nguyên mật
khẩu cũ. Các biến được dùng chung giữa API và Worker. Chỉ dành cho local demo,
không mở cổng nội bộ Worker ra ngoài.

## 2. Build và chạy API + Worker

```powershell
docker compose @composeArgs build vieneu-api vieneu-worker
docker compose @composeArgs up -d vieneu-api vieneu-worker
docker compose @composeArgs ps -a
```

Worker dùng build additional context từ service vieneu-api, tránh pull image
nền tùy ý. Docker Compose/BuildKit cần hỗ trợ additional_contexts. Cả hai
container cần đủ RAM để nạp CPU model, dù cache trên đĩa dùng chung.
db-migrate chạy 001, 002, 003 trong một transaction; Exited (0) là thành công.
minio-init Exited (0) cũng là thành công. Worker đợi migration, bucket, API
healthy. Khi thiếu RAM, kiểm tra Docker Desktop; không xóa volume.

```powershell
docker compose @composeArgs logs --tail 40 db-migrate
docker compose @composeArgs ps -a
python docker/test_saas_api.py
python docker/test_saas_worker.py
```

Chạy test khi API và worker healthy. Smoke test gửi job qua
`SaaSBatchManager`, kiểm tra worker xử lý, PostgreSQL lưu trạng thái và
MinIO trả về WAV. Test tự thu hồi key đã tạo và giữ lại job cùng kết quả.

Để kiểm tra qua HTTP, tạo API key theo gói `free` hoặc `pro`, dùng key đó
gửi văn bản đến `POST /api/batch` và tra `GET /api/batch/{id}`. Khi job
sẵn sàng, restart riêng container API.

```powershell
docker compose @composeArgs restart vieneu-api
```

Sau khi API healthy, dùng cùng ID và key để tra lại job. Tải WAV qua
`result_url` rồi dùng lại chính link sau `expires_in` giây để kiểm tra
HTTP `403`. Ca hồi quy tự động kiểm tra thêm quyền truy cập và hủy job.
[Kiểm thử TTS-3](../docs/saas/tts3-worker.md#kiểm-thử-tts-3)

## 3. Gateway và Monitoring

Khi cả hai smoke test PASS:

```powershell
docker compose @composeArgs up -d caddy-saas prometheus grafana
docker compose @composeArgs ps -a
python docker/test_saas_gateway.py
python docker/test_saas_monitoring.py
```

Prometheus lấy metrics qua X-Admin-Key của API và cổng nội bộ Worker, gồm
batch_jobs_by_status, batch_queue_depth, webhooks_total. Grafana có dashboard
API & Worker. Không xuất cổng Worker ra máy host. Prometheus và Grafana chỉ
bind loopback. Xem README.monitoring.md về TLS và truy cập dashboard.

## 4. Dừng

```powershell
docker compose @composeArgs stop
```

Không dùng down -v. Nếu cần tạm nghỉ, giữ nguyên các volume và image.
