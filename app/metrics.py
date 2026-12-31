"""Thread-safe in-memory application metrics and Prometheus exposition."""
from __future__ import annotations

import asyncio
import os
import threading
import time
from collections import Counter

from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_CLIENT_IDS = 1000


def _client_id_label_enabled() -> bool:
    value = os.getenv(
        "VIENEU_METRICS_INCLUDE_CLIENT_ID", "true"
    ).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(
        "VIENEU_METRICS_INCLUDE_CLIENT_ID must be a boolean value"
    )


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _sample(value: int | float) -> str:
    return str(value) if isinstance(value, int) else format(value, ".9g")


class Metrics:
    def __init__(self, include_client_id_label: bool = True) -> None:
        self.include_client_id_label = include_client_id_label
        self._lock = threading.Lock()
        self._client_ids: set[str] = set()
        self._requests: Counter[tuple[str, int, str]] = Counter()
        self._requests_429: Counter[tuple[str, str]] = Counter()
        self._latency: dict[str, list[float | int]] = {}
        self._cpu_queue_depth = 0
        self._batch_jobs_by_status: Counter[str] = Counter({
            status: 0 for status in ("queued", "running", "ready", "error", "cancelled")
        })
        self._webhooks: Counter[str] = Counter({"success": 0, "failure": 0})

    def record_request(
        self, endpoint: str, status_code: int, client_id: str, latency_seconds: float,
    ) -> None:
        with self._lock:
            if client_id not in self._client_ids:
                if len(self._client_ids) >= MAX_CLIENT_IDS:
                    client_id = "other"
                else:
                    self._client_ids.add(client_id)
            self._requests[(endpoint, status_code, client_id)] += 1
            if status_code == 429:
                self._requests_429[(endpoint, client_id)] += 1
            latency = self._latency.setdefault(endpoint, [0.0, 0])
            latency[0] += max(0.0, latency_seconds)
            latency[1] += 1

    def adjust_cpu_queue_depth(self, change: int) -> None:
        with self._lock:
            depth = self._cpu_queue_depth + change
            if depth < 0:
                raise RuntimeError("CPU queue metrics cannot become negative")
            self._cpu_queue_depth = depth

    def record_batch_job_transition(self, previous: str | None, current: str | None) -> None:
        with self._lock:
            if previous is not None:
                if self._batch_jobs_by_status[previous] <= 0:
                    raise RuntimeError(f"No batch jobs tracked in {previous!r} state")
                self._batch_jobs_by_status[previous] -= 1
            if current is not None:
                self._batch_jobs_by_status[current] += 1

    def record_webhook(self, success: bool) -> None:
        with self._lock:
            self._webhooks["success" if success else "failure"] += 1

    def snapshot(self) -> dict:
        with self._lock:
            latency = {
                endpoint: {
                    "average_seconds": total / count if count else 0.0,
                    "total_seconds": total,
                    "count": count,
                }
                for endpoint, (total, count) in self._latency.items()
            }
            return {
                "requests": [
                    {
                        "endpoint": endpoint,
                        "status_code": status_code,
                        "client_id": client_id,
                        "count": count,
                    }
                    for (endpoint, status_code, client_id), count in sorted(self._requests.items())
                ],
                "requests_429": [
                    {"endpoint": endpoint, "client_id": client_id, "count": count}
                    for (endpoint, client_id), count in sorted(self._requests_429.items())
                ],
                "cpu_queue_depth": self._cpu_queue_depth,
                "batch_jobs_by_status": dict(sorted(self._batch_jobs_by_status.items())),
                "webhooks_total": {
                    "success": self._webhooks["success"],
                    "failure": self._webhooks["failure"],
                },
                "latency_by_endpoint": latency,
            }

    def to_prometheus(self) -> str:
        snapshot = self.snapshot()
        lines = [
            "# HELP http_requests_total Total HTTP requests by endpoint, status, and client when enabled.",
            "# TYPE http_requests_total counter",
        ]
        if self.include_client_id_label:
            for item in snapshot["requests"]:
                labels = (
                    f'endpoint="{_escape_label(item["endpoint"])}",'
                    f'status_code="{item["status_code"]}",'
                    f'client_id="{_escape_label(item["client_id"])}"'
                )
                lines.append(f"http_requests_total{{{labels}}} {item['count']}")
        else:
            requests: Counter[tuple[str, int]] = Counter()
            for item in snapshot["requests"]:
                requests[(item["endpoint"], item["status_code"])] += item["count"]
            for (endpoint, status_code), count in sorted(requests.items()):
                labels = (
                    f'endpoint="{_escape_label(endpoint)}",'
                    f'status_code="{status_code}"'
                )
                lines.append(f"http_requests_total{{{labels}}} {count}")

        lines.extend([
            "# HELP http_requests_429_total HTTP 429 responses by endpoint and client when enabled.",
            "# TYPE http_requests_429_total counter",
        ])
        if self.include_client_id_label:
            for item in snapshot["requests_429"]:
                labels = (
                    f'endpoint="{_escape_label(item["endpoint"])}",'
                    f'client_id="{_escape_label(item["client_id"])}"'
                )
                lines.append(f"http_requests_429_total{{{labels}}} {item['count']}")
        else:
            requests_429: Counter[str] = Counter()
            for item in snapshot["requests_429"]:
                requests_429[item["endpoint"]] += item["count"]
            for endpoint, count in sorted(requests_429.items()):
                label = f'endpoint="{_escape_label(endpoint)}"'
                lines.append(f"http_requests_429_total{{{label}}} {count}")

        lines.extend([
            "# HELP http_request_latency_seconds_avg Average request latency by endpoint.",
            "# TYPE http_request_latency_seconds_avg gauge",
            "# HELP http_request_latency_seconds_sum Total request latency by endpoint.",
            "# TYPE http_request_latency_seconds_sum counter",
            "# HELP http_request_latency_seconds_count Requests measured by endpoint.",
            "# TYPE http_request_latency_seconds_count counter",
        ])
        for endpoint, item in sorted(snapshot["latency_by_endpoint"].items()):
            label = f'endpoint="{_escape_label(endpoint)}"'
            lines.append(
                f"http_request_latency_seconds_avg{{{label}}} "
                f"{_sample(item['average_seconds'])}"
            )
            lines.append(
                f"http_request_latency_seconds_sum{{{label}}} "
                f"{_sample(item['total_seconds'])}"
            )
            lines.append(
                f"http_request_latency_seconds_count{{{label}}} {item['count']}"
            )

        lines.extend([
            "# HELP cpu_queue_depth Number of CPU requests admitted and not yet released.",
            "# TYPE cpu_queue_depth gauge",
            f"cpu_queue_depth {_sample(snapshot['cpu_queue_depth'])}",
            "# HELP batch_jobs_by_status Batch jobs currently in each state.",
            "# TYPE batch_jobs_by_status gauge",
        ])
        for status, count in snapshot["batch_jobs_by_status"].items():
            lines.append(
                f'batch_jobs_by_status{{status="{_escape_label(status)}"}} {_sample(count)}'
            )

        lines.extend([
            "# HELP webhooks_total Batch webhook deliveries by outcome.",
            "# TYPE webhooks_total counter",
            f'webhooks_total{{outcome="success"}} {snapshot["webhooks_total"]["success"]}',
            f'webhooks_total{{outcome="failure"}} {snapshot["webhooks_total"]["failure"]}',
        ])
        return "\n".join(lines) + "\n"


METRICS = Metrics(include_client_id_label=_client_id_label_enabled())


class MetricsMiddleware:
    """Record each HTTP response, including responses generated by middleware."""

    def __init__(self, app: ASGIApp, metrics: Metrics = METRICS) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        root_path = scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(root_path + "/"):
            path = path[len(root_path):]
        if path == "/api/metrics":
            await self.app(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        started = time.perf_counter()
        status = 500
        complete = False

        async def record_response(message: Message) -> None:
            nonlocal status, complete
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
            if message["type"] in {"http.response.body", "http.response.pathsend"}:
                complete = not message.get("more_body", False)

        try:
            await self.app(scope, receive, record_response)
            if not complete:
                status = 499
        except (asyncio.CancelledError, ClientDisconnect):
            status = 499
            raise
        except Exception:
            status = 500
            raise
        finally:
            endpoint = getattr(scope.get("route"), "path", path)
            self.metrics.record_request(
                endpoint,
                status,
                state.get("client_id", "anonymous"),
                time.perf_counter() - started,
            )
