"""Inventory legacy creation expectations; no gold or score is rewritten."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.participant_card_confirmation_contract_gf38 import inventory_legacy_creation_dependencies


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("refusing to overwrite an existing inventory")
    inventories = [inventory_legacy_creation_dependencies(path) for path in args.cases]
    result = {"schemaVersion": "participant-card-confirmation-migration-inventory/1",
              "affectsLegacyScore": False, "runnableGold": False, "datasets": inventories,
              "nextSteps": [
                  "Preserve each legacy dataset, baseline and report byte-for-byte.",
                  "Review every affected turn and its following lifecycle before deriving a new version.",
                  "Copy unchanged semantic gold, explicitly change execution gold from natural-language registration to card prompt.",
                  "Insert reviewed card-action turns with exact scope/revision/operation ID and complete expected registrar payload.",
                  "Replay actual predecessor state; never assign the expected state before a turn.",
                  "Publish both original strict results and new card-contract workflow/raw-semantic results separately.",
                  "A false create is a semantic failure even when host gating makes it safe."]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps({"datasets": len(inventories), "affectedTurns": sum(len(d["affectedTurns"]) for d in inventories)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
