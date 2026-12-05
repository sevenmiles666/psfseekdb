"""Exercise identical static queries while varying concurrency and TCP backlog."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import signal
import statistics
import subprocess
import sys
from threading import Event
import time

benchmark = Path("tests/performance/multimodal_search/benchmark").resolve()
sys.path.insert(0, str(benchmark))
from throughput import Adapter, checked, run_window, save, validate_plan

parser = argparse.ArgumentParser(description=__doc__)
for option in ("manifest", "adapter", "output"):
    parser.add_argument("--" + option, type=Path, required=True)
args = parser.parse_args()
manifest = json.loads(args.manifest.read_text())
searches, quality = validate_plan(args.manifest.parent, manifest)
args.output.mkdir()
driver = Adapter(args.adapter)
identity = manifest["admin_identity"]
pid = int(Path(os.environ["MM_BACKLOG_CONTROL"]).read_text())
pids = {"adapter": pid, "seekdb": int(os.environ["MM_DATABASE_PID"])}
ticks = os.sysconf("SC_CLK_TCK")
cores_available = len(os.sched_getaffinity(0))


def process_ticks():
    results = {}
    for label, number in pids.items():
        fields = Path(f"/proc/{number}/stat").read_text().rsplit(")", 1)[-1].split()
        results[label] = int(fields[11]) + int(fields[12])
    return results


def system_ticks():
    fields = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(fields), fields[3] + fields[4]


def network():
    row = subprocess.check_output(["ss", "-H", "-ltn", "sport = :18080"], text=True).split()
    keys, values = Path("/proc/net/netstat").read_text().splitlines()[:2]
    overflows = dict(zip(keys.split()[1:], map(int, values.split()[1:])))["ListenOverflows"]
    return int(row[1]), int(row[2]), overflows


def sample(stop):
    previous = process_ticks()
    old_total, old_idle = system_ticks()
    last = time.monotonic()
    rows = []
    while not stop.wait(.2):
        now = time.monotonic()
        current = process_ticks()
        total, idle = system_ticks()
        queued, capacity, overflows = network()
        rows.append(dict(elapsed=now-last,
                         cores={key: (current[key]-previous[key])/ticks/(now-last) for key in current},
                         vm_cpu=1-(idle-old_idle)/max(1, total-old_total),
                         queued=queued, capacity=capacity, overflows=overflows))
        previous, last = current, now
        old_total, old_idle = total, idle
    return rows


reset = checked(driver.call("reset", {"dataset_checksum": manifest["dataset_checksum"],
    "scenario": "static", "round": 1, "mock_url": manifest["mock_url"],
    "model_version": quality["model_version"]}, identity,
    timeout=manifest["build_timeout_seconds"]))
assert reset["status"] == "READY", reset
print("[capacity] Fixed dataset ready", flush=True)
results = []
for index, (concurrency, backlog) in enumerate(((8, 5), (16, 5), (32, 5), (64, 5),
                                               (32, 128), (64, 128), (32, 5))):
    os.kill(pid, signal.SIGUSR1 if backlog == 128 else signal.SIGUSR2)
    time.sleep(.25)
    assert network()[1] == backlog
    before = network()[2]
    cfg = dict(manifest["scenarios"]["static"]["load"], admin_identity=identity,
               duration_seconds=8, query_concurrency=concurrency)
    print(f"[capacity] {concurrency} clients, backlog {backlog}", flush=True)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        sampler = pool.submit(sample, stop)
        try:
            folder = args.output / str(index)
            report, _, _ = run_window(driver, searches, [], cfg, folder, f"diag-{index}", ranked=True)
        finally:
            stop.set()
        rows = sampler.result()
    save(folder / "tcp-cpu.json", rows)
    result = dict(concurrency=concurrency, backlog=backlog, query_qps=report["query_qps"],
                  p99_ms=report["queries"]["p99_ms"], errors=report["queries"]["failures"],
                  overflows=network()[2]-before, peak_queue=max(row["queued"] for row in rows),
                  vm_vcpus=cores_available, mean_vm_cpu=statistics.mean(row["vm_cpu"] for row in rows),
                  mean_cores={k: statistics.mean(row["cores"][k] for row in rows) for k in pids})
    print(json.dumps(result), flush=True)
    results.append(result)
save(args.output / "capacity.json", results)
