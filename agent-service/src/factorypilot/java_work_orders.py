"""Bounded, fail-closed adapter to the Java system of record for work orders."""
from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class JavaWorkOrderError(RuntimeError):
    """The Java write/read did not produce a verifiable successful response."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A service redirect must never forward the internal authentication secret.
        return None


class JavaWorkOrderClient:
    MAX_RESPONSE_BYTES = 1_048_576

    def __init__(self, base_url: str, secret: str, timeout_seconds: float = 5):
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("MES_CORE_URL must be an HTTP(S) service URL without credentials")
        if not secret:
            raise ValueError("CORE_SHARED_SECRET is required for Java work orders")
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.timeout_seconds = timeout_seconds
        # Internal service calls must not leak the shared secret to environment proxies.
        self.opener = build_opener(ProxyHandler({}), _NoRedirect())

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = Request(self.base_url + path, data=data, method=method, headers={
            "Content-Type": "application/json", "Accept": "application/json", "X-Core-Secret": self.secret,
        })
        try:
            with self.opener.open(request, timeout=self.timeout_seconds) as response:
                content = response.read(self.MAX_RESPONSE_BYTES + 1)
                if len(content) > self.MAX_RESPONSE_BYTES:
                    raise JavaWorkOrderError("Java work-order response exceeded the size limit")
                return json.loads(content)
        except HTTPError as exc:
            # Do not surface authorization headers, URLs containing secrets, or arbitrary error bodies.
            raise JavaWorkOrderError(f"Java work-order service rejected the operation (HTTP {exc.code})") from None
        except (URLError, TimeoutError, OSError) as exc:
            raise JavaWorkOrderError("Java work-order service is unavailable; no local fallback was performed") from exc
        except (ValueError, TypeError) as exc:
            raise JavaWorkOrderError("Java work-order service returned invalid JSON") from exc

    @staticmethod
    def _order(value: Any, run_id: str, device_id: str) -> dict[str, Any]:
        if (not isinstance(value, dict) or not value.get("id") or not value.get("status")
                or value.get("runId") != run_id or value.get("deviceId") != device_id):
            raise JavaWorkOrderError("Java work-order response did not match the run and device")
        return value

    def create(self, run_id: str, device_id: str, line_id: str, priority: str,
               title: str, description: str, execution: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {
            "runId": run_id, "deviceId": device_id, "lineId": line_id,
            "priority": priority, "title": title, "description": description,
        }
        if execution is not None:
            payload["execution"] = execution
        result = self._request("POST", "/internal/work-orders", payload)
        order = self._order(result, run_id, device_id)
        if order.get("lineId") != line_id:
            raise JavaWorkOrderError("Java work-order response did not match the production line")
        return order

    def get_for_run(self, run_id: str, device_id: str) -> dict[str, Any] | None:
        result = self._request("GET", "/internal/work-orders?" + urlencode({"runId": run_id}))
        items = result.get("items") if isinstance(result, dict) else result
        if not isinstance(items, list):
            raise JavaWorkOrderError("Java work-order service returned an invalid list")
        for item in items:
            if isinstance(item, dict) and item.get("deviceId") == device_id:
                return self._order(item, run_id, device_id)
        return None


def create_work_order_client(settings: Any) -> JavaWorkOrderClient | None:
    if settings.work_order_backend != "java":
        return None
    return JavaWorkOrderClient(settings.mes_core_url, settings.core_shared_secret.get_secret_value(),
                               settings.mes_core_timeout_seconds)
