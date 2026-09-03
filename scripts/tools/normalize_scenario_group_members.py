"""Audit or materialize complete group rosters for every GM Agent scenario."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gmagent.presets import complete_group_members, scenario_group_member_issues


def _scenario_paths() -> list[Path]:
    return [
        *sorted((ROOT / "presets").glob("*.json")),
        *[
            path
            for difficulty in ("easy", "medium", "hard", "extreme")
            for path in sorted((ROOT / "golden_test" / difficulty).glob("*.json"))
        ],
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--write",
        action="store_true",
        help="materialize inferred members in scenario JSON files",
    )
    args = parser.parse_args()

    incomplete: list[tuple[Path, dict[str, list[str]]]] = []
    for path in _scenario_paths():
        scenario = json.loads(path.read_text(encoding="utf-8"))
        issues = scenario_group_member_issues(scenario)
        if not any(issues.values()):
            continue
        incomplete.append((path, issues))
        if args.write:
            scenario["group_members"] = complete_group_members(scenario)
            path.write_text(
                json.dumps(scenario, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

    result = {
        "scenarios": len(_scenario_paths()),
        "incomplete": len(incomplete),
        "updated": len(incomplete) if args.write else 0,
        "details": [
            {
                "path": str(path.relative_to(ROOT)),
                **issues,
            }
            for path, issues in incomplete
        ],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if args.write or not incomplete else 1


if __name__ == "__main__":
    raise SystemExit(main())
