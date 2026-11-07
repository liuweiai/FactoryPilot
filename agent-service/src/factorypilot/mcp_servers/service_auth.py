"""Service-only Bearer authentication around the entire MCP HTTP application."""
from __future__ import annotations

import hmac

from starlette.responses import JSONResponse


class ServiceBearerMiddleware:
    def __init__(self, app, *, token: str):
        try:
            encoded = token.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("MCP_SERVICE_TOKEN must contain visible ASCII characters") from exc
        if len(encoded) < 32 or any(value < 33 or value > 126 for value in encoded):
            raise ValueError("MCP_SERVICE_TOKEN must contain at least 32 visible ASCII characters")
        self.app = app
        self._token = encoded

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        supplied = [value for key, value in scope.get("headers", ()) if key.lower() == b"authorization"]
        valid = False
        if len(supplied) == 1:
            parts = supplied[0].split(b" ")
            valid = len(parts) == 2 and parts[0].lower() == b"bearer" and hmac.compare_digest(parts[1], self._token)
        if not valid:
            response = JSONResponse({"detail": "MCP service authentication required"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
