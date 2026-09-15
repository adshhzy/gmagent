"""A clear oracle cannot authorize every other quantity field."""
import pytest
from scripts.evaluate_participant_conversations import _cleared_state_fields, _OP_TO_STATE


@pytest.mark.parametrize("declared,wanted", [
    (["max_agents"], {"maxAgents", "maxAgentsSource"}),
    (["target_agents"], {"targetAgents"}),
    (["max_humans"], {"maxHumans"}),
    (["max_total_members"], {"maxTotalMembers"}),
    (["target_humans", "max_humans"], {"targetHumans", "maxHumans"}),
    ([], set()), (["purpose"], set()), ({"oneOf": ["max_agents"]}, set()),
])
def test_clear_scope_permits_only_gold_declared_field_and_its_source(declared, wanted):
    assert _cleared_state_fields({"fields": {"clearLimits": declared}}) == wanted
    assert "clearLimits" not in _OP_TO_STATE
