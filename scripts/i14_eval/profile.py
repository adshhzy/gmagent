"""Freeze paired cohorts, repeat identity and separate per-arm hard budgets."""
from pathlib import Path
from unittest.mock import patch

from experiments.independent_entry_i13r1 import profile as old
from experiments.independent_entry_i12 import profile as reused
from experiments.independent_entry_i11 import common
from experiments.independent_entry_i11.common import ROOT, checked, read, sealed, file_hash
from .fixtures import boundary_bundle

PARENT = "383a25b5"
ARMS = {"I13R1_PC1": "i11", "I14_PC1": "i11"}
LIFECYCLE = {"I13R1_PC1": "i13", "I14_PC1": "i14"}
# Limits are PER ARM, each backed by a separate process-safe original ledger.
LIMITS = {**old.LIMITS, "boundary6": (80, 600000), "full119": (1400, 10000000)}
HERE = Path(__file__).resolve().parent
SCHEMA = "independent-entry-i14-paired-evaluation.1"


def sources():
    result = old.sources()
    files = list(HERE.glob("*.py")) + [ROOT / "tests/test_i14_eval.py",
        ROOT / "docs/v696-lifecycle-i14-evaluation.md"]
    result.update({str(path.resolve()): file_hash(path) for path in files})
    return result


def cohort(suite):
    if suite == "boundary6":
        return boundary_bundle()
    if suite == "full119":
        return checked(reused.FULL)
    return old.cohort(suite)


def schedule(output, ids, repeat_index):
    return [{"arm": arm, "case_id": cid, "output": str(output / arm / f"c{index:03}")}
        for index, cid in enumerate(ids, 1)
        for arm in (list(ARMS) if (index + repeat_index) % 2 == 0 else list(reversed(ARMS)))]


def prepare(path, output, suite, repeat_index=1):
    if suite not in LIMITS or repeat_index not in ((1, 2, 3) if suite == "boundary6" else (1,)):
        raise ValueError("suite_or_repeat_not_preregistered")
    delegate = suite if suite in ("main19", "heldout5", "batch2") else "heldout5"
    def seal(payload):
        root = Path(payload["output"])
        data = cohort(suite)
        messages = sum(len(c["messages"]) for c in (data if suite == "batch2" else data["cases"].values()))
        return sealed({**payload, "schema": SCHEMA, "suite": suite, "repeat_index": repeat_index,
            "prescribed_repeats": 3 if suite == "boundary6" else 1,
            "schedule": schedule(root, payload["case_ids"], repeat_index),
            "arm_ledgers": {arm: str(root / arm / "budget.json") for arm in ARMS},
            "budget_scope": "maximum_posts/tokens are per-arm; no shared concurrent ledger writes",
            "maximum_total_posts": 2 * LIMITS[suite][0], "maximum_total_tokens": 2 * LIMITS[suite][1],
            "expected_conversations": 2 * len(payload["case_ids"]), "expected_messages": 2 * messages,
            "campaign_root": str(root.parent), "concurrency": 2,
            "configuration": {**payload["configuration"], "connection_reuse": True},
            "comparison": "Same frozen runtime, i13 vs i14 flags; candidate engineering shared. Alternating launch order within case pairs; both finish before next pair; suites never overlap.",
            "isolation": "Synthetic in-memory state. No external Agent, IM, dispatcher or live database effects. No runtime prompt overlays.",
            "cohort_note": "27 original groups are not full119. Derived diagnostics have historical exposure and no golden accuracy. All three repeats retained.",
            "score_contract": "Original main19/heldout5/full119 gold unchanged. batch2/notice1/boundary6 are diagnostic only.",
            "historical_comparison": "Always include saved V696 Aug28 best and Sep12 CAL on exact case intersections, plus saved I13r1; distinguish historical from this paired experiment."})
    with patch.multiple(reused, PARENT=PARENT, ARMS=ARMS, LIFECYCLE=LIFECYCLE,
            LIMITS={**LIMITS, delegate: LIMITS[suite]}, registration_sources=sources, sealed=seal,
            heldout_bundle=lambda: cohort(suite), batch_cases=lambda: cohort("batch2")):
        return reused.prepare(path, output, delegate)


def validate(path):
    plan = checked(path)
    with patch.object(common, "PARENT", PARENT):
        common.validate_sources(plan)
    suite = plan["suite"]
    if suite not in LIMITS or plan["schema"] != SCHEMA or plan["arms"] != ARMS or plan["lifecycle_versions"] != LIFECYCLE:
        raise ValueError("i14_profile_changed")
    repeat = plan["repeat_index"]
    if (repeat not in ((1, 2, 3) if suite == "boundary6" else (1,)) or plan["repeats"] != 1
            or plan["prescribed_repeats"] != (3 if suite == "boundary6" else 1)):
        raise ValueError("i14_repeat_changed")
    if ((plan["maximum_posts"], plan["maximum_tokens"]) != LIMITS[suite]
            or (plan["maximum_total_posts"], plan["maximum_total_tokens"]) != tuple(2 * n for n in LIMITS[suite])):
        raise ValueError("i14_budget_changed")
    expected = cohort(suite)
    if suite == "batch2":
        if plan["diagnostic_cases"] != expected:
            raise ValueError("i14_diagnostic_inputs_changed")
        ids = [case["id"] for case in expected]
        messages = sum(len(case["messages"]) for case in expected)
    else:
        actual = checked(Path(plan["bundle"]))
        if actual != expected or actual["sha256"] != plan["bundle_sha256"]:
            raise ValueError("i14_frozen_cohort_changed")
        ids = expected["case_ids"]
        messages = sum(len(case["messages"]) for case in expected["cases"].values())
    root = Path(plan["output"])
    if (plan["case_ids"] != ids or plan["schedule"] != schedule(root, ids, repeat)
            or plan["expected_messages"] != 2 * messages or plan["expected_conversations"] != 2 * len(ids)
            or plan["arm_ledgers"] != {arm: str(root / arm / "budget.json") for arm in ARMS}
            or plan["campaign_root"] != str(root.parent) or plan["concurrency"] != 2):
        raise ValueError("i14_population_ledger_or_concurrency_changed")
    if plan["configuration"] != {"model": "deepseek-v4-flash", "provider": "official_deepseek", "thinking": "disabled",
            "temperature": 0, "entry": "i11", "pc1": True, "n1": False, "connection_reuse": True}:
        raise ValueError("i14_model_configuration_changed")
    return plan


def arm_plan(plan, arm):
    if arm not in ARMS:
        raise ValueError("unknown_i14_arm")
    return {**plan, "ledger": plan["arm_ledgers"][arm]}
