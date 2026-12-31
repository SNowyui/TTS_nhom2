# Mini-SaaS: Docker API + PostgreSQL + Redis (giai đoạn sau ngày 1–2)

Áp dụng với main commit 082d4aa. Chỉ thêm file Docker, không thay đổi
app/, migrations/, Compose CPU/GPU, bản Desktop hoặc các file monitoring.
Hạ tầng ngày 1–2 vẫn là file docker/docker-compose.saas.yml.

## 1. Chuẩn bị

Giải nén các file vào thư mục gốc repository (cùng cấp run.py).
Đang ở nhánh feat/saas-api-docker. Docker Desktop dùng Linux containers.
Giữ nguyên .env.saas, các volume PostgreSQL/Redis/MinIO và migration hiện có.

```powershell
python docker/init_saas_api_env.py
python docker/init_saas_worker_env.py
git check-ignore .env.saas
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml -f docker/docker-compose.saas-api.yml config --quiet
```

Script thêm SAAS_ADMIN_KEY riêng và SAAS_API_PORT=18765 nếu chưa có. Không
in khóa ra terminal, không ghi đè mật khẩu cũ; đừng commit .env.saas.

## 2. Chạy stack

```powershell
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml -f docker/docker-compose.saas-api.yml up -d --build
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml -f docker/docker-compose.saas-api.yml ps -a
```

- postgres, redis, minio: healthy.
- minio-init và db-migrate: Exited (0) là thành công.
- vieneu-api: healthy sau khi tải và nạp mô hình lần đầu.
- API: http://127.0.0.1:18765 (hoặc SAAS_API_PORT tự đặt).

Dockerfile.saas cài requirements.txt và requirements-batch.txt (bao gồm requirements-saas.txt).
Mỗi lần db-migrate chạy, ba migration chính thức được áp dụng trong
một transaction với ON_ERROR_STOP; không đặt lại hạn mức đã tồn tại.
Docker volume riêng giữ dữ liệu API và cache mô hình. Do cache mới độc
lập với bản CPU cũ, lần đầu có thể cần tải mô hình và tốn thêm dung lượng.
Nếu thiếu dung lượng, dừng lại kiểm tra Docker Desktop; không xóa volume.

```powershell
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml -f docker/docker-compose.saas-api.yml logs --tail 50 db-migrate
curl.exe -s http://127.0.0.1:18765/api/health
```

Kết quả mong đợi: {"ok":true,"state":"ready","mode":"server"}.
Nếu API chưa healthy, xem log vieneu-api (che bí mật trước khi chia sẻ).

## 3. Kiểm thử API thực tế

Sau khi API healthy, chạy trong terminal tại gốc repo:
```powershell
python docker/test_saas_api.py
```

Kiểm tra quyền truy cập, tạo Free key, kiểm tra SHA-256 trong PostgreSQL,
5 lần HTTP 200 và lần thứ 6 HTTP 429 với Retry-After, bộ đếm Redis, usage
trong PostgreSQL, metrics được bảo vệ, thu hồi key và HTTP 401.
Test chạy bên trong API container và không in các khóa.
Chỉ dùng trên stack thử nghiệm cục bộ, khi không có traffic khác.
Test thu hồi key ngẫu nhiên do chính nó tạo; bản ghi key đã thu hồi và
usage vẫn được lưu làm bằng chứng. Test yêu cầu RPM Free mặc định là 5.

Để dùng UI quản trị, sao chép SAAS_ADMIN_KEY từ file .env.saas riêng
trên máy bạn (không gửi ảnh chứa khóa), dùng gói Free mặc định và giữ
trống giới hạn riêng. API sẽ tự lấy chính sách từ bảng plans.

## 4. Phạm vi và bước sau

Đây là 1 API replica. Cấu hình S3, Batch dependencies và migration đã có,
nhưng các HTTP Batch route vẫn dùng BatchManager local ở commit 082d4aa.
Làm tiếp theo README.saas-worker.md để khởi chạy Worker, gateway và monitoring.

Dừng riêng API mà giữ toàn bộ volume:
```powershell
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml -f docker/docker-compose.saas-api.yml stop vieneu-api
```
Không dùng down -v. Không chạy Compose config không có --quiet để tránh
in bí mật đã được thay thế. Khi thay đổi code, chạy lại build và các test
Python/JavaScript của nhóm; không push trực tiếp vào main.
