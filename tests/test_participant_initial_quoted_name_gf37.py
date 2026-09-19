"""GF37 first-turn quote wrappers; model-returned literal values stay literal."""
from copy import deepcopy

import pytest

from gmagent.group_formation.participant_names import extract_name, mask_name_values
from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_operations import fixture_context
from scripts.evaluate_participant_conversations import _seed

WRAPPERS = [("“", "”"), ("「", "」"), ("‘", "’"), ('"', '"'),
            ("'", "'"), ("《", "》"), ("『", "』")]


@pytest.fixture
def service(tmp_path):
    return ParticipantFormationService(IntegrationStore(tmp_path / "parser.sqlite3"))


@pytest.mark.parametrize("opening,closing", WRAPPERS)
def test_explicit_initial_name_unwraps_one_recognized_pair_and_keeps_purpose(
        opening, closing, service):
    text = f"另外开一个建群草稿，用途是讨论下周排班，群名叫{opening}周排班{closing}"
    info = extract_name(text)
    assert info.value == "周排班"
    assert info.values[0].quoted is True
    assert text[info.values[0].start:info.values[0].end] == opening + "周排班" + closing
    context, _, _ = fixture_context({"id": "gf37-initial-wrappers", "fixture": "start", "text": text})
    edit, complete = service.parse(context, None)
    assert complete is True and edit.action == "start"
    assert edit.display_name == "周排班" and edit.name_source == "explicit"
    assert edit.purpose == "讨论下周排班"
    assert not edit.add_references and not edit.remove_references
    assert edit.agent_policy is None


@pytest.mark.parametrize("outer,inner,expected", [
    (("“", "”"), ("『", "』"), "研讨『确认建群』效果"),
    (("『", "』"), ("“", "”"), "研讨“确认建群”效果"),
    (("「", "」"), ("『", "』"), "研讨『别删潘宁』效果"),
    (("『", "』"), ("「", "」"), "研讨「别删潘宁」效果"),
])
def test_outer_wrapper_does_not_strip_literal_inner_quotes(outer, inner, expected, service):
    text = f"建一个群，用途是讨论解析效果，群名叫{outer[0]}{expected}{outer[1]}"
    info = extract_name(text)
    assert info.value == expected
    masked = mask_name_values(text)
    assert len(masked) == len(text)
    assert expected not in masked and "确认建群" not in masked and "别删潘宁" not in masked
    context, _, _ = fixture_context({"id": "gf37-inner-quotes", "fixture": "start", "text": text})
    edit, complete = service.parse(context, None)
    assert complete and edit.action == "start"
    assert edit.display_name == expected and edit.name_source == "explicit"
    assert edit.purpose == "讨论解析效果"
    assert not edit.add_references and not edit.remove_references


@pytest.mark.parametrize("opening,closing", WRAPPERS)
def test_initial_name_wrapper_masks_embedded_clause_punctuation(opening, closing, service):
    name = "研发，值班；协调"
    text = f"建一个群，群名叫{opening}{name}{closing}，用途是讨论接口联调"
    context, _, _ = fixture_context({"id": "gf37-quoted-punctuation", "fixture": "start", "text": text})
    edit, complete = service.parse(context, None)
    assert complete and edit.action == "start"
    assert edit.display_name == name and edit.purpose == "讨论接口联调"
    assert not edit.add_references and not edit.remove_references


def test_unclosed_new_quote_pair_does_not_save_partial_name_or_tail_operations(service):
    text = "建一个群，群名叫『周排班，移除潘宁"
    info = extract_name(text)
    assert info.error == "name_length"
    context, _, _ = fixture_context({"id": "gf37-unclosed-name", "fixture": "start", "text": text})
    edit, complete = service.parse(context, None)
    assert complete and edit.action == "clarify"
    assert edit.display_name is None and not edit.remove_references


@pytest.mark.parametrize("value", ["『周排班』", "“周排班”", "「周排班」", "《周排班》"])
def test_model_proposed_literal_wrapper_is_not_reparsed_or_unwrapped(value, tmp_path, monkeypatch):
    # Deliberately retain a legal model value even if a human-language gold
    # would omit these framing quotes. Execution fidelity is not accuracy.
    text = "群名叫" + value
    context, drafts, resolver = fixture_context({
        "id": "gf37-model-literal", "fixture": "human", "text": text,
        "draftAgeSeconds": 0, "draftOverrides": {"pendingQuestions": [], "nameSource": "explicit"},
    })
    raw = {"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "set", "target": "name", "mode": None, "value": value, "evidence": text},
    ]}
    before = deepcopy(raw)
    edit, mode = compile_operations(raw, context, drafts, resolver)
    assert edit.action == "edit" and edit.display_name == value
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == before["ops"]
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "test")
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    service = ParticipantFormationService(IntegrationStore(tmp_path / "disposable.sqlite3"))
    _seed(service, context, drafts)
    # No second deterministic parse is authorized after a model proposal.
    monkeypatch.setattr(service, "parse", lambda *a, **k: pytest.fail("model value reparsed"))
    service.apply(context, edit, mode, draft_id=drafts[0].id, expected_revision=drafts[0].revision)
    saved = service.repository.load(context)
    assert saved.display_name == value and saved.name_source == "explicit"
    assert saved.purpose == drafts[0].purpose
    assert [p.directory_id for p in saved.participants] == [p.directory_id for p in drafts[0].participants]
    assert raw == before
