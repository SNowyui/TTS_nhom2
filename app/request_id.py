"""Correlate server API responses with their request log and usage event."""
import logging
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


log = logging.getLogger("uvicorn.error.vieneu.requests")


class RequestIDMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "").removeprefix(scope.get("root_path", "").rstrip("/"))
        if scope["type"] != "http" or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_response(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
                # Use only the route template. Raw URLs may contain user data.
                route = getattr(scope.get("route"), "path", "<unmatched>")
                log.info("request_id=%s method=%s route=%s status=%d",
                         request_id, scope["method"], route, message["status"])
            await send(message)

        await self.app(scope, receive, send_response)
