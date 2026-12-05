"""Run the frozen search SQL on persistent local sessions for capacity diagnostics."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import sys
import time

suite = Path("tests/performance/multimodal_search").resolve()
sys.path[:0] = [str(suite), str(suite / "benchmark")]
from database_adapter import DatabaseAdapter
from throughput import Adapter, checked, percentile, save, validate_plan


def read_ticks(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def worker(index, width):
    latencies = []
    statement_latencies = []
    completed = errors = 0
    with db.connection() as conn:
        barrier.wait(timeout=15)
        start = time.monotonic()
        deadline = start + seconds
        for offset in range(index, 1_000_000, width):
            began = time.monotonic()
            if began >= deadline:
                break
            statement, params, top_k = statements[offset % len(statements)]
            try:
                db.snapshot(conn)
                sql_started = time.monotonic()
                rows = db.sql(conn, statement, params)
                sql_finished = time.monotonic()
                assert all(row["legal"] == 1 for row in rows)
                assert sum(row["is_hit"] for row in rows) <= top_k
                conn.rollback()
            except Exception:
                errors += 1
                raise
            finished = time.monotonic()
            if finished <= deadline:
                completed += 1
            latencies.append((finished - began) * 1000)
            statement_latencies.append((sql_finished - sql_started) * 1000)
    return dict(completed=completed, errors=errors, latencies=latencies,
                sql=statement_latencies, cpu_seconds=time.process_time())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "adapter", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir()
    manifest = json.loads(args.manifest.read_text())
    corpus, quality = validate_plan(args.manifest.parent, manifest)
    client = Adapter(args.adapter)
    reset = checked(client.call("reset", dict(dataset_checksum=manifest["dataset_checksum"],
        scenario="static", round=1, mock_url=manifest["mock_url"], model_version=quality["model_version"]),
        manifest["admin_identity"], timeout=manifest["build_timeout_seconds"]))
    assert reset["status"] == "READY"
    save(args.output / "reset.json", reset)
    config = json.loads((suite / "config/database.local.json").read_text())
    config.update(dataset=str(args.manifest.parent), evidence=str(args.output / "probe"))
    db = DatabaseAdapter(config, diagnostics_only=True)
    statements = [(*db.search_sql(task["body"], task["identity"]), task["body"]["top_k"])
                  for task in corpus]
    with db.connection() as conn:
        for statement, params, _ in statements[:12]:
            db.snapshot(conn)
            db.sql(conn, statement, params)
            conn.rollback()
    ctx = multiprocessing.get_context("fork")
    seekdb_pid = int(os.environ[config["database_pid_env"]])
    ticks_per_second = os.sysconf("SC_CLK_TCK")
    seconds = 6
    reports = []
    for width in (1, 2, 4, 8):
        barrier = ctx.Barrier(width)
        start = time.monotonic()
        start_ticks = read_ticks(seekdb_pid)
        with ProcessPoolExecutor(max_workers=width, mp_context=ctx) as pool:
            futures = [pool.submit(worker, index, width) for index in range(width)]
            windows = [future.result() for future in futures]
        db_cores = (read_ticks(seekdb_pid) - start_ticks) / ticks_per_second / (time.monotonic() - start)
        measured = dict(concurrency=width, qps=sum(row["completed"] for row in windows) / seconds,
                        query_p99_ms=percentile([t for row in windows for t in row["latencies"]]),
                        sql_p99_ms=percentile([t for row in windows for t in row["sql"]]),
                        errors=sum(row["errors"] for row in windows), seekdb_cores=db_cores,
                        client_cores=sum(row["cpu_seconds"] for row in windows) / seconds)
        print(f"[sql] {json.dumps(measured)}", flush=True)
        reports.append(measured)
    save(args.output / "sql-only.json", reports)
