"""Compare list ordering and deep OFFSET/keyset plans on isolated synthetic MySQL.

This is a repeatable query experiment, not a production capacity claim.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import statistics
import shutil
import time
import uuid

from verification_runtime import ROOT, IsolatedMysql, ProcessGroup, available_port, eventually, http_json, token, isolated_environment


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int((len(ordered) - 1) * fraction))]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql-home", type=Path, default=Path(r"C:\Program Files\MySQL\MySQL Server 8.0"))
    parser.add_argument("--java-home", type=Path, default=Path(r"C:\Program Files\Java\jdk-21"))
    parser.add_argument("--rows", type=int, default=100000)
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 10000 <= args.rows <= 1000000 or not 5 <= args.iterations <= 100:
        parser.error("rows must be 10,000..1,000,000 and iterations 5..100")
    work = args.output or ROOT / ".test-tmp" / ("sql-benchmark-" + uuid.uuid4().hex[:8])
    group = ProcessGroup(work)
    report = {"status": "running", "rows": args.rows, "iterations": args.iterations,
              "dataset": "deterministic synthetic work orders; 80% CREATED", "scenarios": {}}
    jar = ROOT / "mes-core/target/mes-core-0.2.0.jar"
    java = args.java_home / "bin" / ("java.exe" if os.name == "nt" else "java")
    try:
        copied_jar = work / "core.jar"
        shutil.copyfile(jar, copied_jar)
        report["core_jar_sha256"] = hashlib.sha256(copied_jar.read_bytes()).hexdigest()
        mysql = IsolatedMysql(work, args.mysql_home, group).start()
        report["mysql_version"] = mysql.version
        core_port = available_port()
        secret = "isolated-sql-benchmark-jwt-secret-2026"
        environment = isolated_environment(**mysql.core_environment(), CORE_PORT=str(core_port),
                           CORE_OUTBOX_ENABLED="false", JWT_SECRET=secret, SPRING_PROFILES_ACTIVE="")
        core = group.start("core", [str(java), "-XX:ActiveProcessorCount=2", "-Xms128m", "-Xmx256m", "-jar", str(copied_jar)], env=environment)
        base = f"http://127.0.0.1:{core_port}"
        eventually(lambda: http_json(base, "/actuator/health")[0] == 200)
        print("MySQL and Flyway ready; seeding synthetic rows", flush=True)
        generator = random.Random(20261106)
        with mysql.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT version,success FROM flyway_schema_history ORDER BY installed_rank")
                report["migrations"] = cursor.fetchall()
                statement = "INSERT INTO mes_work_orders(id,run_id,device_id,line_id,title,description,priority,status,assignee,version,created_by,created_at,updated_at) VALUES(%s,NULL,%s,%s,%s,%s,%s,%s,NULL,0,%s,%s,%s)"
                batch = []
                for index in range(args.rows):
                    timestamp = 1762300800000 + index // 20
                    batch.append(("WO-" + str(uuid.UUID(int=generator.getrandbits(128))), "DEV-L02-LASER", "LINE-02",
                                  f"Synthetic repair {index}", "Synthetic optical evidence. " * 4, "P2",
                                  "CLOSED" if index % 5 == 0 else "CREATED", "benchmark", timestamp, timestamp))
                    if len(batch) == 1000:
                        cursor.executemany(statement, batch)
                        connection.commit()
                        batch.clear()
                if batch:
                    cursor.executemany(statement, batch)
                    connection.commit()
                cursor.execute("ANALYZE TABLE mes_work_orders")
                cursor.fetchall()
                depth = min(50000, int(args.rows * .4))
                cursor.execute("SELECT created_at,id FROM mes_work_orders WHERE status='CREATED' ORDER BY created_at DESC,id DESC LIMIT 1 OFFSET %s", (depth - 1,))
                anchor_time, anchor_id = cursor.fetchone()
                projection = "SELECT id,status,title,created_at FROM mes_work_orders WHERE status='CREATED'"
                scenarios = {
                    "mixed_direction_offset": (projection + " ORDER BY created_at DESC,id ASC LIMIT 50 OFFSET %s", (depth,)),
                    "aligned_direction_offset": (projection + " ORDER BY created_at DESC,id DESC LIMIT 50 OFFSET %s", (depth,)),
                    "aligned_direction_keyset": (projection + " AND (created_at<%s OR (created_at=%s AND id<%s)) ORDER BY created_at DESC,id DESC LIMIT 50", (anchor_time, anchor_time, anchor_id)),
                }
                samples = {name: [] for name in scenarios}
                for _ in range(3):
                    for query, parameters in scenarios.values():
                        cursor.execute(query, parameters)
                        cursor.fetchall()
                for iteration in range(args.iterations):
                    names = list(scenarios)
                    generator.shuffle(names)
                    for name in names:
                        query, parameters = scenarios[name]
                        started = time.perf_counter()
                        cursor.execute(query, parameters)
                        values = cursor.fetchall()
                        samples[name].append((time.perf_counter() - started) * 1000)
                        assert len(values) == 50
                for name, (query, parameters) in scenarios.items():
                    cursor.execute("EXPLAIN ANALYZE " + query, parameters)
                    plan = "\n".join(str(row[0]) for row in cursor.fetchall())
                    (work / (name + ".plan.txt")).write_text(plan, encoding="utf-8")
                    report["scenarios"][name] = {"sql": query, "depth": depth,
                        "p50_ms": round(statistics.median(samples[name]), 3),
                        "p95_ms": round(percentile(samples[name], .95), 3),
                        "min_ms": round(min(samples[name]), 3), "max_ms": round(max(samples[name]), 3),
                        "samples_ms": [round(value, 3) for value in samples[name]], "plan": plan}
                    print(f"{name}: p50={report['scenarios'][name]['p50_ms']}ms", flush=True)
                # Validate a genuinely distinct opaque key under this real MySQL collation.
                fingerprint = hashlib.sha256(b"synthetic").hexdigest()
                for key in ("Create-A", "create-a"):
                    cursor.execute("INSERT INTO mes_idempotency(scope,request_key,fingerprint,response_json,created_at) VALUES(%s,%s,%s,%s,%s)",
                                   ("case-review", key, fingerprint, "{}", 1762300800000))
                connection.commit()
                cursor.execute("SELECT COUNT(*) FROM mes_idempotency WHERE scope='case-review'")
                assert cursor.fetchone()[0] == 2
                report["case_sensitive_idempotency"] = True
        # Check real cursor traversal API after the database experiment.
        bearer = token("benchmark", secret)
        status, first = http_json(base, "/api/work-orders/cursor?size=20&status=CREATED", bearer=bearer)
        assert status == 200 and first["hasMore"]
        from urllib.parse import quote
        status, second = http_json(base, "/api/work-orders/cursor?size=20&status=CREATED&cursor=" + quote(first["nextCursor"], safe=""), bearer=bearer)
        assert status == 200 and not ({row["id"] for row in first["items"]} & {row["id"] for row in second["items"]})
        report["cursor_api_no_duplicate_page"] = True
        report["status"] = "passed"
        print("PASS query comparison, binary idempotency keys and cursor API", flush=True)
    except Exception as error:
        report["status"] = "failed"
        report["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        group.close()
        (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Evidence: {work}", flush=True)


if __name__ == "__main__":
    main()
