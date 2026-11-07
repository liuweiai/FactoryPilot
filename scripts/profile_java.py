"""Measure isolated gateway mixed load and retain JFR/GC evidence before/after.

Use a separately built baseline checkout via --baseline-root. The default workload
is synthetic and deterministic; it does not call a model or external service.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import ctypes
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import shutil
import threading
import time
import uuid
import re

from verification_runtime import ROOT, ProcessGroup, available_port, eventually, http_json, token, isolated_environment


def pin_processors(process, count=2):
    if os.name != "nt":
        allowed = sorted(os.sched_getaffinity(process.pid))[:count]
        os.sched_setaffinity(process.pid, allowed)
        return {"applied": True, "processors": allowed}
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
    kernel.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    current, system = ctypes.c_size_t(), ctypes.c_size_t()
    if not kernel.GetProcessAffinityMask(int(process._handle), ctypes.byref(current), ctypes.byref(system)):
        return {"applied": False, "winerror": ctypes.get_last_error()}
    allowed = [index for index in range(ctypes.sizeof(ctypes.c_size_t) * 8) if current.value & (1 << index)][:count]
    mask = sum(1 << index for index in allowed)
    success = bool(kernel.SetProcessAffinityMask(int(process._handle), mask))
    return {"applied": success, "processors": allowed, "winerror": None if success else ctypes.get_last_error()}


def summarize(samples):
    if not samples:
        return {"count": 0}
    samples = sorted(samples)
    return {"count": len(samples), "p50_ms": round(statistics.median(samples), 3),
            "p95_ms": round(samples[int((len(samples) - 1) * .95)], 3),
            "p99_ms": round(samples[int((len(samples) - 1) * .99)], 3), "max_ms": round(samples[-1], 3)}


def process_memory(process):
    if os.name != "nt":
        status = Path(f"/proc/{process.pid}/status").read_text()
        return {key: int(re.search(rf"^{key}:\s+(\d+)", status, re.MULTILINE).group(1))
                for key in ("VmRSS", "VmHWM")}
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    library = ctypes.WinDLL("psapi", use_last_error=True)
    library.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    if not library.GetProcessMemoryInfo(int(process._handle), ctypes.byref(counters), counters.cb):
        return {"available": False, "winerror": ctypes.get_last_error()}
    return {"rss_kib": counters.WorkingSetSize // 1024, "peak_rss_kib": counters.PeakWorkingSetSize // 1024}


def capture_jfr(java_home, process, directory):
    suffix = ".exe" if os.name == "nt" else ""
    jcmd, jfr = java_home / "bin" / ("jcmd" + suffix), java_home / "bin" / ("jfr" + suffix)
    recording = directory / "gateway.jfr"
    diagnostics = {}
    for label, arguments in (
        ("heap", ["GC.heap_info"]), ("threads", ["Thread.print", "-l"]),
        ("native-memory", ["VM.native_memory", "summary"]),
        ("jfr-dump", ["JFR.dump", "name=optimization", "filename=" + str(recording)]),
    ):
        completed = subprocess.run([str(jcmd), str(process.pid), *arguments], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=30)
        (directory / (label + ".txt")).write_text(completed.stdout + completed.stderr, encoding="utf-8")
        diagnostics[label] = completed.returncode == 0
    if not recording.is_file():
        return {"available": False, "diagnostics": diagnostics}
    summary = subprocess.run([str(jfr), "summary", str(recording)], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", check=True, timeout=30)
    (directory / "jfr-summary.txt").write_text(summary.stdout, encoding="utf-8")
    printed = subprocess.run([str(jfr), "print", "--json", "--events", "jdk.ExecutionSample,jdk.GarbageCollection", str(recording)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=30)
    data = json.loads(printed.stdout)
    threads, methods = Counter(), Counter()
    pauses = []
    for event in data.get("recording", {}).get("events", []):
        if event.get("type") == "jdk.GarbageCollection":
            duration = event.get("values", {}).get("sumOfPauses", "PT0S")
            match = re.fullmatch(r"PT([0-9.]+)S", str(duration))
            if match:
                pauses.append(float(match.group(1)) * 1000)
        if event.get("type") != "jdk.ExecutionSample":
            continue
        values = event.get("values", {})
        frames = (values.get("stackTrace") or {}).get("frames", [])
        names = [str(frame.get("method", {}).get("type", {}).get("name", "")) + "." + str(frame.get("method", {}).get("name", "")) for frame in frames]
        if any("BCrypt" in name for name in names):
            threads[(values.get("sampledThread") or {}).get("javaName", "unknown")] += 1
        if names:
            methods[names[0]] += 1
    return {"available": True, "diagnostics": diagnostics,
            "bcrypt_execution_samples_by_thread": dict(threads), "top_sampled_methods": methods.most_common(10),
            "garbage_collections": len(pauses), "gc_total_pause_ms": round(sum(pauses), 3),
            "gc_largest_collection_pause_sum_ms": round(max(pauses, default=0), 3),
            "note": "Sample counts identify sampled stacks, not exact CPU percentages or allocations."}


def run_phase(name, project, args, directory):
    directory.mkdir(parents=True, exist_ok=True)
    group = ProcessGroup(directory)
    suffix = ".exe" if os.name == "nt" else ""
    java, jcmd = args.java_home / "bin" / ("java" + suffix), args.java_home / "bin" / ("jcmd" + suffix)
    core_port, gateway_port = available_port(), available_port()
    secret = "isolated-fixed-resource-java-profile-secret-2026"
    core_source, gateway_source = project / "mes-core/target/mes-core-0.2.0.jar", project / "mes-gateway/target/mes-gateway-0.1.0.jar"
    core_jar, gateway_jar = directory / "core.jar", directory / "gateway.jar"
    shutil.copyfile(core_source, core_jar)
    shutil.copyfile(gateway_source, gateway_jar)
    common = [str(java), "-XX:ActiveProcessorCount=2", "-Xms128m", "-Xmx256m", "-XX:NativeMemoryTracking=summary"]
    environment = isolated_environment(CORE_PORT=str(core_port), SERVER_PORT=str(core_port),
        CORE_DATABASE_URL="jdbc:h2:mem:profile;MODE=MySQL;DB_CLOSE_DELAY=-1", CORE_DATABASE_USER="sa",
        CORE_DATABASE_PASSWORD="", CORE_OUTBOX_ENABLED="false", JWT_SECRET=secret,
        MES_CORE_URL=f"http://127.0.0.1:{core_port}", SPRING_PROFILES_ACTIVE="")
    report = {"phase": name, "core_jar_sha256": hashlib.sha256(core_jar.read_bytes()).hexdigest(),
              "gateway_jar_sha256": hashlib.sha256(gateway_jar.read_bytes()).hexdigest()}
    try:
        core = group.start("core", common + ["-Xlog:gc*,safepoint:file=gc-core.log:time,uptime,level,tags", "-jar", str(core_jar)], env=environment)
        gateway = group.start("gateway", common + ["-Dreactor.netty.ioWorkerCount=2", "-Xlog:gc*,safepoint:file=gc-gateway.log:time,uptime,level,tags",
            "-jar", str(gateway_jar), "--factorypilot.auth.workers=2", "--factorypilot.auth.queue-capacity=8",
            "--factorypilot.auth.rate-limit-capacity=100000"], env=dict(environment, SERVER_PORT=str(gateway_port)))
        report["cpu_affinity"] = {"core": pin_processors(core), "gateway": pin_processors(gateway)}
        core_url, gateway_url = f"http://127.0.0.1:{core_port}", f"http://127.0.0.1:{gateway_port}"
        eventually(lambda: http_json(core_url, "/actuator/health")[0] == 200)
        eventually(lambda: http_json(gateway_url, "/actuator/health")[0] == 200)
        bearer = token("profile", secret)
        body = {"deviceId": "DEV-L02-LASER", "lineId": "LINE-02", "title": "Synthetic profile repair",
                "description": "Synthetic repair evidence. " * 8, "priority": "P2"}
        for index in range(30):
            code, _ = http_json(core_url, "/api/work-orders", method="POST", body=body, bearer=bearer, key=f"seed-{index}")
            assert code == 200
        code, result = http_json(gateway_url, "/api/work-orders?size=20", bearer=bearer)
        assert code == 200
        report["list_json_bytes"] = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
        start = subprocess.run([str(jcmd), str(gateway.pid), "JFR.start", "name=optimization", "settings=profile"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=20)
        (directory / "jfr-start.txt").write_text(start.stdout, encoding="utf-8")
        for _ in range(10):
            http_json(gateway_url, "/api/work-orders?size=20", bearer=bearer)
        begin = threading.Event()
        deadline = 0.0
        def traffic(kind):
            begin.wait()
            statuses, timings, successes = Counter(), [], []
            while time.monotonic() < deadline:
                before = time.perf_counter()
                try:
                    if kind == "login":
                        code, _ = http_json(gateway_url, "/api/auth/login", method="POST",
                                            body={"username": "supervisor", "password": "supervisor123"}, timeout=10)
                    else:
                        code, _ = http_json(gateway_url, "/api/work-orders?size=20", bearer=bearer, timeout=10)
                except OSError:
                    code = 0
                latency = (time.perf_counter() - before) * 1000
                statuses[str(code)] += 1
                timings.append(latency)
                if code == 200:
                    successes.append(latency)
                if kind == "login":
                    # Prevent fast overload rejection from becoming an unbounded retry storm.
                    time.sleep(.02)
            return kind, statuses, timings, successes
        print(f"{name}: mixed load {args.duration}s, {args.auth_clients} login + {args.query_clients} query clients", flush=True)
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=args.auth_clients + args.query_clients) as pool:
            futures = [pool.submit(traffic, "login") for _ in range(args.auth_clients)] + [pool.submit(traffic, "query") for _ in range(args.query_clients)]
            deadline = time.monotonic() + args.duration
            begin.set()
            outputs = [future.result() for future in futures]
        elapsed = time.monotonic() - started
        for kind in ("login", "query"):
            statuses, timings, successes = Counter(), [], []
            for item_kind, counts, values, good_values in outputs:
                if item_kind == kind:
                    statuses.update(counts)
                    timings.extend(values)
                    successes.extend(good_values)
            report[kind] = {"statuses": dict(statuses), "all_latency": summarize(timings), "success_latency": summarize(successes),
                            "successful_rps": round(len(successes) / elapsed, 3)}
        report["elapsed_seconds"] = round(elapsed, 3)
        report["memory_after_load"] = {"core": process_memory(core), "gateway": process_memory(gateway)}
        report["jfr"] = capture_jfr(args.java_home, gateway, directory)
        assert report["query"]["statuses"].get("200", 0) > 0
        report["status"] = "passed"
        print(f"{name}: query success p95={report['query']['success_latency']['p95_ms']}ms, logins={report['login']['statuses']}", flush=True)
        return report
    finally:
        group.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-root", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, default=Path(r"C:\Program Files\Java\jdk-21"))
    parser.add_argument("--duration", type=int, default=20)
    parser.add_argument("--auth-clients", type=int, default=12)
    parser.add_argument("--query-clients", type=int, default=4)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 8 <= args.duration <= 120 or not 1 <= args.auth_clients <= 64 or not 1 <= args.query_clients <= 32:
        parser.error("Invalid bounded workload parameters")
    output = args.output or ROOT / ".test-tmp" / ("java-profile-" + uuid.uuid4().hex[:8])
    output.mkdir(parents=True, exist_ok=True)
    report = {"status": "running", "duration_seconds": args.duration, "auth_clients": args.auth_clients,
              "query_clients": args.query_clients,
              "resources": "Each JVM128MiB initial/256MiB max heap,2 active processors,2 shared OS-affinity processors when applied; gateway2 event loops",
              "notes": ["Closed-loop synthetic mixed-load experiment; not a production capacity result.",
                        "Overload is allowed to reject login requests; report counts alongside successful-query latency.",
                        "Baseline and optimized phases run sequentially on the same machine; one trial is not a confidence interval."]}
    try:
        report["baseline"] = run_phase("baseline", args.baseline_root, args, output / "baseline")
        report["optimized"] = run_phase("optimized", ROOT, args, output / "optimized")
        report["status"] = "passed"
    finally:
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Evidence: {output}", flush=True)


if __name__ == "__main__":
    main()
