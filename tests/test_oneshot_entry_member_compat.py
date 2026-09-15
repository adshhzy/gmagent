"""Offline author-directory compatibility; no semantic or policy broadening.

The frozen plain_poem bundle is read only for its original input directory and
message, not rewritten or used to reset state or change historical gold labels.
"""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from gmagent.application.action_orchestrator import build_validation_context, build_work_items
from gmagent.application.execution_envelope import execution_envelopes
from gmagent.oneshot_entry.runtime import apply_request
from gmagent.runtime.state_store import RuntimeStateStore
from test_oneshot_entry_runtime import _fixture


def _context(store, item, members, policy="auto_authorized"):
    store.set_formation_context(group_members=members, formation_policy=policy)
    return build_validation_context(
        store=store, message=item.message, batch_work_refs={}, group_members=members,
        formation_policy=policy, work_items=build_work_items(store),
    )


def _untyped_requester():
    store, item, context, request = _fixture()
    members = deepcopy(list(context.group_members))
    members[0] = {"id": "u1", "name": "小白", "role": "requester", "decision_authority": True}
    return store, item, _context(store, item, members), request


def _assert_success_and_restore(store, item, context, request, display):
    original = deepcopy(request)
    result = apply_request(request, item, store, context, store.snapshot)
    assert result["oneshot_entry_committed"] is True
    assert len(store.tasks) == len(store.agent_tasks) == 1
    task, envelope = next(iter(store.tasks.values())), store.agent_tasks[0]
    assert envelope["source_task_id"] == task["id"]
    assert envelope["source_task_revision"] == task["revision"]
    assert envelope["status"] == "ready_to_dispatch" and envelope["persistence"] == "durable"
    assert task["objective"] == envelope["objective"] == original["instruction"]
    assert task["oneshot_request"] == envelope["oneshot_request"] == original
    assert envelope["target_agent_id"] == original["agent_ref"]
    assert envelope["target_agent"] == display
    assert result["llm_proposal"] == store.llm_calls[-1]["llm_proposal"] == {"oneshot_request": original}
    assert request == item.oneshot_request == original
    assert store.decisions[-1]["should_speak"] is True
    assert store.decisions[-1]["message_draft"] == f"好的，任务已创建并进入待派发队列，将由{display}处理。"
    assert result["action_decision"] is None and result["model"]["action_arbiter_count"] == 0
    restored = RuntimeStateStore()
    restored.restore(result["snapshot"])
    assert restored.snapshot() == result["snapshot"]
    assert execution_envelopes(restored)[0]["source_work_refs"] == [f"task:{task['id']}"]
    duplicate = apply_request(request, item, restored, context, restored.snapshot)
    assert duplicate["duplicate"] is True and duplicate["merge_result"]["agent_tasks"] == []
    assert restored.snapshot() == result["snapshot"]


def _assert_rejected_unchanged(store, item, context, request, error):
    before, meta, original = store.snapshot(), deepcopy(item.meta), deepcopy(request)
    with pytest.raises(ValueError, match=error):
        apply_request(request, item, store, context, store.snapshot)
    assert store.snapshot() == before
    assert item.meta == meta and request == original
    assert store.tasks == {} and store.agent_tasks == [] and store.decisions == []


def test_frozen_plain_poem_untyped_requester_persists_exact_request_and_named_receipt():
    path = Path(__file__).resolve().parents[1] / "reports/NARROW_20260915_bundle.json"
    case = json.loads(path.read_text(encoding="utf-8-sig"))["cases"]["easy_one_shot_plain_poem"]
    members, message = deepcopy(case["group_members"]), case["messages"][0]
    author = next(member for member in members if member.get("name") == message["author"])
    assert "actorType" not in author and "actor_type" not in author
    assert author["role"] == "requester" and author["decision_authority"] is True
    store, item, _, request = _fixture(
        id=message["id"], author=message["author"], authorId=None,
        text=message["text"], timestamp=message["timestamp"],
    )
    request.update(instruction=message["text"], agent_ref="agent-content-writer",
                   capability_ids=["creative_writing"], evidence_message_ids=[message["id"]])
    item.oneshot_request = deepcopy(request)
    _assert_success_and_restore(store, item, _context(store, item, members), request, "文案创作助手")


@pytest.mark.parametrize("type_field", ["actor_type", "actorType"])
def test_explicit_human_author_casing_variants_still_accept(type_field):
    store, item, context, request = _untyped_requester()
    members = deepcopy(list(context.group_members))
    members[0][type_field] = "human"
    _assert_success_and_restore(store, item, _context(store, item, members), request, "写作助手")


@pytest.mark.parametrize("type_field", ["actor_type", "actorType"])
@pytest.mark.parametrize("actor_type", ["agent", "system", "unknown"])
def test_explicit_nonhuman_or_unknown_author_type_cannot_use_legacy_human_default(type_field, actor_type):
    store, item, context, request = _untyped_requester()
    members = deepcopy(list(context.group_members))
    members[0][type_field] = actor_type
    _assert_rejected_unchanged(store, item, _context(store, item, members), request, "EXECUTION_NOT_AUTHORIZED")


@pytest.mark.parametrize("case", ["no_authority", "unknown_author", "duplicate_author", "agent_suffix"])
def test_author_identity_and_authority_remain_closed_world(case):
    store, item, context, request = _untyped_requester()
    members = deepcopy(list(context.group_members))
    if case == "no_authority":
        members[0].update(role="member", decision_authority=False)
    elif case == "unknown_author":
        members = members[1:]
    elif case == "duplicate_author":
        members.append(deepcopy(members[0]))
    else:
        members[0]["name"] = "RequesterAgent"
    _assert_rejected_unchanged(store, item, _context(store, item, members), request, "EXECUTION_NOT_AUTHORIZED")


@pytest.mark.parametrize("policy", ["assisted", "manual"])
def test_confirmation_required_policy_still_rejects_authorized_untyped_requester(policy):
    store, item, context, request = _untyped_requester()
    context = _context(store, item, list(context.group_members), policy)
    _assert_rejected_unchanged(store, item, context, request, "EXECUTION_NOT_AUTHORIZED")


@pytest.mark.parametrize("explicit_human", [False, True])
def test_false_flag_with_requester_role_preserves_existing_positive_role_authority(explicit_human):
    store, item, context, request = _untyped_requester()
    members = deepcopy(list(context.group_members))
    members[0]["decision_authority"] = False
    if explicit_human:
        members[0]["actorType"] = "human"
    _assert_success_and_restore(store, item, _context(store, item, members), request, "写作助手")


@pytest.mark.parametrize("case", ["untyped_agent_suffix", "human", "system", "unknown", "duplicate", "missing"])
def test_author_compatibility_does_not_relax_selected_agent_type_or_identity(case):
    store, item, context, request = _untyped_requester()
    members = deepcopy(list(context.group_members))
    if case == "untyped_agent_suffix":
        members[1].pop("actorType")
        members[1]["name"] = "WriterAgent"
    elif case == "duplicate":
        members.append(deepcopy(members[1]))
    elif case == "missing":
        members = members[:1]
    else:
        members[1]["actorType"] = case
    _assert_rejected_unchanged(store, item, _context(store, item, members), request, "AGENT_NOT_IN_DIRECTORY")


def test_untyped_author_compatibility_never_supplies_missing_target_capability():
    store, item, context, request = _untyped_requester()
    request["capability_ids"] = ["not_in_directory"]
    _assert_rejected_unchanged(store, item, context, request, "CAPABILITY_NOT_AVAILABLE")
