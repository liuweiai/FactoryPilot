from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from redis import Redis
from redis.client import PubSub
from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.retry import Retry as AsyncRetry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from .config import Settings


RELEASE_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""


@dataclass(frozen=True)
class RunLease:
    key: str
    owner: str


class RedisEventSubscription:
    def __init__(self, pubsub: PubSub):
        self._pubsub = pubsub

    def wait(self, timeout_seconds: float = 0.5) -> bool:
        message = self._pubsub.get_message(
            ignore_subscribe_messages=True, timeout=timeout_seconds
        )
        return bool(message)

    def close(self) -> None:
        self._pubsub.close()


class RedisCoordinator:
    """Optional, bounded Redis wakeups for durable SQL events.

    Execution ownership is enforced by SQL leases. The legacy lock helpers are
    retained for compatibility; run execution does not use them. Notification
    failures must never turn a committed SQL operation into an API failure.
    """

    def __init__(self, settings: Settings):
        self.enabled = settings.redis_enabled
        self.fail_open = settings.redis_fail_open
        self.key_prefix = settings.redis_key_prefix.rstrip(":")
        self.lock_ttl_seconds = settings.redis_lock_ttl_seconds
        self._client: Redis | None = None
        self._async_client = None
        self._closed = False
        self._healthy = False
        self._sync_lock = threading.Lock()
        self._next_sync_attempt = 0.0
        self._next_async_attempt = 0.0
        self._async_connecting = False
        self.notification_failures = 0
        self.redis_url = settings.redis_url
        self.retry_interval = settings.redis_retry_interval_seconds
        self.connect_timeout = settings.redis_connect_timeout_seconds
        self.socket_timeout = settings.redis_socket_timeout_seconds
        self.async_connection_limit = settings.sse_max_connections + 4
        if self.enabled:
            # Keep the pool after a startup outage: redis-py reconnects its
            # sockets on later operations. A cooldown bounds repeated attempts.
            self._client = Redis.from_url(
                settings.redis_url,
                decode_responses=True,
                max_connections=settings.redis_max_connections,
                socket_connect_timeout=self.connect_timeout,
                socket_timeout=self.socket_timeout,
                health_check_interval=30,
                retry=Retry(NoBackoff(), 0),
            )
            self.ping()

    @property
    def available(self) -> bool:
        return self._healthy and not self._closed

    def _attempt(self, operation):
        if not self._client or self._closed or time.monotonic() < self._next_sync_attempt:
            return None
        # Wakeups can be coalesced: SQL replay remains authoritative. Do not
        # queue a thread behind another failed notification attempt.
        if not self._sync_lock.acquire(blocking=False):
            return None
        try:
            if self._closed or time.monotonic() < self._next_sync_attempt:
                return None
            result = operation()
            self._healthy = True
            return result
        except (RedisError, OSError):
            self._healthy = False
            self._next_sync_attempt = time.monotonic() + self.retry_interval
            self.notification_failures += 1
            logging.getLogger(__name__).warning("Redis notification unavailable; SQL replay remains available")
            return None
        finally:
            self._sync_lock.release()

    def ping(self) -> bool:
        return bool(self._attempt(lambda: self._client.ping()))

    def acquire_run_lock(self, run_id: str) -> RunLease | None:
        if not self._client:
            return None
        owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex}"
        key = f"{self.key_prefix}:lock:run:{run_id}"
        acquired = self._client.set(key, owner, nx=True, ex=self.lock_ttl_seconds)
        return RunLease(key=key, owner=owner) if acquired else None

    def release_run_lock(self, lease: RunLease | None) -> None:
        if not self._client or not lease:
            return
        self._client.eval(RELEASE_LOCK_SCRIPT, 1, lease.key, lease.owner)

    def publish_run_signal(self, payload: dict[str, Any]) -> None:
        if not self._client:
            return
        run_id = str(payload.get("run_id", ""))
        if not run_id:
            return
        # Consumers reread SQL by cursor. Do not duplicate full business data in
        # Pub/Sub or retain the unused last-event JSON key.
        encoded = json.dumps({"run_id": run_id}, ensure_ascii=False)
        self._attempt(lambda: self._client.publish(f"{self.key_prefix}:events:{run_id}", encoded))

    def subscribe(self, run_id: str) -> RedisEventSubscription | None:
        if not self._client or self._closed:
            return None
        pubsub = None
        try:
            pubsub = self._client.pubsub(ignore_subscribe_messages=True)
            pubsub.subscribe(f"{self.key_prefix}:events:{run_id}")
            return RedisEventSubscription(pubsub)
        except (RedisError, OSError):
            if pubsub is not None:
                with suppress(RedisError, OSError):
                    pubsub.close()
            return None

    def close(self) -> None:
        self._closed = True
        if self._client:
            self._client.close()

    async def subscribe_async(self, run_id: str):
        if not self.enabled or self._closed or self._async_connecting or time.monotonic() < self._next_async_attempt:
            return None
        if self._async_client is None:
            self._async_client = AsyncRedis.from_url(
                self.redis_url, decode_responses=True, max_connections=self.async_connection_limit,
                socket_connect_timeout=self.connect_timeout, socket_timeout=self.socket_timeout,
                retry=AsyncRetry(NoBackoff(), 0),
            )
        pubsub = self._async_client.pubsub(ignore_subscribe_messages=True)
        self._async_connecting = True
        try:
            await pubsub.subscribe(f"{self.key_prefix}:events:{run_id}")
            return pubsub
        except (RedisError, OSError):
            self.subscription_failed()
            with suppress(RedisError, OSError):
                await pubsub.aclose()
            return None
        except BaseException:
            with suppress(RedisError, OSError):
                await pubsub.aclose()
            raise
        finally:
            self._async_connecting = False

    def subscription_failed(self):
        self._next_async_attempt = time.monotonic() + self.retry_interval

    async def aclose(self):
        self._closed = True
        if self._async_client is not None:
            await self._async_client.aclose()
