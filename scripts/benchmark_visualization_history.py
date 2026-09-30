"""CPU/serialization baseline, synthetic accepted journals; not browser or database latency."""
import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import statistics
import sys
import time
import tracemalloc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gmagent.visualization.service import GroupStateGraphService


def fixture(count, tracks=10):
    start = datetime(2026, 9, 1, tzinfo=timezone.utc)
    tasks = [{"id": f"task-{index}", "title": f"性能样本轨迹 {index}", "status": "active",
              "business_state": {"events": []}, "evidence_message_ids": []} for index in range(min(count, tracks))]
    messages = []
    for index in range(count):
        task = tasks[index % len(tasks)]
        revision = index // len(tasks) + 1
        mid, stamp = f"m-{index}", (start + timedelta(seconds=index)).isoformat()
        messages.append({"id": mid, "text": f"这里已更新到第 {revision} 版，正在核对。", "timestamp": stamp, "author": "性能样本"})
        commit = {"command_id": f"cmd-{index}", "revision": revision, "source_message_id": mid, "observed_at": stamp}
        fact = {"value": f"进展更新 {revision}", "evidence_message_ids": [mid], "status": "active", "provenance": commit}
        raw = task["business_state"]
        before = raw.get("summary")
        raw.update(summary=fact, commit=commit, gates=[])
        raw["events"].append({"id": f"event-{index}", **commit, "state_after": {"commit": commit, "summary": fact, "gates": []},
                              "changes": [{"field": "summary", "operation": "update", "evidence_message_ids": [mid], "before": before, "after": fact}]})
        task["evidence_message_ids"] = [mid]
    return {"group": {"groupKey": "perf-synthetic", "displayName": "合成性能基线"}, "tasks": tasks, "messages": messages}


def measure(snapshot, mode, repeats):
    service = GroupStateGraphService(cache_size=0)
    def project():
        return service.project(snapshot, representation="workstreams", scope="all", include_evidence=True, history_mode=mode).model_dump(by_alias=True)
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        graph = project()
        payload = json.dumps(graph, ensure_ascii=False).encode()
        times.append((time.perf_counter() - start) * 1000)
    tracemalloc.start()
    project()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {"mode": mode, "samples": repeats, "p50Ms": round(statistics.median(times), 2),
            "p95Ms": round(sorted(times)[min(len(times) - 1, int(len(times) * .95))], 2),
            "responseBytes": len(payload), "peakPythonBytes": peak,
            "changeCount": len(graph["nodes"][0]["data"]["businessChangeIndex"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--counts", type=int, nargs="+", default=[100, 1000, 10000])
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.output.exists() or not 1 <= args.repeats <= 30 or any(count < 1 or count > 10000 for count in args.counts):
        parser.error("New output only; counts 1..10000, repeats 1..30")
    results = []
    for count in args.counts:
        snapshot = fixture(count)
        before = deepcopy(snapshot)
        for mode in ("full", "deferred"):
            result = {"events": count, **measure(snapshot, mode, args.repeats)}
            results.append(result)
            print(json.dumps(result), flush=True)
        assert snapshot == before
    report = {"scope": "Synthetic projection+state-token+JSON serialization; excludes DB/network/browser. Cache disabled.",
              "p95Caveat": "With 3 samples p95 is only the sample maximum, not a stable production percentile.", "results": results}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
