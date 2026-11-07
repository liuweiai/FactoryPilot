from __future__ import annotations

import os
import logging
from typing import Any

from mcp.server.transport_security import TransportSecuritySettings

from ..config import get_settings
from ..database import Database
from ..mysql_database import create_database as create_configured_database
from .service_auth import ServiceBearerMiddleware


def create_database() -> Database:
    settings = get_settings()
    settings.ensure_directories()
    database = create_configured_database(settings)
    database.initialize()
    return database


def build_http_app(server: Any, settings=None):
    settings = settings or get_settings()
    app = server.streamable_http_app(
        host=os.getenv("MCP_HOST", "127.0.0.1"), stateless_http=True, json_response=True,
        max_request_body_size=65_536,
        transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=os.getenv("MCP_DNS_PROTECTION", "true").lower()
                == "true",
                allowed_hosts=[
                    value.strip()
                    for value in os.getenv(
                        "MCP_ALLOWED_HOSTS", "localhost:*,127.0.0.1:*,[::1]:*"
                    ).split(",")
                    if value.strip()
                ],
        ),
    )
    if settings.mcp_require_auth:
        token = settings.mcp_service_token.get_secret_value() if settings.mcp_service_token else ""
        # Validate at construction, rather than waiting until a production request.
        ServiceBearerMiddleware(app, token=token)
        app.add_middleware(ServiceBearerMiddleware, token=token)
    elif settings.app_env == "production":
        raise ValueError("MCP HTTP service authentication cannot be disabled in production")
    else:
        logging.getLogger(__name__).warning("MCP HTTP authentication is explicitly disabled for a local development application")
    return app


def run_server(server: Any) -> None:
    transport = os.getenv("MCP_TRANSPORT", "stdio")
    if transport == "streamable-http":
        import uvicorn
        uvicorn.run(build_http_app(server), host=os.getenv("MCP_HOST", "127.0.0.1"),
                    port=int(os.getenv("MCP_PORT", "8000")))
    else:
        logging.getLogger(__name__).info("MCP stdio uses the local parent-process trust boundary; no network authentication is involved")
        server.run(transport="stdio")
