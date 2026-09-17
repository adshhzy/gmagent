"""Small single-arm registration adapter; no runtime or prompt overrides."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from experiments.independent_entry_i13 import profile as base
from experiments.independent_entry_i12 import profile as previous
from experiments.independent_entry_i11 import common
from experiments.independent_entry_i11.common import ROOT, BUNDLE, checked, file_hash, read, sealed

PARENT = "383a25b5"
ARMS = {"I13R1_PC1": "i11"}
LIFECYCLE = {"I13R1_PC1": "i13"}
LIMITS = {"main19": (260, 1800000), "heldout5": (50, 400000),
          "batch2": (20, 200000), "notice1": (16, 120000)}
COUNTS = {"main19": (19, 75), "heldout5": (5, 8), "batch2": (2, 5), "notice1": (1, 3)}
HERE = Path(__file__).resolve().parent
NOTICE = ROOT / "reports/INDEPENDENT_ENTRY_I13_NOTICE_PLAN_20260917_bundle.json"
NOTICE_ID = "diagnostic_running_first_notice_sequence"
SCHEMA = "independent-entry-i13r1-evaluation.1"


def sources():
    result = base.sources()
    paths = [NOTICE, ROOT / "docs/v696-lifecycle-i13r1-evaluation.md"]
    paths += list(HERE.glob("*.py")) + list((ROOT / "tests").glob("test_i13r1*.py"))
    result.update({str(path.resolve()): file_hash(path) for path in paths})
    return result


def notice_bundle():
    original = checked(NOTICE)
    result = deepcopy(original)
    result.pop("sha256")
    result["case_ids"] = [NOTICE_ID]
    for field in ("cases", "contracts", "clocks", "mandatory_effect_checks", "base_case_sha256"):
        result[field] = {key: value for key, value in result[field].items() if key == NOTICE_ID}
    for layer in result["calibration"]["layers"].values():
        layer.update(case_ids=[], cases=0, messages=0)
    result["candidate_notice_provenance"] = {"source": str(NOTICE), "source_sha256": original["sha256"],
        "case_contract_clock_changes": 0, "diagnostic_only_no_golden_score_claim": True}
    return sealed(result)


def cohort(suite):
    if suite == "main19":
        return checked(BUNDLE)
    if suite == "heldout5":
        return checked(base.OLD_HELDOUT)
    if suite == "notice1":
        return notice_bundle()
    return read(base.OLD_BATCH)["diagnostic_cases"]


def prepare(path, output, suite):
    if suite not in LIMITS:
        raise ValueError("unknown_i13r1_suite")
    delegate = "heldout5" if suite == "notice1" else suite

    def seal(payload):
        return sealed({**payload, "schema": SCHEMA, "suite": suite,
            "comparison": "Candidate-only I1.3r1 first attempts. Older arms are saved historical evidence, not fresh same-day controls.",
            "isolation": "In-memory synthetic replay; no external Agent/IM/dispatcher effects. No prompt overlays or runtime patches.",
            "cohort_note": "Existing frozen inputs and contracts reused exactly; historical tuning exposure exists, including notice1. Do not claim unseen data.",
            "historical_comparison": {"previous_I13": str(ROOT / "reports/INDEPENDENT_ENTRY_I13_MAIN19_RESULT_20260917.json"),
                "I12": "saved same-case intersection", "Aug28_best": "saved same-case intersection", "Sep12_CAL": "saved same-case intersection"},
            "score_contract": "main19/heldout5 original gold unchanged. batch2 and notice1 are diagnostics, not golden accuracy.",
            "expected_conversations": COUNTS[suite][0], "expected_messages": COUNTS[suite][1]})

    limits = {**LIMITS, delegate: LIMITS[suite]}
    with patch.multiple(previous, PARENT=PARENT, ARMS=ARMS, LIFECYCLE=LIFECYCLE,
            LIMITS=limits, registration_sources=sources, sealed=seal,
            heldout_bundle=lambda: cohort(suite), batch_cases=lambda: cohort("batch2")):
        return previous.prepare(path, output, delegate)


def validate(path):
    plan = checked(path)
    with patch.object(common, "PARENT", PARENT):
        common.validate_sources(plan)
    suite = plan["suite"]
    if suite not in LIMITS or plan["schema"] != SCHEMA:
        raise ValueError("not_registered_i13r1_profile")
    if (plan["arms"] != ARMS or plan["lifecycle_versions"] != LIFECYCLE or plan["repeats"] != 1
            or (plan["maximum_posts"], plan["maximum_tokens"]) != LIMITS[suite]):
        raise ValueError("i13r1_profile_or_budget_changed")
    config = {"model": "deepseek-v4-flash", "provider": "official_deepseek", "thinking": "disabled",
        "temperature": 0, "entry": "i11", "pc1": True, "n1": False}
    if plan["configuration"] != config or "running_prompt_overlays" in plan:
        raise ValueError("i13r1_runtime_configuration_changed")
    wanted = cohort(suite)
    if suite == "batch2":
        if plan["diagnostic_cases"] != wanted:
            raise ValueError("i13r1_diagnostic_inputs_changed")
        ids = [case["id"] for case in wanted]
        messages = sum(len(case["messages"]) for case in wanted)
    else:
        actual = checked(Path(plan["bundle"]))
        if actual != wanted or actual["sha256"] != plan["bundle_sha256"]:
            raise ValueError("i13r1_frozen_cohort_changed")
        ids = wanted["case_ids"]
        messages = sum(len(wanted["cases"][cid]["messages"]) for cid in ids)
    if ((len(ids), messages) != COUNTS[suite]
            or (plan["expected_conversations"], plan["expected_messages"]) != COUNTS[suite]):
        raise ValueError("i13r1_population_changed")
    output = Path(plan["output"])
    schedule = [{"arm": "I13R1_PC1", "case_id": cid, "output": str(output / "I13R1_PC1" / f"c{index:02d}")}
        for index, cid in enumerate(ids, 1)]
    if plan["case_ids"] != ids or plan["schedule"] != schedule or plan["ledger"] != str(output / "budget.json"):
        raise ValueError("i13r1_schedule_or_ledger_changed")
    return plan
