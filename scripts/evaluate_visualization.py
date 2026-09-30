"""Offline gold evaluation of the real map projection/read model; no DB or LLM."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gmagent.visualization.evaluation.dataset import load_dataset
from gmagent.visualization.evaluation.runner import evaluate_observations, markdown_report, observe_current


def _json(path):
    if path is None:
        return None
    with Path(path).open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "visualization_eval" / "cases.json")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs" / "visualization_eval" / datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    parser.add_argument("--node", default="node", help="Node executable path; no dependencies are installed")
    parser.add_argument("--observations", type=Path, help="Rescore a prior observations.json bound to the same dataset hash")
    parser.add_argument("--thresholds", type=Path, help="Optional metric targets, not claims of achieved quality")
    parser.add_argument("--study-records", type=Path, help="JSON array of externally collected human observations")
    parser.add_argument("--study-questions", type=Path, help="Optional question registry; validates question IDs, never auto-grades human answers")
    parser.add_argument("--performance-records", type=Path, help="JSON array of externally collected browser timings")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--fail-on-threshold", action="store_true", help="Exit 2 for failed/insufficient-data gates (requires --thresholds)")
    args = parser.parse_args(argv)
    if args.fail_on_threshold and not args.thresholds:
        parser.error("--fail-on-threshold requires --thresholds")
    try:
        dataset = load_dataset(args.dataset)
        if args.validate_only:
            print(json.dumps({"status": "valid", "datasetId": dataset["datasetId"], "cases": len(dataset["cases"]),
                              "checkpoints": sum(len(c["checkpoints"]) for c in dataset["cases"]), "annotationStatus": dataset["provenance"]["annotationStatus"]}, ensure_ascii=False))
            return 0
        # Never overwrite an earlier run or a user-selected input file.
        args.output_dir.mkdir(parents=True, exist_ok=True)
        targets = [args.output_dir / name for name in ("report.json", "report.md", "observations.json")]
        if any(path.exists() for path in targets):
            raise ValueError("Output files already exist; choose a new --output-dir")
        observations = _json(args.observations) if args.observations else observe_current(dataset, code_root=ROOT, node_executable=args.node)
        report = evaluate_observations(dataset, observations, thresholds=_json(args.thresholds),
                                       study_records=_json(args.study_records), performance_records=_json(args.performance_records),
                                       study_questions=_json(args.study_questions))
        for path, value in ((targets[0], report), (targets[2], observations)):
            with path.open("x", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        with targets[1].open("x", encoding="utf-8") as stream:
            stream.write(markdown_report(report))
        print(json.dumps({"status": "evaluated", "caseCount": report["caseCount"], "checkpointCount": report["checkpointCount"],
                          "thresholdStatus": report["thresholds"]["status"], "report": str(targets[0].resolve()),
                          "readingStudy": report["readingStudy"]["status"], "browserPerformance": report["browserPerformance"]["status"]}, ensure_ascii=False))
        return 2 if args.fail_on_threshold and report["thresholds"]["status"] != "passed" else 0
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
        print(f"Visualization evaluation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
