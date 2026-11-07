"""Bound synchronous repository work without blocking the ASGI event loop."""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor


class ReadCapacityExceeded(RuntimeError):
    pass


class AsyncReadPool:
    def __init__(self, workers: int = 4, pending: int = 16, streams: int = 100):
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sse-db")
        self.capacity = threading.BoundedSemaphore(workers + pending)
        self.streams = threading.BoundedSemaphore(streams)
        self.closed = False

    async def call(self, callback, *args):
        if self.closed or not self.capacity.acquire(blocking=False):
            raise ReadCapacityExceeded("SSE database read capacity is exhausted")
        try:
            future = self.executor.submit(callback, *args)
        except Exception:
            self.capacity.release()
            raise
        # Cancellation must not release capacity while the underlying blocking
        # query is still running; completion owns the release exactly once.
        future.add_done_callback(lambda _: self.capacity.release())
        return await asyncio.wrap_future(future)

    def close(self):
        self.closed = True
        self.executor.shutdown(wait=True, cancel_futures=True)
