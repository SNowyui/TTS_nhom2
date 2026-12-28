# Mini-SaaS: Hạ tầng Docker Compose (Ngày 1–2)

Đây là bản bàn giao hạ tầng độc lập, **chưa phải stack hoàn chỉnh tuần 1–2**.
Không thay đổi Docker Compose CPU/GPU, Dockerfile hoặc Desktop mode đang có.

## 1. Cấu trúc file

Giải nén vào **thư mục gốc của repository**, cùng cấp với `run.py`:

- `.env.saas.example`: mẫu cấu hình, có thể commit.
- `docker/docker-compose.saas.yml`: PostgreSQL, Redis, MinIO và bộ khởi tạo bucket.
- `docker/init_saas_env.py`: tạo file môi trường riêng, không ghi đè file cũ.
- `docker/test_saas_infra.py`: kiểm thử kết nối thực tế.
- `docker/README.saas.md`: tài liệu này.

Cần Docker Desktop đang chạy Linux containers, Docker Compose v2 trở lên, Python 3.
Các lệnh bên dưới dùng PowerShell trong VS Code, tại thư mục gốc repo.

## 2. Tạo file môi trường và chạy

Thêm dòng `.env.saas` vào `.gitignore` (nếu chưa có), sau đó chạy:

```powershell
python docker/init_saas_env.py
git check-ignore .env.saas
```

Chỉ tiếp tục khi `git check-ignore` hiển thị `.env.saas`.
Không chia sẻ hoặc commit file này. Script sinh ba mật khẩu khác nhau và
giữ chúng nhất quán giữa credentials và URL kết nối. Không dùng mật khẩu mẫu.
Nếu đã tạo .env.saas thì script không đổi mật khẩu.

```powershell
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml config --quiet
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml up -d
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml ps -a
```

Chờ ba service chính thành `Up (healthy)`. `minio-init` là công việc một lần:
`Exited (0)` là thành công, không cần luôn chạy.

```powershell
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml logs minio-init
python docker/test_saas_infra.py
```

Điều kiện bàn giao: PostgreSQL SELECT 1, Redis PING/SET/GET, bucket và tải
lên/đọc đối tượng MinIO đều PASS. Mã kiểm thử tạo key/đối tượng ngẫu nhiên,
chỉ xóa dữ liệu do chính bài test tạo. Cần chạy thực tế trên máy có Docker.

## 3. Kết nối cho các thành viên

| Dịch vụ | Từ container trong mạng Compose | Từ máy Windows |
|---|---|---|
| PostgreSQL | postgres:5432 | 127.0.0.1:15432 |
| Redis | redis:6379 | 127.0.0.1:16379 |
| MinIO S3 | http://minio:9000 | http://127.0.0.1:19000 |
| MinIO Console | http://minio:9001 | http://localhost:19001 |

Database và PostgreSQL user: `vieneu`. Bucket: `vieneu-audio`.
Mật khẩu lấy từ .env.saas, mỗi thành viên tự tạo trên máy mình.
Tài khoản MinIO demo: vieneu. Đăng nhập Console bằng MINIO_ROOT_PASSWORD.

Biến `VIENEU_DATABASE_URL`, `VIENEU_REDIS_URL`, `VIENEU_S3_ENDPOINT`,
`VIENEU_S3_BUCKET`, `VIENEU_S3_PRESIGN_SECONDS` đã có trong mẫu.
Khi chạy Python trực tiếp trên Windows, dùng các cổng host thay vì tên
service và cổng nội bộ; khi chạy trong mạng Compose, dùng URL nội bộ.
Nếu đổi user, database hoặc mật khẩu, phải đồng bộ các URL.

Chưa tạo schema plans, api_keys, usage_events, batch_jobs:
migration và adapter thuộc các thành viên phụ trách. Không tự tạo schema
trùng với migration của nhóm.

Presigned URL cho trình duyệt phải dùng hostname/cổng truy cập được từ phía
client ngay lúc ký (ví dụ localhost:19000 với demo trên máy); không thay
hostname trong URL sau khi đã ký. Chốt với thành viên phụ trách storage
trước khi ghép API và Caddy.

## 4. Dừng, chạy lại và kiểm tra dữ liệu

```powershell
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml stop
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml up -d
docker compose --env-file .env.saas -f docker/docker-compose.saas.yml ps -a
```

Ba named volume lưu PostgreSQL, Redis (AOF), MinIO. Không chạy `down -v`
hoặc xóa volume nếu cần giữ dữ liệu. PostgreSQL chỉ đọc các biến
khởi tạo DB khi volume trống; đổi mật khẩu sau đó cần đổi trong DB
và đồng bộ cấu hình, không chỉ sửa .env.saas.

Cổng host được bind 127.0.0.1 để chạy demo cục bộ. Nếu trùng cổng, chỉnh
SAAS_*_PORT trong .env.saas, không đổi cổng nội bộ của service.

MinIO sử dụng image cgr.dev/chainguard/minio:latest.
Bucket initialization sử dụng image
cgr.dev/chainguard/minio-client:latest-dev.

Các image này thay thế image MinIO cũ trên Quay
do registry không còn cho phép tải ẩn danh.
Các tag latest được sử dụng cho môi trường demo cục bộ.

## 5. Bàn giao và ghép giai đoạn sau

Lưu ảnh `ps -a`, log minio-init và kết quả smoke test (không chụp mật khẩu
hoặc kết quả config đầy đủ). Chỉ báo "healthy / PASS" khi đã có log thực.

- Ngày 2: bàn giao hạ tầng và URL cho nhóm.
- Ngày 4–5: ghép API sau khi có adapter DB, Redis, S3 và requirements.
  Dùng healthcheck + depends_on; API chỉ khởi động khi các service
  phụ thuộc healthy và minio-init hoàn tất thành công.
- Ngày 7–8: ghép worker theo entrypoint đã bàn giao, 2 replica API sau
  Caddy, Prometheus scrape cả 2 replica và worker; Grafana dashboard.
  Hoàn thiện backup/restore PostgreSQL và lifecycle MinIO theo chính sách
  dữ liệu đã chốt, không áp expiration toàn bucket mặc định.
- Sau khi ghép: chạy regression Python/JS, test restart API không mất
  dữ liệu, kiểm tra chung quota/rate limit qua Redis.

Tài liệu tham khảo:
- https://docs.docker.com/compose/how-tos/startup-order/
- https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/
- https://github.com/minio/minio/blob/master/docs/orchestration/docker-compose/docker-compose.yaml
