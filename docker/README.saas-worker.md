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

Chỉ chạy test khi API và Worker healthy. Smoke test gửi một job qua
SaaSBatchManager trực tiếp, xác minh Worker riêng xử lý, PostgreSQL lưu
trạng thái và file WAV thực được đọc từ MinIO. Test dùng client riêng,
thu hồi đúng key do test tạo; job và object test vẫn tồn tại để làm bằng
chứng. Không in key, password hoặc URL có chữ ký. Test chỉ xác nhận adapter,
không xác nhận POST /api/batch; route hiện vẫn dùng BatchManager local.
Việc TTS-1 nối HTTP Batch routes, kiểm tra TTL qua client và hai API replica
là giai đoạn sau. Không thay app/server.py trong gói này.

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
