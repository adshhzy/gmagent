from __future__ import annotations

import json
from pathlib import Path

from gmagent.group_formation.evaluation import evaluate_group_formation_cases
from gmagent.group_formation.service import create_default_group_formation_service


ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    cases = json.loads(
        (ROOT / "group_formation_eval" / "cases.json").read_text(
            encoding="utf-8"
        )
    )["cases"]
    result = evaluate_group_formation_cases(
        create_default_group_formation_service(),
        cases,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
