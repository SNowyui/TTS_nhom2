# Mini-SaaS: HTTPS Gateway & Monitoring (giai đoạn sau API)

Phạm vi: demo cục bộ. Các overlay dùng chung project `vieneu-saas` với các
dịch vụ hạ tầng, API và Worker. Không ghi đè Dockerfile CPU/GPU, migration
gốc hay volume dữ liệu.

## 1. Chuẩn bị

Chạy tại thư mục gốc repo trong PowerShell, sau khi đã hoàn thành
`python docker/test_saas_api.py` và `python docker/test_saas_worker.py`. Giải nén gói vào repo và thay các file
monitoring cũ nếu được hỏi. Không thay thế `.env.saas`.

```powershell
python docker/init_saas_monitoring_env.py
$composeArgs = @("--env-file", ".env.saas", "-f", "docker/docker-compose.saas.yml", "-f", "docker/docker-compose.saas-api.yml", "-f", "docker/docker-compose.saas-worker.yml", "-f", "docker/docker-compose.saas-gateway.yml", "-f", "docker/docker-compose.monitoring.yml")
docker compose @composeArgs config --quiet
docker compose @composeArgs up -d caddy-saas prometheus grafana
docker compose @composeArgs ps -a
```

Dùng `config --quiet` thay vì in toàn bộ cấu hình (có thể chứa mật khẩu).
Nếu lỗi, xem riêng log dịch vụ bằng `docker compose @composeArgs logs --tail 80 prometheus`
hoặc tên dịch vụ `caddy-saas`, `grafana`. Không gửi nội dung .env.saas.

## 2. Kiểm thử

```powershell
python docker/test_saas_gateway.py
python docker/test_saas_monitoring.py
```

Gateway test kiểm tra redirect 308, lấy chứng chỉ CA công khai của Caddy
và xác thực chứng chỉ HTTPS trong test (không tắt xác thực TLS, không cài CA
vào kho tin cậy của Windows). Monitoring test đợi Prometheus scrape API và Worker thật,
đọc các metric của API và xác nhận datasource/dashboard Grafana.

| Thành phần | Địa chỉ mặc định |
| --- | --- |
| API trực tiếp (loopback) | http://127.0.0.1:18765/api/health |
| Caddy HTTP | http://localhost:18080 |
| Caddy HTTPS | https://localhost:18443 |
| Prometheus targets | http://127.0.0.1:19090/targets |
| Grafana | http://127.0.0.1:13000 |

Caddy chỉ cấp chứng chỉ cho localhost bằng CA nội bộ, nên trình duyệt có thể
cảnh báo nếu CA chưa được tin cậy; kết quả test Python xác thực bằng đúng CA.
Không bỏ qua cảnh báo TLS cho các máy chủ bên ngoài.

Grafana: đăng nhập bằng tài khoản `admin`; mật khẩu ban đầu nằm ở biến
`GRAFANA_ADMIN_PASSWORD` trong .env.saas. Xem riêng trên máy, không gửi ảnh
chứa mật khẩu. Nếu đã đăng nhập và đổi mật khẩu trước đây thì dùng mật khẩu
đã đổi; biến này chỉ thiết lập mật khẩu ban đầu cho volume mới.

Dashboard: Dashboards > VieNeu Mini-SaaS > VieNeu Mini-SaaS • API & Worker Monitoring.
Các biểu đồ request/latency cần có lưu lượng và ít nhất hai lần scrape;
HTTP 429/5xx có thể chưa có dữ liệu nếu chưa phát sinh. Batch được đọc từ Worker, không cộng các số liệu local của API. Không giả lập số liệu.

## 3. Bảo mật và phạm vi

- Cổng xuất ra chỉ bind 127.0.0.1. Không dùng cấu hình này để public Internet.
- Compose lấy SAAS_ADMIN_KEY từ môi trường dự án và gắn file secret chỉ
  trong Prometheus; không ghi khóa vào prometheus.yml/dashboard/Git.
  Cần Docker Compose hỗ trợ secret nguồn environment (khác Docker Swarm).
- API hiện vẫn dùng biến môi trường admin key như giai đoạn trước. Prometheus
  có quyền đọc metrics bằng khóa quản trị hiện có, chưa có khóa riêng
  read-only. Không công khai Prometheus/Grafana hay Docker socket; người có
  quyền Docker có thể truy cập container/secrets.
- Giữ .env.saas trong .gitignore. Khi đổi SAAS_ADMIN_KEY, đồng bộ môi trường
  và tạo lại cả vieneu-api và prometheus (`up -d --force-recreate vieneu-api prometheus`).
- Caddy proxied request có thể được API nhận diện theo IP của proxy vì
  API đang không tin cậy forwarded headers từ mạng Docker. Không chỉnh
  FORWARDED_ALLOW_IPS thành wildcard. Định cấu hình trusted proxies cụ thể
  trước khi triển khai công khai hoặc cần giới hạn theo IP khách hàng.
- Grafana và Prometheus có volume riêng; dừng bằng
  `docker compose @composeArgs stop caddy-saas prometheus grafana`.
  Không dùng `down -v` nếu muốn giữ dữ liệu. Caddy dùng tag 2-alpine
  (cùng dòng với cấu hình cũ); cần pin digest khi triển khai production.

## 4. Tài liệu

- https://docs.docker.com/reference/compose-file/secrets/
- https://prometheus.io/docs/prometheus/latest/configuration/configuration/
- https://caddyserver.com/docs/caddyfile/directives/reverse_proxy
- https://grafana.com/docs/grafana/latest/administration/provisioning/
