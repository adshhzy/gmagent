from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any


def _load(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["runs"]


def _percentile(values: list[float], ratio: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    return round(ordered[round((len(ordered) - 1) * ratio)], 1)


def _run_score(row: dict[str, Any]) -> float:
    return statistics.fmean(float(item["score"]) for item in row["tracks"])


def _mode_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    successful = [row for row in rows if row["status"] == "succeeded"]
    latencies = [float(row["latency_ms"]) for row in rows]
    input_tokens = sum(int(row.get("input_tokens") or 0) for row in rows)
    output_tokens = sum(int(row.get("output_tokens") or 0) for row in rows)
    return {
        "calls": len(rows),
        "successes": len(successful),
        "structured_success_rate": round(len(successful) / len(rows), 4),
        "successful_mean_score": round(
            statistics.fmean(_run_score(row) for row in successful), 4
        ) if successful else 0,
        "latency_ms": {
            "mean": round(statistics.fmean(latencies), 1),
            "p50": _percentile(latencies, 0.5),
            "p90": _percentile(latencies, 0.9),
            "max": round(max(latencies), 1),
        },
        "tokens": {
            "input": input_tokens,
            "output": output_tokens,
            "total": input_tokens + output_tokens,
            "mean_input": round(input_tokens / len(rows), 1),
            "mean_output": round(output_tokens / len(rows), 1),
            "mean_total": round((input_tokens + output_tokens) / len(rows), 1),
        },
    }


def analyze(
    disabled: list[dict[str, Any]],
    enabled: list[dict[str, Any]],
    *,
    enabled_label: str = "enabled_high",
) -> dict[str, Any]:
    disabled_map = {
        (row["case_id"], row["repeat"]): row
        for row in disabled
        if row["status"] == "succeeded"
    }
    pairs = [
        (disabled_map[(row["case_id"], row["repeat"])], row)
        for row in enabled
        if row["status"] == "succeeded"
        and (row["case_id"], row["repeat"]) in disabled_map
    ]
    score_pairs = [(_run_score(left), _run_score(right)) for left, right in pairs]
    score_deltas = [right - left for left, right in score_pairs]
    delta_margin = (
        1.96 * statistics.stdev(score_deltas) / (len(score_deltas) ** 0.5)
        if len(score_deltas) > 1 else 0.0
    )
    field_pairs: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for left, right in pairs:
        left_tracks = {item["track_key"]: item for item in left["tracks"]}
        for right_track in right["tracks"]:
            left_track = left_tracks.get(right_track["track_key"])
            if left_track is None:
                continue
            left_fields = {
                item["field"]: float(item["ratio"])
                for item in left_track["field_details"]
            }
            right_fields = {
                item["field"]: float(item["ratio"])
                for item in right_track["field_details"]
            }
            for field in left_fields.keys() & right_fields.keys():
                field_pairs[field].append((left_fields[field], right_fields[field]))
    return {
        "disabled": _mode_summary(disabled),
        enabled_label: _mode_summary(enabled),
        "paired_successes": {
            "pairs": len(pairs),
            "disabled_mean_score": round(
                statistics.fmean(item[0] for item in score_pairs), 4
            ),
            "enabled_mean_score": round(
                statistics.fmean(item[1] for item in score_pairs), 4
            ),
            "mean_delta": round(
                statistics.fmean(score_deltas), 4
            ),
            "approximate_95pct_ci": [
                round(statistics.fmean(score_deltas) - delta_margin, 4),
                round(statistics.fmean(score_deltas) + delta_margin, 4),
            ],
            "wins": sum(right > left for left, right in score_pairs),
            "ties": sum(right == left for left, right in score_pairs),
            "losses": sum(right < left for left, right in score_pairs),
            "field_comparison": {
                field: {
                    "n": len(values),
                    "disabled": round(
                        statistics.fmean(item[0] for item in values), 4
                    ),
                    "enabled": round(
                        statistics.fmean(item[1] for item in values), 4
                    ),
                    "delta": round(
                        statistics.fmean(
                            right - left for left, right in values
                        ), 4
                    ),
                }
                for field, values in sorted(field_pairs.items())
            },
        },
        "failure_counts": {
            "disabled": {
                case_id: sum(
                    row["status"] != "succeeded"
                    for row in disabled if row["case_id"] == case_id
                )
                for case_id in sorted({row["case_id"] for row in disabled})
            },
            enabled_label: {
                case_id: sum(
                    row["status"] != "succeeded"
                    for row in enabled if row["case_id"] == case_id
                )
                for case_id in sorted({row["case_id"] for row in enabled})
            },
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--disabled", type=Path, required=True)
    parser.add_argument("--enabled", type=Path, nargs="+", required=True)
    parser.add_argument("--disabled-failure-telemetry", type=Path)
    parser.add_argument("--enabled-label", default="enabled_high")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    disabled = _load(args.disabled)
    if args.disabled_failure_telemetry:
        telemetry = {
            (row["case_id"], row["repeat"]): row
            for row in _load(args.disabled_failure_telemetry)
        }
        disabled = [
            {
                **row,
                "input_tokens": telemetry.get(
                    (row["case_id"], row["repeat"]), row
                ).get("input_tokens", row.get("input_tokens", 0)),
                "output_tokens": telemetry.get(
                    (row["case_id"], row["repeat"]), row
                ).get("output_tokens", row.get("output_tokens", 0)),
            }
            for row in disabled
        ]
    enabled: list[dict[str, Any]] = []
    repeat_offset = 0
    for path in args.enabled:
        batch = _load(path)
        enabled.extend([
            {**row, "repeat": int(row["repeat"]) + repeat_offset}
            for row in batch
        ])
        repeat_offset = max((int(row["repeat"]) for row in enabled), default=0)
    result = analyze(disabled, enabled, enabled_label=args.enabled_label)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
