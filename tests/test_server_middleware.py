import asyncio
import unittest

from starlette.middleware.cors import CORSMiddleware

from app.backend import Backend
from app.server import CpuQueueLimiter, ServerMiddleware, State


async def invoke_asgi(app, method="GET", path="/api/status", headers=None):
    messages = []
    request_headers = [
        (name.lower().encode("ascii"), value.encode("latin-1"))
        for name, value in (headers or {}).items()
    ]

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": request_headers,
        "client": ("test", 1234),
        "server": ("test", 80),
    }
    await app(scope, receive, send)
    start = next(message for message in messages if message["type"] == "http.response.start")
    body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    return start["status"], dict(start["headers"]), body


def middleware_app(
    inner, *, api_key="secret", queue_size=4, server_mode=True, device="cpu"
):
    state = State()
    engine = "pytorch" if device == "cuda" else "onnx"
    state.backend = Backend(engine, device, "fp32", "test")
    return ServerMiddleware(
        inner,
        api_key=api_key,
        server_mode=server_mode,
        queue_limiter=CpuQueueLimiter(queue_size),
        state=state,
    )


class ServerMiddlewareTests(unittest.TestCase):
    def test_api_key_is_required_only_for_protected_server_api_routes(self):
        calls = []

        async def inner(scope, _receive, send):
            calls.append(scope["path"])
            await _receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        app = middleware_app(inner)

        async def scenario():
            missing = await invoke_asgi(app)
            invalid = await invoke_asgi(app, headers={"X-API-Key": "wrong"})
            valid = await invoke_asgi(app, headers={"X-API-Key": "secret"})
            health = await invoke_asgi(app, path="/api/health")
            return missing, invalid, valid, health

        missing, invalid, valid, health = asyncio.run(scenario())
        self.assertEqual(missing[0], 401)
        self.assertEqual(invalid[0], 401)
        self.assertEqual(missing[1][b"www-authenticate"], b"ApiKey")
        self.assertEqual(valid[0], 200)
        self.assertEqual(health[0], 200)
        self.assertEqual(calls, ["/api/status", "/api/health"])

    def test_api_key_is_disabled_outside_server_mode(self):
        async def inner(_scope, _receive, send):
            self.assertEqual(_scope["type"], "http")
            await _receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        app = middleware_app(inner, server_mode=False)
        self.assertEqual(asyncio.run(invoke_asgi(app))[0], 200)

    def test_api_key_can_be_disabled_in_server_mode(self):
        async def inner(_scope, _receive, send):
            self.assertEqual(_scope["type"], "http")
            await _receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        app = middleware_app(inner, api_key="")
        self.assertEqual(asyncio.run(invoke_asgi(app))[0], 200)

    def test_cors_preflight_passes_without_api_key(self):
        async def inner(_scope, _receive, send):
            self.assertEqual(_scope["type"], "http")
            await _receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        protected = middleware_app(inner)
        app = CORSMiddleware(
            protected,
            allow_origins=["https://client.example"],
            allow_methods=["POST"],
            allow_headers=["X-API-Key", "Content-Type"],
        )
        status, headers, _ = asyncio.run(invoke_asgi(
            app,
            method="OPTIONS",
            path="/api/speech",
            headers={
                "Origin": "https://client.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "x-api-key",
            },
        ))
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"access-control-allow-origin"], b"https://client.example")

    def test_full_cpu_queue_returns_429_and_releases_after_stream_finishes(self):
        async def scenario():
            started = asyncio.Event()
            finish_response = asyncio.Event()

            async def inner(_scope, _receive, send):
                self.assertEqual(_scope["type"], "http")
                await _receive()
                await send({"type": "http.response.start", "status": 200, "headers": []})
                started.set()
                await finish_response.wait()
                await send({"type": "http.response.body", "body": b"done"})

            app = middleware_app(inner, queue_size=0)
            first_request = asyncio.create_task(invoke_asgi(
                app, method="POST", path="/api/speech", headers={"X-API-Key": "secret"}
            ))
            await asyncio.wait_for(started.wait(), timeout=1)

            rejected = await invoke_asgi(
                app, method="POST", path="/api/voices", headers={"X-API-Key": "secret"}
            )
            finish_response.set()
            completed = await first_request
            accepted_after_release = await invoke_asgi(
                app, method="POST", path="/api/speech", headers={"X-API-Key": "secret"}
            )
            return rejected, completed, accepted_after_release

        rejected, completed, accepted_after_release = asyncio.run(scenario())
        self.assertEqual(rejected[0], 429)
        self.assertEqual(rejected[1][b"retry-after"], b"1")
        self.assertEqual(completed[0], 200)
        self.assertEqual(accepted_after_release[0], 200)

    def test_gpu_requests_bypass_cpu_queue_limit(self):
        async def inner(_scope, _receive, send):
            self.assertEqual(_scope["type"], "http")
            await _receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        app = middleware_app(inner, queue_size=0, device="cuda")
        occupying_lease = app.queue_limiter.try_acquire()
        self.assertIsNotNone(occupying_lease)
        try:
            response = asyncio.run(invoke_asgi(
                app, method="POST", path="/api/speech", headers={"X-API-Key": "secret"}
            ))
        finally:
            occupying_lease.release()
        self.assertEqual(response[0], 200)


if __name__ == "__main__":
    unittest.main()
