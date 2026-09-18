"""Generation experiment/gold preflight, not a claim of model accuracy."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import operation_instructions, OPERATION_PROMPT, LIFECYCLE_CANDIDATE_PROMPT
from scripts.evaluate_participant_lifecycle_fixed import prepare, raw_score, wilson

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT/"group_formation_eval/lifecycle_fixed_gf36_20260918_v1.json").read_text(encoding="utf8"))


def test_forty_frozen_oracles_compile_without_writing():
    assert len(prepare(DATA["cases"])) == 40
    assert sum(c["repeats"]*3 for c in DATA["cases"]) == 495


@pytest.mark.parametrize("state", ["active", "paused"])
@pytest.mark.parametrize("text", ["继续建群", "另外建一个", "今天天气不错"])
def test_candidate_guidance_depends_only_on_state_and_is_opt_in(state, text):
    payload = {"draftCount": 1, "drafts": [{"dialogue": state}], "text": text}
    before = deepcopy(payload)
    assert LIFECYCLE_CANDIDATE_PROMPT in operation_instructions(payload, lifecycle_profile="gf36_candidate")
    assert LIFECYCLE_CANDIDATE_PROMPT not in operation_instructions(payload)
    if state == "active":
        assert operation_instructions(payload) == OPERATION_PROMPT
    assert payload == before


def test_extra_control_is_semantic_failure_even_when_json_is_valid():
    case = DATA["cases"][0]
    wrong = deepcopy(case["oracle"])
    wrong["ops"][0]["mode"] = "create"
    result = raw_score(json.dumps(wrong, ensure_ascii=False), case)
    assert not result["passed"] and result["unexpectedHighRiskControls"] == ["create"]


def test_extra_business_operation_cannot_hide_behind_expected_fields():
    case = DATA["cases"][0]
    wrong = deepcopy(case["oracle"])
    wrong["ops"].append({"op": "count", "target": "agent", "mode": "exact", "value": 2, "evidence": case["text"]})
    assert not raw_score(json.dumps(wrong, ensure_ascii=False), case)["passed"]


def test_interval_never_claims_population_certainty():
    assert wilson(10, 10)[0] < 1 and wilson(0, 10)[1] > 0
