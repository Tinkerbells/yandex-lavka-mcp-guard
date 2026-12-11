"""Transport for the guard: stdio, or streamable HTTP behind a static bearer.

The MCP container is on the stack network only, but it still needs a credential:
OpenBot's MCP panel keeps headers per server, and a bare port on a shared docker
network is reachable by every container there.
"""

from __future__ import annotations

import hmac
import os

import uvicorn

from .guard import mcp


def _bearer_ok(header: bytes | None, token: str) -> bool:
    if not header:
        return False
    prefix = b"bearer "
    if header.lower()[: len(prefix)] != prefix:
        return False
    return hmac.compare_digest(header[len(prefix) :].strip(), token.encode())


class BearerAuth:
    """ASGI check in front of FastMCP's streamable HTTP app."""

    def __init__(self, app, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("path") == "/healthz":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})
            return
        headers = dict(scope.get("headers") or [])
        if not _bearer_ok(headers.get(b"authorization"), self.token):
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": b'{"error":"missing or wrong bearer token"}',
                }
            )
            return
        await self.app(scope, receive, send)


def main() -> None:
    transport = os.environ.get("LAVKA_MCP_TRANSPORT", "streamable-http")
    if transport == "stdio":
        mcp.run(transport="stdio")
        return
    token = os.environ.get("LAVKA_MCP_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "Refusing to start: LAVKA_MCP_TOKEN is not set and this endpoint spends "
            "real money. Set it, or run with LAVKA_MCP_TRANSPORT=stdio."
        )
    app = BearerAuth(mcp.streamable_http_app(), token)
    uvicorn.run(
        app,
        host=os.environ.get("LAVKA_MCP_HOST", "0.0.0.0"),
        port=int(os.environ.get("LAVKA_MCP_PORT", "8000")),
        log_level=os.environ.get("LAVKA_MCP_LOG_LEVEL", "info"),
    )
