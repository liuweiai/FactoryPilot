"""Utilities for isolated verification processes and synthetic HTTP traffic."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]


def isolated_environment(**overrides):
    # JFR can include initial environment events. Keep user credentials out of
    # verification JVMs; every required fixture credential is supplied explicitly.
    blocked = ("SECRET", "PASSWORD", "TOKEN", "API_KEY", "ACCESS_KEY", "CREDENTIAL")
    environment = {key: value for key, value in os.environ.items()
                   if not any(part in key.upper() for part in blocked)
                   and key.upper() not in {"JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"}}
    environment.update(overrides)
    return environment


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def eventually(callback, timeout=60):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            result = callback()
            if result:
                return result
        except (OSError, AssertionError, URLError) as error:
            last = error
        time.sleep(.2)
    raise AssertionError(f"Condition timed out: {last}")


def token(subject: str, secret: str, supervisor=True) -> str:
    def encode(value):
        return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).rstrip(b"=").decode()
    now = int(time.time())
    message = encode({"alg": "HS256", "typ": "JWT"}) + "." + encode({
        "sub": subject, "iss": "factorypilot-gateway", "iat": now, "exp": now + 3600,
        "roles": ["OPERATOR", "SUPERVISOR"] if supervisor else ["OPERATOR"],
    })
    signature = base64.urlsafe_b64encode(hmac.new(secret.encode(), message.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    return message + "." + signature


def http_json(base, path, *, method="GET", body=None, bearer=None, key=None, timeout=15):
    headers = {"Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    if key:
        headers["Idempotency-Key"] = key
    request = Request(base + path, headers=headers, method=method,
                      data=None if body is None else json.dumps(body).encode())
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            status, content = response.status, response.read()
    except HTTPError as error:
        status, content = error.code, error.read()
    return status, json.loads(content) if content else None


class ProcessGroup:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.processes = []
        self.handles = []

    def start(self, name, command, *, env=None, cwd=None):
        handle = (self.directory / (name + ".log")).open("ab")
        self.handles.append(handle)
        process = subprocess.Popen(command, env=env, cwd=cwd or self.directory,
                                   stdout=handle, stderr=handle,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.processes.append(process)
        return process

    @staticmethod
    def stop(process, *, force=False):
        if process.poll() is None:
            process.kill() if force else process.terminate()
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def close(self):
        for process in reversed(self.processes):
            self.stop(process)
        for handle in self.handles:
            handle.close()


class IsolatedMysql:
    """Never connects to or changes the user's existing database server."""
    def __init__(self, directory: Path, mysql_home: Path, group: ProcessGroup):
        self.directory, self.home, self.group = directory, mysql_home, group
        self.port = available_port()
        self.password = secrets.token_hex(20)
        self.user = "fp_benchmark"
        self.schema = "fp_benchmark"

    def start(self):
        import pymysql
        executable = self.home / "bin" / ("mysqld.exe" if os.name == "nt" else "mysqld")
        if not executable.is_file():
            raise FileNotFoundError(executable)
        datadir = self.directory / "mysql-data"
        with (self.directory / "mysql-initialize.log").open("wb") as handle:
            subprocess.run([str(executable), "--no-defaults", "--initialize-insecure", "--console",
                            "--basedir=" + str(self.home), "--datadir=" + str(datadir)],
                           stdout=handle, stderr=handle, check=True, timeout=90,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.process = self.group.start("mysql", [str(executable), "--no-defaults", "--console",
            "--basedir=" + str(self.home), "--datadir=" + str(datadir), "--bind-address=127.0.0.1",
            "--port=" + str(self.port), "--mysqlx=0", "--skip-log-bin",
            "--innodb-buffer-pool-size=128M", "--max-connections=64",
            "--pid-file=" + str(self.directory / "mysql.pid")])
        def ready():
            if self.process.poll() is not None:
                raise RuntimeError("Isolated MySQL stopped; inspect mysql.log")
            try:
                return pymysql.connect(host="127.0.0.1", port=self.port, user="root", password="",
                                       autocommit=True, connect_timeout=1)
            except pymysql.MySQLError:
                return None
        connection = eventually(ready, timeout=45)
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT VERSION()")
                self.version = cursor.fetchone()[0]
                cursor.execute(f"CREATE DATABASE {self.schema} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
                cursor.execute("CREATE USER 'fp_benchmark'@'127.0.0.1' IDENTIFIED BY %s", (self.password,))
                cursor.execute(f"GRANT ALL PRIVILEGES ON {self.schema}.* TO 'fp_benchmark'@'127.0.0.1'")
        return self

    def connect(self):
        import pymysql
        return pymysql.connect(host="127.0.0.1", port=self.port, user=self.user, password=self.password,
                               database=self.schema, charset="utf8mb4", autocommit=False,
                               connect_timeout=3, read_timeout=60, write_timeout=60)

    def core_environment(self):
        return dict(CORE_DATABASE_URL=f"jdbc:mysql://127.0.0.1:{self.port}/{self.schema}?useUnicode=true&characterEncoding=UTF-8&serverTimezone=UTC&allowPublicKeyRetrieval=true&useSSL=false",
                    CORE_DATABASE_USER=self.user, CORE_DATABASE_PASSWORD=self.password)
