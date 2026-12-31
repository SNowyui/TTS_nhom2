"""Verify real API metrics, Prometheus and the provisioned Grafana dashboard."""
from pathlib import Path
import os
import base64
import json
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env.saas"


def load_env():
    result = {}
    for line in ENV.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    for name in ("SAAS_PROMETHEUS_PORT", "SAAS_GRAFANA_PORT", "GRAFANA_ADMIN_PASSWORD"):
        if name in os.environ:
            result[name] = os.environ[name]
    return result


def http_json(url, auth=None):
    # Never use a configured external HTTP proxy for these local checks.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url)
    if auth is not None:
        req.add_header("Authorization", "Basic " + auth)
    with opener.open(req, timeout=5) as response:
        return json.load(response)


def require(label, check):
    last = None
    for _ in range(30):
        try:
            if check():
                print("[PASS] " + label, flush=True)
                return
            last = "unexpected response"
        except Exception as exc:
            last = type(exc).__name__
        time.sleep(2)
    raise SystemExit("[FAIL] " + label + ": " + str(last))


def main():
    env = load_env()
    prom = "http://127.0.0.1:" + env.get("SAAS_PROMETHEUS_PORT", "19090")
    grafana = "http://127.0.0.1:" + env.get("SAAS_GRAFANA_PORT", "13000")
    password = env.get("GRAFANA_ADMIN_PASSWORD")
    if not password:
        raise SystemExit("Run python docker/init_saas_monitoring_env.py first.")
    auth = base64.b64encode(("admin:" + password).encode()).decode()
    def samples(expression):
        url = prom + "/api/v1/query?" + urllib.parse.urlencode({"query": expression})
        data = http_json(url)
        if data.get("status") != "success":
            return []
        return data.get("data", {}).get("result", [])

    require("Prometheus self-scrape up=1", lambda: any(
        sample["value"][1] == "1" for sample in samples('up{job="prometheus"}')))
    require("Authenticated VieNeu API scrape up=1", lambda: any(
        sample["value"][1] == "1" for sample in samples('up{job="vieneu-api"}')))
    require("VieNeu CPU queue metric is present", lambda: bool(samples(
        'cpu_queue_depth{job="vieneu-api"}')))
    require("VieNeu request metric is present", lambda: bool(samples(
        'http_requests_total{job="vieneu-api"}')))
    require("VieNeu webhook metric is present", lambda: bool(samples(
        'webhooks_total{job="vieneu-api"}')))
    require("VieNeu Worker scrape up=1", lambda: any(
        sample["value"][1] == "1" for sample in samples('up{job="vieneu-worker"}')))
    require("Worker PostgreSQL Batch statuses are present", lambda: len(samples(
        'batch_jobs_by_status{job="vieneu-worker"}')) == 5)
    require("Worker Batch queue depth is present", lambda: bool(samples(
        'batch_queue_depth{job="vieneu-worker"}')))
    require("Worker webhook metrics are present", lambda: bool(samples(
        'webhooks_total{job="vieneu-worker"}')))
    require("Grafana database health", lambda: http_json(grafana + "/api/health").get("database") == "ok")
    require("Grafana Prometheus datasource", lambda: http_json(
        grafana + "/api/datasources/uid/vieneu-prometheus/health", auth
    ).get("status", "").upper() == "OK")
    def updated_dashboard():
        dashboard = http_json(grafana + "/api/dashboards/uid/vieneu-monitoring", auth).get("dashboard", {})
        expressions = {target.get("expr") for panel in dashboard.get("panels", [])
                       for target in panel.get("targets", [])}
        return dashboard.get("uid") == "vieneu-monitoring" and {
            'up{job="vieneu-api"}', 'up{job="vieneu-worker"}',
            'batch_queue_depth{job="vieneu-worker"}',
        }.issubset(expressions)
    require("Grafana API + Worker monitoring dashboard provisioned", updated_dashboard)
    print("[PASS] Monitoring smoke tests completed.")


if __name__ == "__main__":
    main()
