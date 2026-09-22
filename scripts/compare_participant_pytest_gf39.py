"""Compare immutable JUnit results without accepting a new regression baseline."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET


def read_cases(path):
    records = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        raw_id = f"{case.get('classname')}::{case.get('name')}"
        key = raw_id
        # One historical test embeds the current timestamp in its parameter ID.
        # Normalize only that exact test, never arbitrary numerical parameters.
        if key.startswith("tests.test_participant_semantic_guard::test_guard_requires_current_actor_scope_and_live_draft["):
            key = re.sub(r"\[last_related_at-\d+\.\d+\]$", "[last_related_at-<runtime-timestamp>]", key)
        if key in records:
            raise ValueError("duplicate_test_identity: " + key)
        failure = case.find("failure")
        error = case.find("error")
        skipped = case.find("skipped")
        status = ("failed" if failure is not None else "error" if error is not None
                  else "skipped" if skipped is not None else "passed")
        detail = failure if failure is not None else error
        records[key] = {"rawId": raw_id, "status": status,
                        "failure": (detail.text or "")[:3000] if detail is not None else None}
    if not records:
        raise ValueError("empty_junit_report")
    return records


def compare(before_path, after_path):
    before, after = read_cases(before_path), read_cases(after_path)
    shared = sorted(before.keys() & after.keys())
    transitions = [{"id": key, "before": before[key]["status"], "after": after[key]["status"],
                    "beforeRawId": before[key]["rawId"], "afterRawId": after[key]["rawId"],
                    "failure": after[key]["failure"]}
                   for key in shared if before[key]["status"] != after[key]["status"]]
    return {"schemaVersion": "gf39-pytest-comparison/1", "affectsOriginalScores": False,
            "productionReadinessEvidence": False,
            "before": dict(Counter(item["status"] for item in before.values())),
            "after": dict(Counter(item["status"] for item in after.values())),
            "sharedCases": len(shared), "transitions": transitions,
            "newCases": [{"id": key, **after[key]} for key in sorted(after.keys() - before.keys())],
            "removedCases": [{"id": key, **before[key]} for key in sorted(before.keys() - after.keys())],
            "newSharedFailures": sum(item["before"] == "passed" and item["after"] != "passed" for item in transitions),
            "sourceHashes": {"before": hashlib.sha256(Path(before_path).read_bytes()).hexdigest(),
                             "after": hashlib.sha256(Path(after_path).read_bytes()).hexdigest()},
            "limitations": ["JUnit status comparison is not model accuracy or semantic attribution.",
                            "Runtime timestamp normalization applies only to the documented legacy parameterized test.",
                            "Same failed status may conceal a changed failure cause; review raw XML for touched areas."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    reports = Path(__file__).resolve().parents[1] / "reports"
    if not args.output.resolve().is_relative_to(reports.resolve()) or args.output.exists():
        parser.error("output must be a new report in the delivery reports directory")
    result = compare(args.before, args.after)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({key: result[key] for key in ("before", "after", "sharedCases", "newSharedFailures")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
