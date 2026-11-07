"""Small bounded, lazy, process-local PyMySQL pool without an extra dependency."""
from __future__ import annotations

import os
import threading
import time


class PoolExhausted(TimeoutError):
    pass


class MySQLPool:
    def __init__(self, factory, size: int = 8, wait_seconds: float = 3):
        self.factory, self.size, self.wait_seconds = factory, size, wait_seconds
        self._reset()

    def _reset(self):
        self.pid = os.getpid()
        self.condition = threading.Condition()
        self.idle = []
        self.created = 0
        self.closed = False

    def acquire(self):
        if self.pid != os.getpid():
            # Never reuse a parent's socket or inherited mutex after prefork.
            inherited = self.idle
            self._reset()
            for connection in inherited:
                connection.close()
        deadline = time.monotonic() + self.wait_seconds
        while True:
            connection = None
            create = False
            with self.condition:
                if self.closed:
                    raise RuntimeError("MySQL pool is closed")
                if self.idle:
                    connection = self.idle.pop()
                elif self.created < self.size:
                    self.created += 1
                    create = True
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise PoolExhausted("MySQL connection capacity is exhausted")
                    self.condition.wait(remaining)
                    continue
            if connection is not None:
                try:
                    connection.ping(reconnect=False)
                except Exception:
                    self.discard(connection)
                    continue
                with self.condition:
                    if not self.closed:
                        return connection
                self.discard(connection)
                raise RuntimeError("MySQL pool is closed")
            if create:
                try:
                    connection = self.factory()
                except Exception:
                    with self.condition:
                        self.created -= 1
                        self.condition.notify()
                    raise
                with self.condition:
                    if not self.closed:
                        return connection
                self.discard(connection)
                raise RuntimeError("MySQL pool is closed")

    def discard(self, connection):
        try:
            connection.close()
        finally:
            with self.condition:
                self.created -= 1
                self.condition.notify()

    def release(self, connection):
        try:
            connection.rollback()
        except Exception:
            self.discard(connection)
            return
        with self.condition:
            if not self.closed:
                self.idle.append(connection)
                self.condition.notify()
                return
        self.discard(connection)

    def close(self):
        with self.condition:
            self.closed = True
            idle, self.idle = self.idle, []
            self.condition.notify_all()
        for connection in idle:
            self.discard(connection)
