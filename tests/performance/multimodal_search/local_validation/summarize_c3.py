"""Summarize C3 events in milliseconds, preserving the phase boundaries."""
import argparse
import json
import math
from pathlib import Path
from statistics import median

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("runs", type=Path, nargs="+", help="directories containing events.jsonl")
args = parser.parse_args()
phases = (
    ("commit_start", "commit_ack"),
    ("commit_ack", "worker_claim"),
    ("worker_claim", "mock_start"),
    ("mock_start", "mock_return"),
    ("mock_return", "write_visible"),
    ("write_visible", "ann_visible"),
    ("commit_ack", "ann_visible"),
)
summary = {}
for folder in args.runs:
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    claims = {e["request_id"]: e["claimed_at"] for e in events if e["event"] == "worker_claim"}
    measurements = {}
    for event in events:
        if event["event"] == "C3_sample":
            event["worker_claim"] = claims[event["request_id"]]
            measurements.setdefault(event["size"], []).append(event)
    runs = {}
    for batch_size, samples in measurements.items():
        stats = {}
        for start, end in phases:
            durations = sorted((sample[end] - sample[start]) * 1000 for sample in samples)
            stats[f"{start}_to_{end}"] = {
                "median_ms": round(median(durations), 3),
                "p99_ms": round(durations[math.ceil(.99 * len(durations)) - 1], 3),
            }
        runs[batch_size] = {"count": len(samples), "phases": stats}
    label = folder.parent.name if folder.name == "result" else folder.name
    if label in summary:
        raise ValueError(f"duplicate run label: {label}")
    summary[label] = runs
print(json.dumps(summary, indent=2))
