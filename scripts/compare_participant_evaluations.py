"""Read-only, paired trajectory comparison; aggregate gains do not cancel losses.

Consumes existing evaluation reports without modifying corpora, golds or a
non-regression baseline. A live pass-to-fail is a regression candidate, not proof
of causality: provider sampling and earlier state divergence remain visible.
"""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_sources(report, root=ROOT):
    hashes = report.get("experiment", {}).get("sourceSha256", {})
    problems = []
    for relative, expected in hashes.items():
        path = (root / relative).resolve()
        if not path.is_relative_to(root.resolve()):
            problems.append({"path":relative, "reason":"outside_workspace"})
        elif not path.is_file() or sha(path) != expected:
            problems.append({"path":relative, "reason":"missing_or_changed"})
    return {"files":len(hashes), "matches":bool(hashes) and not problems, "problems":problems}


def compare(before, after):
    problems = []
    for key in ("mode", "providerMode"):
        if before.get(key) != after.get(key):
            problems.append(key)
    for key in ("sha256", "version", "selectedScenarioCount"):
        if before.get("dataset", {}).get(key) != after.get("dataset", {}).get(key):
            problems.append("dataset." + key)
    for key in ("timeoutSeconds", "maxOutputTokens", "retryLimit", "concurrency", "repeat", "model", "realRecommender"):
        if before.get("configuration", {}).get(key) != after.get("configuration", {}).get(key):
            problems.append("configuration." + key)
    for report, label in ((before, "before"), (after, "after")):
        if not report.get("experiment", {}).get("sourceUnchangedAtEnd"):
            problems.append(label + ".sourceUnchangedAtEnd")
    key = lambda row: (row["scenarioId"], row.get("repeat", 1), row["turn"])
    old = {key(row): row for row in before["turns"]}
    new = {key(row): row for row in after["turns"]}
    if len(old) != len(before["turns"]) or len(new) != len(after["turns"]):
        problems.append("duplicate_rows")
    if old.keys() != new.keys():
        problems.append("row_set")
    models = lambda report: sorted({(row.get("provider") or "unknown", row.get("model") or "unknown")
                                   for row in report["turns"] if row.get("llmCalled")})
    if models(before) != models(after):
        problems.append("observed_provider_model")
    gains, losses, failed_changes = [], [], []
    for row_key in sorted(old.keys() & new.keys()):
        left, right = old[row_key], new[row_key]
        if left["text"] != right["text"] or left.get("expected") != right.get("expected") or left.get("stateExpected") != right.get("stateExpected"):
            problems.append("changed_row_gold:" + str(row_key))
        info = {"scenarioId":row_key[0], "repeat":row_key[1], "turn":row_key[2], "text":right["text"],
                "beforeErrors":left.get("errors", []), "afterErrors":right.get("errors", []),
                "beforeUpstreamContaminated":left.get("upstreamContaminated", False),
                "afterUpstreamContaminated":right.get("upstreamContaminated", False),
                "beforeRejection":left.get("rejectionCode"), "afterRejection":right.get("rejectionCode")}
        if left["passed"] and not right["passed"]:
            losses.append(info)
        elif not left["passed"] and right["passed"]:
            gains.append(info)
        elif not left["passed"] and not right["passed"]:
            if any(left.get(field) != right.get(field) for field in
                   ("errors", "routeActual", "unauthorizedStateFields", "businessFieldsChanged", "unexpectedCreation")):
                failed_changes.append(info)
    return {"comparable":not problems, "comparisonProblems":problems,
        "protocolTreatment": {"before":before.get("configuration", {}).get("parserProtocol", "legacy"),
                              "after":after.get("configuration", {}).get("parserProtocol", "legacy")},
        "beforeSummary":before["summary"], "afterSummary":after["summary"],
        "matchedRows":len(old.keys() & new.keys()), "gainedTurns":len(gains), "lostTurns":len(losses),
        "passToFail":losses, "failToPass":gains, "changedKnownFailures":failed_changes,
        "noObservedPassToFail":not losses and not problems, "observedProviderModels":models(after),
        "interpretation":"Live losses are regression candidates; do not attribute sampling or propagation to a code cause without targeted replay."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", nargs=2, action="append", required=True, metavar=("BEFORE", "AFTER"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify-current", action="store_true", help="also verify each AFTER report against current workspace source hashes")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Refusing to overwrite comparison evidence; choose a new report version")
    pairs = []
    for old, new in args.pair:
        old, new = Path(old), Path(new)
        after = json.loads(new.read_text(encoding="utf-8"))
        result = compare(json.loads(old.read_text(encoding="utf-8")), after)
        if args.verify_current:
            result["currentSources"] = verify_sources(after)
            if not result["currentSources"]["matches"]:
                result["comparable"] = result["noObservedPassToFail"] = False
                result["comparisonProblems"].append("after.current_source_hashes")
        pairs.append({"before":str(old), "beforeSha256":sha(old), "after":str(new), "afterSha256":sha(new), **result})
    report = {"schemaVersion":"participant-paired-comparison/1", "productionReadinessEvidence":False, "pairs":pairs}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output":str(args.output), "pairs":[{key:pair[key] for key in
        ("comparable", "matchedRows", "gainedTurns", "lostTurns", "noObservedPassToFail")} for pair in pairs]}))
    return 0 if all(pair["comparable"] for pair in pairs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
