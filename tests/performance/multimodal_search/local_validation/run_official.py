"""Run the original benchmark with an external CPU and listen-queue observer."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from threading import Event, Thread

binary, base, evidence = map(Path, sys.argv[1:])
evidence.mkdir()
ticks_per_second = os.sysconf("SC_CLK_TCK")
startup = re.compile(r"Started (\w+) \(PID (\d+)\)")
ports = {2881, 18080, 19130}
previous = {}


def ticks(path):
    fields = path.read_text().rsplit(")", 1)[-1].split()
    return int(fields[11]) + int(fields[12])


def cpu(name, pid, now):
    proc = Path("/proc", str(pid))
    process_ticks = ticks(proc / "stat")
    threads = {}
    for thread in (proc / "task").iterdir():
        try:
            threads[thread.name] = ticks(thread / "stat")
        except (FileNotFoundError, ProcessLookupError):
            continue
    old = previous.get(name)
    previous[name] = now, process_ticks, threads
    if old:
        elapsed = now - old[0]
        cpus = (process_ticks - old[1]) / (elapsed * ticks_per_second)
        busiest = max((threads[key] - old[2][key] for key in threads.keys() & old[2].keys()), default=0)
        return dict(cores=cpus, busiest_thread_cores=busiest / (elapsed * ticks_per_second))


def network():
    listening = {}
    table = subprocess.check_output(["ss", "-H", "-ltn"], text=True)
    for row in table.splitlines():
        _, used, capacity, endpoint, *_ = row.split()
        port = int(endpoint.rsplit(":", 1)[-1])
        if port in ports:
            listening[port] = dict(queued=int(used), capacity=int(capacity))
    names, values = Path("/proc/net/netstat").read_text().splitlines()[:2]
    tcp = dict(zip(names.split()[1:], map(int, values.split()[1:])))
    return dict(listening=listening, overflows=tcp["ListenOverflows"], drops=tcp["ListenDrops"])


def observe(stop):
    with (evidence / "resources.jsonl").open("w", buffering=1) as output:
        while not stop.is_set():
            raw = (evidence / "benchmark.log").read_text()
            stage = next((line for line in reversed(raw.splitlines()) if line.startswith("[")
                          and "elapsed" not in line), "")
            now = time.monotonic()
            sample = dict(timestamp=time.time(), stage=stage, **network(), processes={})
            for name, pid in startup.findall(raw):
                try:
                    result = cpu(name, int(pid), now)
                except (FileNotFoundError, ProcessLookupError):
                    continue
                if result:
                    sample["processes"][name] = result
            output.write(json.dumps(sample) + "\n")
            stop.wait(1)


with (evidence / "benchmark.log").open("w") as logs:
    command = [sys.executable, "-u", "tests/performance/multimodal_search/run_throughput_stack.py",
               "--binary", str(binary), "--base-dir", str(base)]
    process = subprocess.Popen(command, stdout=logs, stderr=subprocess.STDOUT)
    signal.signal(signal.SIGTERM, lambda *_: process.terminate())
    finished = Event()
    observer = Thread(target=observe, args=(finished,))
    observer.start()
    try:
        status = process.wait()
    finally:
        finished.set()
        observer.join()
    sys.exit(status)
