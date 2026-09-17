"""Length-only generation hint; no output rewriting or relaxed validation."""
from copy import deepcopy
import json
import pytest
from pydantic import ValidationError

from gmagent.group_formation.participant_operations import (
    LONG_EVIDENCE_PROMPT, OPERATION_PROMPT, PENDING_RESOLUTION_PROMPT,
    operation_instructions, parse_operation_result,
)
from test_participant_operations import compile_one, fixture, operation


@pytest.mark.parametrize('length', [0, 40, 119, 120, 121, 400, 1000])
@pytest.mark.parametrize('pending', [False, True])
def test_hint_only_depends_on_source_length_not_language_or_proposed_action(length, pending):
    payload = {'text': '甲' * length, 'drafts': [{'pendingAmendments': [{'id': 'p'}] if pending else []}]}
    before = deepcopy(payload)
    expected = OPERATION_PROMPT + (PENDING_RESOLUTION_PROMPT if pending else '')
    if length > 120:
        expected += LONG_EVIDENCE_PROMPT
    assert operation_instructions(payload) == expected and payload == before
    assert len(LONG_EVIDENCE_PROMPT) < 100


def test_long_evidence_still_rejects_and_long_value_is_preserved(fixture):
    purpose = '研究数据库迁移成本和风险' * 12
    text = '用途改成' + purpose
    good = operation('set', text[:30], target='purpose', value=purpose)
    edit, _ = compile_one(fixture, text, [good])
    assert edit.purpose == purpose and edit.semantic_metrics['decisionAudit']['proposedOperations'] == [good]
    bad = dict(good, evidence=text)
    payload = dict(route='related', draft=1, ask=None, ops=[bad])
    original = deepcopy(payload)
    with pytest.raises(ValidationError):
        parse_operation_result(json.dumps(payload, ensure_ascii=False))
    assert payload == original
