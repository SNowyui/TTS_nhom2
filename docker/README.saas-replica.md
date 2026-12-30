# Mini-SaaS — API replica & Load Balancing (demo local)

Overlay tùy chọn, không ghi đè 5 file Compose giai đoạn trước. API chính vẫn
ở cổng loopback 18765; replica chỉ ở mạng Docker, dùng cùng PostgreSQL, Redis,
MinIO và cache model, nhưng volume `/app/data` riêng tránh hai tiến trình ghi
chung file local. Caddy giữ CA và volume cũ; Prometheus thêm một target vào
job `vieneu-api`, dashboard Grafana cũ tự đọc thêm instance.

**Phạm vi:** Round-robin ở `/lb/api/health`, `/lb/api/status` và
`/lb/api/speech` (chỉ dùng giọng preset để thử speech). Các URL nguyên bản,
UI, giọng nhân bản, settings, local batch và admin vẫn về API chính. Chưa
đảm bảo HA toàn bộ UI, giọng custom hay HTTP Batch, vì state local chưa
được chia sẻ. Không tự retry POST speech sau lỗi để tránh lặp request.
Không công khai ra Internet; tất cả host ports chỉ bind loopback. Không
thêm `.env.saas` vào Git. Không thay đổi cơ chế auth.

## 1. Chạy từ thư mục gốc bằng PowerShell

```powershell
$replicaArgs = @(
    "--env-file", ".env.saas",
    "-f", "docker/docker-compose.saas.yml",
    "-f", "docker/docker-compose.saas-api.yml",
    "-f", "docker/docker-compose.saas-worker.yml",
    "-f", "docker/docker-compose.saas-gateway.yml",
    "-f", "docker/docker-compose.monitoring.yml",
    "-f", "docker/docker-compose.saas-replica.yml"
)
docker compose @replicaArgs config --quiet
docker compose @replicaArgs config --services
docker compose @replicaArgs up -d --build --no-deps vieneu-api-replica
docker compose @replicaArgs ps -a
```

Chờ replica `healthy`. Nếu đang `health: starting`, chờ model sẵn sàng,
không restart liên tục, kiểm tra RAM. Không cần build lại Worker/DB/Redis/MinIO.

## 2. Kiểm tra cấu hình và kích hoạt Caddy/Prometheus replica

Chỉ chạy sau khi API chính và replica healthy.

```powershell
docker compose @replicaArgs run --rm --no-deps --entrypoint caddy caddy-saas validate --config /etc/caddy/Caddyfile --adapter caddyfile
docker compose @replicaArgs run --rm --no-deps --entrypoint /bin/promtool prometheus check config /etc/prometheus/prometheus.yml
docker compose @replicaArgs up -d --no-deps caddy-saas prometheus
python docker/test_saas_replica.py
```

Test tạo key Free riêng, kiểm tra auth dùng chung DB và rate limit Redis
5 RPM mặc định, thu hồi chính key đó và không in bí mật. Test không chạy
song song với các smoke test khác. Nếu Free plan đã đổi, không sửa quota
để ép test PASS; ghi nhận điều kiện test khác. Prometheus `/targets` phải có
2/2 instance API UP và Worker UP. Caddy trả `X-VieNeu-Upstream` trong
response demo để xác nhận hai upstream. Test này chưa đo throughput.

## 3. Failover riêng của replica (khi không có request thực)

```powershell
docker compose @replicaArgs stop vieneu-api-replica
python docker/test_saas_replica.py --failover
docker compose @replicaArgs start vieneu-api-replica
docker compose @replicaArgs ps -a
```

Chờ healthy rồi chạy `python docker/test_saas_replica.py` để xác nhận phục hồi.
Test failover trên đường dẫn demo, không khẳng định failover toàn UI.

## 4. Quay lại cấu hình cũ (không mất dữ liệu)

```powershell
docker compose @replicaArgs stop vieneu-api-replica
$baseArgs = $replicaArgs[0..($replicaArgs.Count - 3)]
docker compose @baseArgs up -d --no-deps caddy-saas prometheus
```

Không dùng `down -v`, `volume prune`, hoặc xoá các volume. Nếu sửa source API,
build lại cả API chính và replica khi đang dùng overlay. Tiếp tục kiểm thử
speech với preset và batch theo hợp đồng HTTP của nhóm trước khi PR.
