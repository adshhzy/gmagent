from copy import deepcopy

import pytest

from gmagent.group_formation.participant_generation_profiles import (
    CONTROL_BASELINE, CONTROL_V1, MEMBERS_BASELINE, MEMBERS_V1, generation_instructions,
)
from gmagent.group_formation.participant_operations import OPERATION_PROMPT, operation_instructions


def test_baseline_bytes_and_single_factor_clauses():
    assert generation_instructions(OPERATION_PROMPT) == OPERATION_PROMPT
    assert generation_instructions(OPERATION_PROMPT, "control_v1") == OPERATION_PROMPT.replace(CONTROL_BASELINE, CONTROL_V1)
    assert generation_instructions(OPERATION_PROMPT, "members_v1") == OPERATION_PROMPT.replace(MEMBERS_BASELINE, MEMBERS_V1)
    assert generation_instructions(OPERATION_PROMPT, "decisions_v1") == OPERATION_PROMPT.replace(CONTROL_BASELINE, CONTROL_V1).replace(MEMBERS_BASELINE, MEMBERS_V1)


@pytest.mark.parametrize("profile", ["control_v1", "members_v1", "decisions_v1"])
@pytest.mark.parametrize("dialogue", ["active", "paused"])
def test_profile_never_selects_semantics_from_user_words(profile, dialogue):
    texts = ["不要剔除潘宁", "只保留潘宁", "另建一个群", "今天的天气"]
    prompts = []
    for text in texts:
        payload = {"draftCount": 1, "drafts": [{"dialogue": dialogue}], "text": text}
        before = deepcopy(payload)
        prompts.append(operation_instructions(payload, decision_profile=profile))
        assert payload == before
    assert len(set(prompts)) == 1


def test_unreviewed_profile_combinations_and_changed_clause_fail_explicitly():
    with pytest.raises(ValueError, match="conflicting"):
        operation_instructions({}, lifecycle_profile="gf36_candidate", decision_profile="control_v1")
    with pytest.raises(ValueError, match="unsupported"):
        generation_instructions(OPERATION_PROMPT, "latest")
    with pytest.raises(ValueError, match="base_clause_changed"):
        generation_instructions(OPERATION_PROMPT.replace(CONTROL_BASELINE, "changed"), "control_v1")
