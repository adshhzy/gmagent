"""Opt-in participant drafts. This is not the legacy Agent recommendation schema.

The first release resolves explicitly named humans in the host supplied roster.
It never treats an LLM-produced identifier as a platform identity.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
import os
import re
import time
from typing import Any, Literal

from pydantic import Field, PrivateAttr, StrictInt

from ..model_catalog import DEFAULT_GM_MODEL
from ..structured_llm import run_structured_skill
from .schema import FormationModel, GroupRecommendationResponse, GroupBrief
from .participant_names import (extract_name, mask_name_values, name_command_blocked,
    name_suggestion_requested, suggested_name, purpose_without_name, MAX_NAME_LENGTH)


class Participant(FormationModel):
    kind: Literal["human", "agent"] = "human"
    directory_id: str
    display_name: str
    required: bool = True
    source: Literal["requester", "named", "directory_role", "selected_recommendation"] = "named"
    reason: str = ""
    source_references: list[str] = Field(default_factory=list)
    resolution_status: Literal["resolved"] = "resolved"
    invitation_status: Literal[
        "not_sent", "added", "invited", "pending_acceptance", "denied", "failed", "unknown"
    ] = "not_sent"


class ParticipantDraft(FormationModel):
    schema_version: Literal["participant-draft/1", "participant-draft/2"] = "participant-draft/2"
    id: str
    tenant_id: str
    platform: str
    origin_group_key: str
    requester_id: str
    preceding_agent_session_id: str | None = None
    purpose: str
    display_name: str = "新建协作群"
    name_source: Literal["legacy", "default", "explicit", "suggested"] = "legacy"
    revision: int = 1
    status: Literal["draft", "needs_input", "ready", "cancelled", "created", "blocked"] = "draft"
    participants: list[Participant] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)
    unresolved: list[dict[str, Any]] = Field(default_factory=list)
    max_humans: int | None = Field(default=None, ge=1, le=10000)
    max_total_members: int | None = Field(default=None, ge=1, le=10000)
    agent_policy: Literal["not_requested", "forbidden", "requested"] = "not_requested"
    max_agents: int = Field(default=3, ge=0, le=8)
    # Missing provenance in saved v1/v2 drafts is never guessed from the number.
    max_agents_source: Literal["legacy", "default", "explicit"] = "legacy"
    target_agents: int | None = Field(default=None, ge=0, le=8)
    agent_target_policy: Literal["legacy", "ordinary", "strict"] = "legacy"
    agent_target_history: list[dict[str, Any]] = Field(default_factory=list)
    target_humans: int | None = Field(default=None, ge=1, le=10000)
    target_total_members: int | None = Field(default=None, ge=1, le=10000)
    agent_request: str = ""
    agent_recommendation: GroupRecommendationResponse | None = None
    selected_agent_ids: list[str] = Field(default_factory=list)
    selected_agent_recommendation_id: str | None = None
    agent_selection_mode: Literal["proposal", "custom"] = "proposal"
    manual_agent_brief: GroupBrief | None = None
    member_edit_receipt: dict[str, Any] | None = None
    custom_agent_summary: dict[str, Any] | None = None
    agent_recommendation_error: str | None = None
    issues: list[str] = Field(default_factory=list)
    parser_mode: str = "deterministic"
    execution_mode: str = "disabled"
    group_key: str | None = None
    external_group_id: str | None = None
    pending_questions: list[dict[str, Any]] = Field(default_factory=list)
    pending_requirements: list[dict[str, Any]] = Field(default_factory=list)
    dialogue_state: Literal["active", "paused"] = "active"
    last_related_at: float = 0
    continuation_window_seconds: int = 180
    source_message_ids: list[str] = Field(default_factory=list)
    routing_trace: dict[str, Any] = Field(default_factory=dict)
    operation_notice: str | None = None

    @property
    def agent_limit(self) -> int:
        """Effective hard cap; max_agents remains the compatible default size."""
        return 8 if self.max_agents_source == "default" else self.max_agents


class PendingResolution(FormationModel):
    requirement_id: str = Field(min_length=1, max_length=100)
    operation_indices: list[StrictInt] = Field(min_length=1, max_length=8)
    mode: Literal["complete", "partial"]
    revision: StrictInt = Field(ge=1)
    source_digest: str = Field(min_length=64, max_length=64)
    evidence: str = Field(min_length=1, max_length=120)


class ParticipantEdit(FormationModel):
    # Execution preparation diagnostics are not part of the semantic proposal.
    # Keep model_dump() and decisionAudit immutable across recommendation work.
    _recommendation_failure: dict[str, Any] | None = PrivateAttr(default=None)
    action: Literal["start", "edit", "show", "pause", "clarify", "cancel", "confirm", "ignore", "query"]
    add_references: list[str] = Field(default_factory=list, max_length=30)
    remove_references: list[str] = Field(default_factory=list, max_length=30)
    display_name: str | None = None
    name_source: Literal["explicit", "suggested"] | None = None
    purpose: str | None = Field(default=None, max_length=2000)
    target_draft_id: str | None = None
    selection_evidence: str | None = Field(default=None, max_length=300)
    max_humans: int | None = Field(default=None, ge=1, le=10000)
    max_total_members: int | None = Field(default=None, ge=1, le=10000)
    agent_policy: Literal["not_requested", "forbidden", "requested"] | None = None
    max_agents: int | None = Field(default=None, ge=0, le=8)
    selected_agent_proposal: int | None = Field(default=None, ge=1, le=5)
    refresh_agents: bool = False
    clarification_reason: str | None = Field(default=None, max_length=300)
    target_agents: int | None = Field(default=None, ge=0, le=8)
    target_humans: int | None = Field(default=None, ge=1, le=10000)
    target_total_members: int | None = Field(default=None, ge=1, le=10000)
    clear_limits: list[str] = Field(default_factory=list)
    recommendation_mode: Literal["first", "more", "refresh"] | None = None
    max_recommendations: int | None = Field(default=None, ge=1, le=5)
    query_kind: str | None = None
    query_proposals: list[int] = Field(default_factory=list)
    query_after_edit: bool = False
    defer_creation: bool = False
    confirm_after_edit: bool = False
    discard_pending_requirement: bool = False
    withdraw_requirement_ids: list[str] = Field(default_factory=list)
    pending_resolutions: list[PendingResolution] = Field(default_factory=list, max_length=8)
    semantic_operations: list[dict[str, Any]] = Field(default_factory=list)
    semantic_metrics: dict[str, Any] = Field(default_factory=dict)


_QUANTITY_FIELDS = (("max_agents", "target_agents"), ("max_humans", "target_humans"),
                    ("max_total_members", "target_total_members"))


def _edit_shape_valid(edit):
    """Objective action/field contract; no control may silently swallow writes."""
    writes = ("add_references", "remove_references", "display_name", "name_source", "purpose",
              "max_humans", "max_total_members", "agent_policy", "max_agents", "selected_agent_proposal",
              "refresh_agents", "target_agents", "target_humans", "target_total_members", "clear_limits",
              "recommendation_mode", "max_recommendations", "discard_pending_requirement", "withdraw_requirement_ids",
              "pending_resolutions")
    defaults = ParticipantEdit(action="edit")
    changed = {field for field in writes if getattr(edit, field) != getattr(defaults, field)}
    if edit.action not in {"edit", "start"} and changed:
        return False
    if edit.confirm_after_edit and edit.action != "edit":
        return False
    if edit.query_after_edit and (edit.action != "edit" or edit.confirm_after_edit):
        return False
    if edit.defer_creation and (edit.action not in {"edit", "query", "show"} or edit.confirm_after_edit):
        return False
    if edit.discard_pending_requirement and (changed != {"discard_pending_requirement"}
                                            or edit.confirm_after_edit or edit.query_after_edit):
        return False
    if edit.withdraw_requirement_ids and (changed != {"withdraw_requirement_ids"}
                                          or edit.confirm_after_edit or edit.query_after_edit):
        return False
    if edit.pending_resolutions and (edit.action != "edit" or edit.confirm_after_edit
                                    or edit.defer_creation or edit.withdraw_requirement_ids
                                    or edit.discard_pending_requirement):
        return False
    return True


class _QuantityConflict(ValueError):
    """A complete declared edit cannot satisfy the persisted quantity contract."""

    def __init__(self, target, goal, cap):
        super().__init__("participant_quantity_conflict")
        self.details = {"target": target, "goal": goal, "cap": cap}


def _project_quantities(prior, edit):
    """Project fields exactly as declared; clearing a ceiling never clears a goal."""
    allowed = {field for pair in _QUANTITY_FIELDS for field in pair}
    if any(field not in allowed or getattr(edit, field) is not None for field in edit.clear_limits):
        # There is no protocol ordering that permits clear-and-set on the same
        # edit field. Reject unknown or conflicting fields, never ignore them.
        raise ValueError("participant_quantity_edit_conflict")
    if edit.action == "start":
        prior = None
    projected = {}
    for maximum, target in _QUANTITY_FIELDS:
        cap = getattr(edit, maximum)
        if cap is None:
            cap = (prior.agent_limit if prior else 8) if maximum == "max_agents" else getattr(prior, maximum, None)
        if maximum in edit.clear_limits:
            cap = 8 if maximum == "max_agents" else None
        goal = getattr(edit, target)
        if goal is None:
            goal = getattr(prior, target, None)
        if target in edit.clear_limits:
            goal = None
        projected[maximum], projected[target] = cap, goal
    return projected


def _validate_quantities(projected):
    for maximum, target in _QUANTITY_FIELDS:
        cap, goal = projected[maximum], projected[target]
        if cap is not None and goal is not None and goal > cap:
            raise _QuantityConflict(target, goal, cap)


def _quantity_rejection(edit, conflict):
    """Record rejection, not a replacement success; the input edit stays intact."""
    details = conflict.details
    label = {"target_agents": "Agent", "target_humans": "真人", "target_total_members": "总成员"}[details["target"]]
    metrics = deepcopy(edit.semantic_metrics)
    metrics.update(rejectionCode="count", stateConflict=True, quantityConflict=details)
    audit = metrics.get("decisionAudit")
    if isinstance(audit, dict):
        audit.update(outcome="rejected", effectiveOperations=[])
    else:
        # Direct API/card/shortcut fields are not an LLM proposal. Preserve only
        # explicit quantities as nonexecuting diagnostics; pending tracking must
        # still prove the source text before retaining a natural-language request.
        fields = {field for pair in _QUANTITY_FIELDS for field in pair}
        rejected = {field: getattr(edit, field) for field in sorted(fields)
                    if getattr(edit, field) is not None}
        if edit.clear_limits:
            rejected["clear_limits"] = list(edit.clear_limits)
        metrics["quantityStateRejectedEdit"] = rejected
        excluded = fields | {"action", "clear_limits", "target_draft_id", "semantic_metrics", "semantic_operations",
                             "refresh_agents"}
        metrics["quantityStateRejectedEditHasOtherChanges"] = (
            edit.action not in {"edit"}
            or edit.model_dump(exclude=excluded) != ParticipantEdit(action="edit").model_dump(exclude=excluded))
    return ParticipantEdit(action="clarify", semantic_metrics=metrics,
        clarification_reason=(f"{label}目标为{details['goal']}，上限为{details['cap']}，两项要求冲突。"
            "请明确调整目标或上限；如不再要求精确人数，请明确撤回该目标。本轮未修改或建群。"))


def participant_edit_output_schema():
    """Strict tool providers require every property, using null for unset values."""
    schema = ParticipantEdit.model_json_schema(by_alias=True)
    schema["required"] = list(schema["properties"])
    schema["additionalProperties"] = False
    for field in schema["properties"].values():
        field.pop("default", None)
        field.pop("title", None)
    return schema


def parse_participant_edit(raw):
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return ParticipantEdit.model_validate(payload)
    # Some tool providers emit the string "null" for nullable scalars even in
    # strict mode. Canonicalize only that representation, never infer values.
    for name, field in ParticipantEdit.model_fields.items():
        if field.default is None:
            for key in {name, field.alias or name}:
                if payload.get(key) == "null":
                    payload[key] = None
    return ParticipantEdit.model_validate(payload)


_START = re.compile(r"(?:帮忙|帮我|请|麻烦|我要|我想|给我|把|拉|创建|新建|组建|建个|建一个).{0,100}(?:建.{0,20}群|拉.{0,20}群|创建.{0,20}群|组建.{0,20}群)|^(?:建|拉|创建|组建).{0,30}群|"
                    r"^(?:(?:请|麻烦|帮我|帮忙)\s*)?(?:另外|另行|重新|再|另)\s*(?:(?:帮我|帮忙|给我|请)\s*)?(?:建|创建|新建|组建|拉|开).{0,30}群", re.I)
_NON_ACTION = re.compile(r"不要.{0,15}(?:建|拉).{0,15}群|别.{0,10}建群|不(?:用|需要|想|要).{0,10}建群|怎么|如何|假如|如果|假设|以后|明天再|下周再|他说|她说|比如|例如|[“\"「]", re.I)
_AGENT = re.compile(r"agent|智能体|机器人|助手", re.I)
_NO_AGENT = re.compile(r"(?:不要|不加|不用|不需要|无需).{0,5}(?:agent|智能体|机器人|助手)|只(?:拉|要|加)真人|纯真人", re.I)
_CONFIRM = re.compile(r"^(?:请)?(?:确认建群|确认并建群|就按这个建群|按这个名单建群|创建这个群|名单没问题[，, ]*(?:建吧|建群)|就这些[，, ]*建群)[。！! ]*$")
_BARE_CREATE = re.compile(r"^(?:请)?(?:建群|建吧|创建吧)[。！! ]*$")
_CANCEL = re.compile(r"^(?:请)?(?:取消建群|不建了|取消这个群|取消本次建群)[。！! ]*$")
_RESUME = re.compile(r"(?:回到|继续|返回).{0,8}建群|查看.{0,8}(?:名单|建群)")
_EDIT = re.compile(r"拉|加入|加上|邀请|去掉|移除|不要|改为|改成|上限|最多|只要|只留|改名|群名|成员|名单|人选|推荐|方案|选择|预算|联网|费用|成本|Agent|智能体|机器人", re.I)
_EXISTING_INVITE = re.compile(r"进群|入群|拉进|拉到|加入.{0,10}(?:这个|当前|现有)群")
_AGENT_SELECTION = re.compile(r"^(?:请)?(?:选择|选|用|采用|就用)(?:方案|第)?\s*0?([1-5一二三四五])(?:个|套)?\s*(?:Agent\s*)?(?:方案)?[。！! ]*$|^第?0?([1-5一二三四五])(?:个|套)(?:Agent)?(?:方案)?就行[。！! ]*$", re.I)
_PURPOSE = re.compile(r"^(?:\d+[)）.、]\s*)?(?:群用途|用途|建群目的|这个群(?:主要)?用于)(?:是|为|改为|改成|：|:)?\s*(.{1,500}?)[。！! ]*$")


def _initial_purpose(text):
    """Extract a purpose suffix, never a name or invitation instruction."""
    match = re.search(r"(?:建|创建|组建|拉)(?:一个|个)?群\s*(?:(?:去|来|用于|用来|为了)\s*|(?=讨论|研讨|研究|聊|分析|复盘|协调|跟进|解决))(.+)", text)
    if not match or _NON_ACTION.search(text):
        return None
    purpose = match[1].strip()
    if re.search(r"拉上|邀请|加入|移除|去掉|群名|上限|确认建群", purpose):
        return None
    return purpose


def _purpose_missing(draft):
    # A generic title is not evidence of a missing business purpose.
    return not draft.purpose.strip() or bool(re.fullmatch(
        r"(?:(?:请|麻烦|帮忙|帮我|我想|我要|给我|另外|再|另|新)\s*)*(?:建|创建|组建|拉|开)(?:一个|个)?群(?:吧|呀|呗)?[。！! ]*",
        re.sub(r"[…\s]", "", purpose_without_name(draft.purpose))))
_PAUSE = re.compile(r"^(?:请)?(?:暂停建群|先暂停建群|建群(?:这事|这件事)?先暂停|先不建了|建群(?:这事|这件事)?先放一放)(?:吧)?[。！! ]*$")
# A lifecycle-prefixed utterance may contain further instructions. It must not
# become a fresh request merely because its first word happens to be “建群”.
_LIFECYCLE = re.compile(r"^(?:请|那)?(?:建群(?:这事|这件事)?(?:先|暂时)?(?:暂停|放一放|缓缓|别建|不建)|(?:暂停|继续|恢复|回到|返回|取消).{0,8}建群)")
_QUANTITY_TOKEN = re.compile(r"[0-9零〇一二两三四五六七八九十百千]+\s*(?:个|位|人|套)(?:\s*(?:Agent|智能体|机器人|助手|方案))?|(?:Agent|智能体|机器人|真人|人数|上限|最多|至少|总共|一共|方案)\s*(?:就|先|还是|配|用|放)*\s*[0-9零〇一二两三四五六七八九十百千]+", re.I)
_ROSTER_OBJECT = r"(?:(?:当前|现在|目前|这个群|这份|我的)的?)?(?:真人(?:成员)?名单|人类(?:成员)?名单|群成员名单|成员名单|群名单|建群名单|最终名单|名单|真人成员|人类成员|成员|人选|草稿)"
_ROSTER_POLITE = r"(?:(?:请|麻烦|帮我|给我|让我|我想|我只想|先|只|就|再|也)\s*)*"
_ROSTER_VIEW = re.compile(_ROSTER_POLITE + r"(?:查看|看一下|看一眼|看看|看下|列一下|列出来|列出|核对一下)\s*(?P<object>" + _ROSTER_OBJECT + r")?(?:就好|就行|即可)?")
_ROSTER_PROTECT = re.compile(
    r"(?:" + _ROSTER_OBJECT + r"(?:先|暂时)?(?:别动|不动|不要动|不用动|别改|不改|不调整|保持不变|维持不变)|"
    r"(?:先|暂时)?(?:别动|不动|不要动|不用动|别改|不改|不调整)" + _ROSTER_OBJECT + r")")
_ROSTER_WHO = re.compile(_ROSTER_POLITE + _ROSTER_OBJECT + r"(?:里|中|里面)?(?:目前|现在|当前)?(?:是|有|还有|都有|都还有)?(?:谁|哪些人|哪几个人)(?:呢|啊|呀)?")
_ROSTER_MEMBERSHIP = re.compile(r"(?P<references>.+?)(?:(?:现在|目前|都|还|也|已经))*"
    r"(?P<relation>是不是在|是否在|在不在|有没有在|在|不在)" + _ROSTER_OBJECT + r"(?:里|中|里面)?(?P<question>吗|么|呢)?")


def _readonly_roster_query(text, *, references=(), draft_address=()):
    """Prove every clause is a roster query or an explicit no-change qualifier.

    This recognizes a small semantic class, not arbitrary conversational text.
    No unmatched tail, implicit mutation, quoted request or unknown name is
    discarded. Failure means defer the entire utterance to the operation LLM.
    """
    from .participant_quantities import status_query
    if status_query(text):
        return True
    clauses = [part.strip() for part in re.split(r"[，,；;。！？!?\n]", text) if part.strip()]
    if not clauses or len(clauses) > 5:
        return False
    query = anchored = False
    for clause in clauses:
        if clause in draft_address:
            continue
        if _ROSTER_PROTECT.fullmatch(clause) or re.fullmatch(
                r"(?:他们|她们)(?:两个|几个)?(?:先|暂时)?(?:别动|不动|保持不变)", clause):
            anchored = True
            continue
        view = _ROSTER_VIEW.fullmatch(clause)
        if view:
            query = True
            anchored = anchored or bool(view["object"])
            continue
        if _ROSTER_WHO.fullmatch(clause):
            query = anchored = True
            continue
        if re.fullmatch(r"(?:目前|现在|当前)(?:都|还)?有(?:哪几个|哪些)人", clause):
            query = anchored = True
            continue
        selected_identity = re.fullmatch(r"(?:目前|现在|当前)名单里(?:面)?是(?:哪位|哪个)(.+)", clause)
        if selected_identity and selected_identity[1] in references:
            query = anchored = True
            continue
        membership = _ROSTER_MEMBERSHIP.fullmatch(clause)
        if membership and (membership["question"] or membership["relation"] not in {"在", "不在"}):
            names = [name.strip().lstrip("@") for name in re.split(r"、|以及|还有|和|及", membership["references"])]
            if names and all(name in references for name in names):
                query = anchored = True
                continue
        return False
    return query and anchored


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:28]


class RosterPeopleResolver:
    """Trusted host roster port; no cross-group enumeration or guessed IDs."""

    @staticmethod
    def _identity_labels(member, name, labels):
        """Project identity aliases from the host, not a guessed person directory.

        A recognised job label can precede or follow the name. Unknown layouts
        retain the legacy name-first convention; never alias both sides blindly.
        Explicit aliases/personName support layouts that cannot be inferred.
        """
        metadata = member.get("metadata") or {}
        explicit = member.get("aliases") or []
        aliases = [a.strip() for a in explicit if isinstance(a, str) and a.strip()] if isinstance(explicit, list) else []
        for field in ("personName", "realName", "fullName"):
            value = metadata.get(field)
            if isinstance(value, str) and value.strip():
                aliases.append(value.strip())
        role_words = {"仓配", "仓储", "物流", "运营", "客服", "财务", "供应链", "采购", "销售",
                      "研发", "产品", "测试", "品控", "品牌", "设计", "法务", "人事", "行政", "市场", "SRE", "QA"}
        def is_role(value):
            return (value in labels or value in role_words
                    or bool(re.fullmatch(r".{1,18}(?:负责人|工程师|工程|架构|运营|总监|经理|主管|支持)", value)))
        parts = [p.strip() for p in re.split(r"[-－]", name, maxsplit=1)]
        if len(parts) == 2 and all(parts):
            left, right = parts
            if is_role(left):
                labels.append(left)
                if not is_role(right):
                    aliases.append(right)
            else:
                aliases.append(left)
                labels.append(right)
        else:
            aliases.append(re.split(r"[（(]", name)[0].strip())
        return aliases

    def candidates(self, context) -> list[dict[str, Any]]:
        seen = set()
        result = []
        for member in context.group_members:
            metadata = member.get("metadata") or {}
            if metadata.get("directoryVisible") is False or metadata.get("canInvite") is False:
                continue
            if not set(metadata.get("requiredPermissions") or []).issubset(context.requester_permissions):
                continue
            identifier = str(member.get("id") or "")
            if not identifier or identifier in seen or (member.get("actorType") or member.get("actor_type") or "human") != "human":
                continue
            seen.add(identifier)
            name = str(member.get("displayName") or member.get("name") or identifier)
            labels = list(member.get("roles") or []) + [str(member.get("role") or ""), str(metadata.get("role") or "")]
            labels.extend(str(v) for v in (metadata.get("jobTitle"), metadata.get("department")) if v)
            aliases = list(dict.fromkeys([identifier, name, *self._identity_labels(member, name, labels)]))
            result.append({"id": identifier, "displayName": name, "aliases": aliases,
                           "roleLabels": labels, "projects": metadata.get("projects") or []})
        return result

    def resolve(self, reference: str, context) -> list[dict[str, Any]]:
        people = self.candidates(context)
        exact = [item for item in people if reference.lstrip("@") in item["aliases"]]
        if exact:
            return exact
        query = self.role_query(reference)
        if not query:
            return []
        role, project = query
        aliases = {"财务": {"财务", "finance"}, "供应链": {"供应链", "supply_owner"},
            "门店运营": {"门店运营", "store_owner"}, "品控": {"品控", "品控合规", "compliance_owner"},
            "品牌": {"品牌", "brand"}, "销售": {"销售", "sales"}, "研发": {"研发", "engineering"},
            "产品": {"产品", "product"}, "测试": {"测试", "qa"}}
        labels = aliases.get(role, {role})
        return [{**p, "matchedRole": reference} for p in people
                if labels.intersection(p["roleLabels"]) and (not project or project in p["projects"])]

    @staticmethod
    def role_query(reference):
        match = re.fullmatch(r"(?:(.{1,40})项目的)?(?:负责)?(财务|供应链|门店运营|品控|品牌|销售|研发|产品|测试)(?:的)?(?:同事|负责人|人员)", reference)
        return (match[2], match[1]) if match else None

    @staticmethod
    def mentions_role(text):
        return bool(re.search(r"(?:财务|供应链|门店运营|品控|品牌|销售|研发|产品|测试)(?:的)?(?:同事|负责人|人员)", text))


from .participant_repository import ParticipantDraftRepository


class ParticipantFormationService:
    def __init__(self, store, *, registrar=None, resolver=None, agent_resolver=None, source_text_lookup=None):
        self.repository = ParticipantDraftRepository(store)
        self.resolver = resolver or RosterPeopleResolver()
        self.registrar = registrar
        self.agent_resolver = agent_resolver
        self.source_text_lookup = source_text_lookup
        self.continuation_metrics = {"llmCalls": 0, "llmMs": 0, "unrelated": 0, "timeouts": 0, "errors": 0, "fastPath": 0,
                                     "inputTokens": 0, "outputTokens": 0, "usageSamples": 0, "rejectedOperations": 0}

    def claims(self, context) -> bool:
        if context.requester_type != "human":
            return False
        text = mask_name_values(context.text).strip()
        draft = self.repository.load(context)
        active = draft and draft.status not in {"created", "cancelled"}
        if active and (_PURPOSE.fullmatch(text) or _PAUSE.fullmatch(text)):
            return True
        if _CANCEL.fullmatch(text) or _CONFIRM.fullmatch(text):
            return bool(draft)
        if _NON_ACTION.search(text):
            return False
        if active and draft.agent_recommendation and _AGENT_SELECTION.fullmatch(text):
            return True
        if active and (_RESUME.search(text) or _EDIT.search(text)):
            return True
        if active and draft.unresolved and self.resolver.resolve(text, context):
            return True
        if not _START.search(text):
            return False
        # Agent-only, human-only and mixed requests share one draft lifecycle.
        return True

    @staticmethod
    def is_new_request(context):
        text = re.sub(r"\s+", "", mask_name_values(context.text))
        return bool(_START.search(text) and not _EXISTING_INVITE.search(text)
                    and not _CONFIRM.fullmatch(text))

    def _mentioned(self, text, context):
        names = []
        for person in self.resolver.candidates(context):
            for alias in sorted(person["aliases"], key=len, reverse=True):
                if len(alias) >= 2 and alias in text:
                    names.append(alias)
                    break
        return list(dict.fromkeys(names))

    def parse(self, context, draft) -> tuple[ParticipantEdit, bool]:
        from .participant_quantities import answer_operation
        from .participant_operations import _integer, compile_operations
        answer = answer_operation(context, draft, _integer)
        if answer is not None:
            edit, _ = compile_operations({"route":"related", "draft":1, "ask":None, "ops":[answer]},
                                         context, [draft], self.resolver)
            return edit, True
        from .participant_recovery import withdrawal_ids
        withdrawn = withdrawal_ids(context.text, draft)
        if withdrawn is not None:
            if withdrawn:
                return ParticipantEdit(action="edit", target_draft_id=draft.id, withdraw_requirement_ids=withdrawn), True
            return ParticipantEdit(action="clarify", clarification_reason="未找到指定的待处理要求，请核对最新卡片的编号；未撤回其他要求。"), True
        names = extract_name(context.text)
        text = mask_name_values(context.text).strip()
        from .participant_member_evidence import removal_denied
        if removal_denied(text):
            # A negated deletion is not the literal name after '不要'. Leave
            # the complete utterance to the existing semantic parser.
            return ParticipantEdit(action="edit"), False
        if names.explicit and name_command_blocked(context.text):
            return ParticipantEdit(action="edit"), False
        if names.error == "name_length":
            return ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "name"}, clarification_reason=f"群名请填写1至{MAX_NAME_LENGTH}个字符；本次未截断名称，也未修改其他字段。"), True
        if names.error:
            return ParticipantEdit(action="edit"), False
        if draft:
            # Routing has already selected the draft. Its standalone address is
            # context, not permission to execute verbs/Agent words in the title.
            text = re.sub(r"(^|[，,。；;！!\r\n])\s*(?:" + re.escape(draft.display_name) + "|" + re.escape(draft.id) + r")\s*(?=$|[，,。；;！!\r\n])", r"\1", text)
        if draft and name_suggestion_requested(context.text):
            if _purpose_missing(draft):
                return ParticipantEdit(action="clarify", clarification_reason="请先补充这个群的用途，我再据此建议群名；现有名字和名单未修改。"), True
            proposed = suggested_name(draft.purpose)
            name_clauses = [part.strip() for part in re.split(r"[，,。；;！!？?\r\n]", text) if part.strip()]
            complete_naming = all(name_suggestion_requested(part) or re.fullmatch(
                r"(?:这个|现在的|原来的)?(?:群名|名字).{0,20}(?:普通|难听|不好|不合适|太长|太短)(?:了|啊|呀)?", part)
                for part in name_clauses)
            if proposed and complete_naming:
                return ParticipantEdit(action="edit", display_name=proposed, name_source="suggested"), True
            return ParticipantEdit(action="edit"), False
        if draft and _BARE_CREATE.fullmatch(text):
            from .continuation import is_recent
            if is_recent(draft) and draft.status not in {"created", "cancelled", "blocked"} and len(draft.participants) > 1:
                return ParticipantEdit(action="confirm"), True
        if draft:
            if draft.purpose and re.fullmatch(r"用途(?:还是|仍然是|保持)" + re.escape(draft.purpose)
                    + r"(?:[，,](?:不用换|不改了)|不变)[。！! ]*", text):
                return ParticipantEdit(action="query", query_kind="status"), True
            known_references = set(draft.references)
            known_references.update(str(item.get("reference", "")) for item in draft.unresolved)
            for person in self.resolver.candidates(context):
                known_references.update(person["aliases"])
            readonly_roster = _readonly_roster_query(text, references=known_references,
                draft_address={draft.id, draft.display_name})
            if readonly_roster or re.fullmatch(
                    r"(?:(?:当前|现在)(?:还有)?(?:谁|哪些人)没(?:有)?(?:确认|核对)身份|"
                    r"三个口径的限制分别是多少)[?？。！! ]*", text):
                return ParticipantEdit(action="query", query_kind="status"), True
        if draft and draft.pending_requirements and re.fullmatch(
                r"(?:请)?撤回(?:刚才|上条|上一条)的?(?:修改要求|加人请求)[。！! ]*", text):
            if len(draft.pending_requirements) == 1:
                return ParticipantEdit(action="edit", discard_pending_requirement=True), True
            return ParticipantEdit(action="clarify", clarification_reason="有多条未处理要求，请说明要撤回哪一项；未清除其他要求。"), True
        if _CANCEL.fullmatch(text):
            return ParticipantEdit(action="cancel"), True
        if _CONFIRM.fullmatch(text):
            return ParticipantEdit(action="confirm"), True
        if _RESUME.search(text):
            if text.startswith("查看"):
                return ParticipantEdit(action="edit"), False
            resume_text = re.sub(r"^(?:我)?核对好了[，,]\s*", "", text)
            if _RESUME.fullmatch(re.sub(r"流程[。！! ]*$|[。！! ]+$", "", resume_text)):
                return ParticipantEdit(action="show"), True
            return ParticipantEdit(action="edit"), False
        if _PAUSE.fullmatch(text):
            return ParticipantEdit(action="pause"), True
        if draft and _LIFECYCLE.search(text):
            return ParticipantEdit(action="edit"), False
        if draft and re.search(r"取消|解除|撤回|撤销", text) and re.search(r"目标|上限|精确|确切|固定|必须|一定", text):
            # Quantity withdrawal needs the complete semantic proposal. A
            # ceiling withdrawal (including negation/reporting/compound tails)
            # is not an Agent presence-only request and must not refresh teams.
            return ParticipantEdit(action="edit"), False
        if draft and re.search(r'[?？"“「]|能否|可否|是否|可以|不要改|先不|暂时不|不急', text):
            # Questions, quoted values and negation need semantic scope, not a
            # partial Agent/name keyword match. Exact controls above stay fast.
            return ParticipantEdit(action="edit"), False
        if draft and re.search(r"(?:不要|别|不用|无需|不必)(?:再)?(?:删|移除|去掉|取消|更改|改变|换)|(?:还是|保持|保留).*(?:不变|不用换|不要换)", text):
            # Protected members and unchanged fields are not delete/replace
            # commands. Their scope can cover another mutation in this turn.
            return ParticipantEdit(action="edit"), False
        if draft and re.search(r"(?:不用|无需|不必)(?:再|继续)?(?:拉|邀请|加)", text):
            # Postposed exclusion ('张三不用拉了') is a semantic member edit,
            # not a new name containing the words after the old '拉' keyword.
            return ParticipantEdit(action="edit"), False
        if draft and not re.search(r"上限|最多", text) and re.search(
                r"(?:改成|改为|改到|调成|调到|调整为|调整到|设为|设成)\s*[0-9零〇一二两三四五六七八九十百千]+", text):
            # Exact targets and anaphoric counts cannot collapse into the
            # presence-only Agent keyword fast path.
            return ParticipantEdit(action="edit"), False
        # A partial keyword match must not claim complete semantic understanding.
        # These conversations belong to the small operation parser, not the
        # Agent recommender or the human-name pattern below.
        if draft and re.search(r"为什么|为何|怎么|如何|哪个|哪套|区别|比较|解释|理由|更多|多给|换一批|再来|数目|数量|增加到|增至|减少到|减到|恰好|正好|至少|再加|再增|不限|少[一二两三四五六七八九十\d]|先缓缓|就这样|算了|建群吧|先别建|不急着建|上限.*(?:提高|调低|降低)", text):
            return ParticipantEdit(action="edit"), False
        purpose = _PURPOSE.fullmatch(text) if draft else None
        if purpose:
            if re.search(r"[，,；;]|^(?:还是|仍然|不变)|不用换|不要换", purpose[1]):
                return ParticipantEdit(action="edit"), False
            return ParticipantEdit(action="edit", purpose=purpose[1].strip()), True
        selection = _AGENT_SELECTION.fullmatch(text) if draft and draft.agent_recommendation else None
        if selection:
            raw = selection[1] or selection[2]
            return ParticipantEdit(action="edit", selected_agent_proposal=int(raw) if raw.isdigit() else "一二三四五".index(raw)+1), True
        if draft and draft.agent_recommendation and re.search(r"选|采用|就用|用.{0,30}(?:那个|方案|Agent)", text, re.I):
            # Semantic selection must not be mistaken for 'request more Agents'.
            return ParticipantEdit(action="edit"), False
        fresh = not draft or draft.status in {"created", "cancelled"} or self.is_new_request(context)
        if fresh and _EXISTING_INVITE.search(text):
            return ParticipantEdit(action="clarify"), True
        edit = ParticipantEdit(action="start" if fresh else "edit")
        if _NO_AGENT.search(text):
            edit.agent_policy = "forbidden"
        elif _AGENT.search(text):
            edit.agent_policy = "requested"
            edit.refresh_agents = True
        elif not fresh and draft and draft.agent_policy == "requested" and re.search(r"预算|联网|费用|成本", text):
            edit.agent_policy = "requested"
            edit.refresh_agents = True
        if not fresh and edit.agent_policy == "requested" and draft and draft.max_agents == 0:
            edit.max_agents = 3
        agent_number = re.search(r"Agent\s*上限(?:改为|改成|为|调整为)?\s*(\d+|[零一二两三四五六七八])|最多\s*(\d+|[零一二两三四五六七八])\s*(?:个|位)?\s*Agent", text, re.I)
        if agent_number:
            raw = agent_number[1] or agent_number[2]
            value = int(raw) if raw.isdigit() else {"零":0,"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8}[raw]
            if value > 8:
                return ParticipantEdit(action="clarify", clarification_reason="当前 Agent 上限支持0至8；本次未修改，请指定范围内的数量。"), True
            if value <= 8:
                edit.max_agents = value
                if value == 0:
                    edit.agent_policy = "forbidden"
                    edit.refresh_agents = False
        number = None
        from .participant_operations import _explicit_count_targets
        for number in re.finditer(r"(?:最多|上限(?:改为|改成|为|是|调整为)?)[\s：:]*(\d+|[一二两三四五六七八九十])\s*(?:个|位)?\s*(Agent|成员|人)?", text, re.I):
            prefix = re.split(r"[，,。；;！!\r\n]", text[:number.start()])[-1]
            targets = _explicit_count_targets(prefix + (number[2] or ""))
            if len(targets) > 1:
                return ParticipantEdit(action="edit"), False
            if (number[2] or "").lower() == "agent" or (not number[2] and _AGENT.search(prefix)):
                continue
            raw = number[1]
            value = int(raw) if raw.isdigit() else {"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10}[raw]
            if not 1 <= value <= 10000:
                return ParticipantEdit(action="clarify", clarification_reason="真人／总成员上限至少为1（包含发起人）；本次未修改。"), True
            if 1 <= value <= 10000:
                if targets == {"total"}:
                    edit.max_total_members = value
                else:
                    edit.max_humans = value
        title = None
        if names.explicit:
            title = (names.values[0].prefix, names.value)
            edit.display_name = names.value
            edit.name_source = "explicit"
        elif fresh and not any(_initial_purpose(clause.strip()) for clause in re.split(r"[，,。；;！!\r\n]", text)):
            # A bare group followed by a purpose is not an implicit title.
            # In particular a second '建群' inside that purpose must not become
            # the closing delimiter of a fabricated user-specified name.
            title = re.search(r"(?:建|创建|组建)(?:一个|个)?([^，。；;]{1,20}?群)", text)
            if title and re.sub(r"[.…\s]", "", title[1]) not in {"群", "个群", "一个群"}:
                edit.display_name = title[1]
                edit.name_source = "explicit"
        complete = True
        purpose_clauses, unparsed_clauses = [], []
        # Parse explicit name-list spans, including unknown names. Matching only
        # known people would silently drop an unknown invitee from the preview.
        for clause in re.split(r"[，,。；;！!\r\n]", text):
            clause = clause.strip()
            if not clause:
                continue
            if draft and clause in {draft.id, draft.display_name}:
                # An explicit draft address is routing context, not an omitted
                # operation or a new purpose beginning with e.g. '讨论'.
                continue
            purpose_clause = _PURPOSE.fullmatch(clause)
            if purpose_clause:
                purpose_clauses.append(purpose_clause[1].strip())
                continue
            initial_purpose = _initial_purpose(clause) if fresh else None
            if initial_purpose:
                purpose_clauses.append(initial_purpose)
                continue
            if re.match(r"^(?:(?:主要|一起)?(?:用于|用来|为了))?(?:讨论|聊|研究|分析|复盘|对齐|协调|跟进|解决).+", clause):
                purpose_clauses.append(clause)
                continue
            # A presence-only Agent match never covers an unparsed quantity.
            # Only the exact cap spans actually extracted above may be removed;
            # all other counts, deltas and proposal quantities need semantics.
            # “建一个群” is the construction itself, not a member count.
            remaining_quantity = re.sub(r"((?:建|创建|新建|组建|开))\s*(?:一|1)个", r"\1", clause)
            if agent_number:
                remaining_quantity = remaining_quantity.replace(agent_number[0], "")
            for parsed_limit in re.finditer(r"(?:最多|上限(?:改为|改成|为|是|调整为)?)[\s：:]*(\d+|[一二两三四五六七八九十])\s*(?:个|位)?\s*(Agent|成员|人)?", clause, re.I):
                prefix = clause[:parsed_limit.start()]
                if (parsed_limit[2] or "").lower() != "agent" and not (not parsed_limit[2] and _AGENT.search(prefix)):
                    remaining_quantity = remaining_quantity.replace(parsed_limit[0], "")
            if _QUANTITY_TOKEN.search(remaining_quantity):
                complete = False
            if edit.refresh_agents and re.search(r"预算|联网|费用|成本", clause):
                # The Agent interpreter, not the people resolver, owns these.
                continue
            match = re.search(r"(?:把|拉上|拉|邀请|加上|加入|去掉|移除|不要)(.+)", clause)
            if not match:
                covered = bool((title and title[0] in clause) or _START.search(clause)
                    or re.search(r"最多|上限", clause)
                    or (edit.agent_policy and _AGENT.search(clause)))
                if not covered:
                    unparsed_clauses.append(clause)
                continue
            if match[0].startswith("把") and not re.search(r"拉|邀请|加入|加上|去掉|移除|建.{0,20}群", clause):
                complete = False
                continue
            span = re.split(r"建|创建|组建|进群|入群|拉进|拉到|一起|组成", match[1])[0]
            if match[0].startswith("把"):
                span = re.sub(r"(?:也|先|都)?(?:拉上|加上|加入|邀请)(?:吧|呀|呢)?$", "", span).strip()
            span = re.sub(r"(?:和我|以及我|加我)$", "", span.strip())
            span = re.sub(r"(?:就行|即可|一下|吧|呀|呢)$", "", span).strip()
            if not span:
                continue
            refs = [item.strip().lstrip("@") for item in re.split(r"[、,]|和|以及|还有|及", span)]
            refs = [r for r in refs if r and not _AGENT.search(r) and r not in {"我", "本人", "真人", "一个群", "个群", "群"}]
            if _AGENT.search(span) and any(not self.resolver.resolve(r, context) for r in refs):
                # "报告生成和质量评审Agent" is not a human named 报告生成.
                # Let the operation parser separate roles from human names.
                complete = False
            if any(len(r) > 40 for r in refs):
                complete = False
                continue
            if any(re.search(r"讨论|用于|用来|为了|研究|分析|复盘", ref) for ref in refs):
                # A missing clause boundary must not turn a task into a name.
                complete = False
                continue
            if any(re.search(r"^(?:他|她|他们|她们|那位|这位|那个|这个)(?:去掉|移除|拉上|加入)?$|去掉|移除|拉上|邀请|加入|加上|不要|不用", ref) for ref in refs):
                # Pronouns and embedded verbs are not literal directory names.
                # Keep the whole compound in the operation parser so an add
                # cannot hide an unhandled removal (or the reverse).
                complete = False
                continue
            target = edit.remove_references if re.search(r"去掉|移除|不要", clause) else edit.add_references
            target.extend(refs)
        edit.add_references = list(dict.fromkeys(edit.add_references))
        edit.remove_references = list(dict.fromkeys(edit.remove_references))
        if purpose_clauses:
            edit.purpose = "，".join(purpose_clauses)
            if not (fresh or title or edit.add_references or edit.remove_references
                    or any(q.get("field") == "purpose" for q in draft.pending_questions)):
                complete = False
        if draft is None and fresh and title and edit.display_name and not names.explicit and not edit.purpose:
            # An implicit title can also carry the purpose. Recognizing the
            # title alone does not account for the entire initial request.
            # Hand off the original utterance before saving anything; the
            # operation model, not this partial edit, decides both fields.
            complete = False
        if not fresh and any(q.get("field") == "human_members" for q in draft.pending_questions):
            # A bare visible name/role list answers the pending membership question.
            answer = re.sub(r"^\d+[)）.、]\s*", "", text)
            refs = [r.strip() for r in re.split(r"[、,，]|和|以及", answer)]
            if refs and all(self.resolver.resolve(r, context) for r in refs):
                edit.add_references.extend(refs)
                unparsed_clauses = []
        if not fresh and draft.unresolved and self.resolver.resolve(text, context):
            edit.add_references.append(text)
            unparsed_clauses = []
        if draft and not fresh and unparsed_clauses:
            # Recognizing one field is not proof that the whole utterance was
            # handled. Keep compound edits atomic through the semantic parser.
            complete = False
        if not fresh and not (edit.add_references or edit.remove_references or number or title or edit.agent_policy or edit.purpose):
            complete = False
        if re.search(r"只留|只要|换成|改成.{0,10}(?:和|、)|负责|相关同事|项目组|部门|同事|大家|所有人|不含我|不算我|不包括我", text):
            if re.search(r"只留|只要|换成|不含我|不算我|不包括我", text) or not (edit.add_references or edit.remove_references) or not all(self.resolver.role_query(r) or self.resolver.resolve(r, context) for r in [*edit.add_references, *edit.remove_references]):
                complete = False
        if draft and draft.agent_policy == "requested" and edit.max_total_members is not None:
            edit.refresh_agents = True
        return edit, complete

    def agent_purpose(self, context, prior, edit):
        """Provide explicit purpose/state and unmodified source to the recommender."""
        if edit.action == "start":
            prior = None
        prior_request = prior.agent_request if prior and edit.action != "start" else ""
        # A name-only edit cannot redefine the recommendation's purpose. Prefer
        # the explicit purpose proposal, then the actual saved purpose; use a
        # name only if both are absent. Preserve values, not a semantic rewrite.
        title = next((value for value in (
            edit.purpose, prior.purpose if prior else None,
            edit.display_name, prior.display_name if prior else None,
        ) if isinstance(value, str) and value.strip()), "协作群")
        prefix = prior_request or f"群用途：{title}。以下仅为Agent职责与约束，真人名单由其他模块处理。"
        if edit.purpose and prior and edit.purpose != prior.purpose:
            # Old goal prose is not a current requirement. Preserve validated
            # safety/cost constraints explicitly, without reintroducing the old
            # purpose or obsolete conversational counts.
            prefix = f"当前群用途已改为：{title}。以下仅为Agent职责与约束，真人名单由其他模块处理。"
            if prior.agent_recommendation:
                constraints = prior.agent_recommendation.brief.constraints.model_dump(mode="json", by_alias=True)
                constraints.pop("minAgents", None)
                constraints.pop("maxAgents", None)
                prefix += "\n保留约束：" + json.dumps(constraints, ensure_ascii=False, separators=(",", ":"))
        # A second model may need capability/budget details absent from the
        # operation protocol. Do not regex-select clauses or erase names first.
        return (prefix + "\n当前原始消息（真人编辑由建群模块执行，不改变上面的群用途）：" + context.text)[-4000:]

    async def prepare_agent_recommendation(self, context, prior, edit, *, force_mock=False):
        from .participant_agents import ParticipantRecommendationError
        started = time.monotonic()
        edit._recommendation_failure = None

        def failed(error):
            edit._recommendation_failure = error.public_detail()
            return None

        if edit.action == "start":
            prior = None
        quantities = _project_quantities(prior, edit)
        try:
            _validate_quantities(quantities)
        except _QuantityConflict:
            # apply() rechecks the actual persisted state and emits the atomic
            # rejection. Do not pay for a recommendation with an erased target.
            return None
        if (prior and edit.purpose is not None and edit.purpose != prior.purpose
                and (edit.agent_policy or prior.agent_policy) == "requested"):
            edit.refresh_agents = True
        if not self.agent_resolver or edit.agent_policy == "forbidden" or not edit.refresh_agents:
            return None
        purpose = self.agent_purpose(context, prior, edit)
        maximum, target = quantities["max_agents"], quantities["target_agents"]
        # A default recommendation size is not a user constraint. Exact targets
        # are executed as proposed; only unconstrained recommendations default to 3.
        if (edit.max_agents is None and "max_agents" not in edit.clear_limits
                and (prior is None or prior.max_agents_source == "default")):
            maximum = min(maximum, target if target is not None else (prior.max_agents if prior else 3))
        count = 3
        page = 0
        if prior and prior.agent_recommendation:
            count = prior.agent_recommendation.brief.max_recommendations
            page = prior.agent_recommendation.brief.recommendation_page
        if edit.max_recommendations is not None:
            count = edit.max_recommendations
        elif edit.recommendation_mode == "more":
            if count < 5:
                count = min(5, count + 2)
            else:
                page = min(100, page + 1)
        elif edit.recommendation_mode == "refresh":
            page = min(100, page + 1)
        total = quantities["max_total_members"]
        if total is not None:
            removed_ids = {p["id"] for ref in edit.remove_references
                           for matches in [self.resolver.resolve(ref, context)] if len(matches) == 1 for p in matches}
            references = {ref for ref in (prior.references if prior else []) if ref not in edit.remove_references
                          and not any(p["id"] in removed_ids for p in self.resolver.resolve(ref, context))}
            references.update(edit.add_references)
            people = {context.requester_id}
            for ref in references:
                candidates = self.resolver.resolve(ref, context)
                if len(candidates) == 1:
                    people.add(candidates[0]["id"])
            maximum = max(0, min(maximum, total - len(people)))
        if maximum == 0 or (target is not None and target > maximum):
            return failed(ParticipantRecommendationError("request", "quantity_conflict"))
        # A validated count-only delta changes roster constraints, not the
        # purpose/capability interpretation. Re-rank the cached brief with the
        # current directory and authoritative counts; do not pay for a second
        # language-understanding call. Initial requests and mixed semantic
        # changes must still pass through the recommender's interpreter.
        count_or_page_only = bool(edit.semantic_operations) and all(
            (op.get("op") == "count" and op.get("target") in {"agent", "human", "total"}
             and op.get("mode") in {"max", "exact", "delta", "clear", "clear_target", "clear_max", "keep"})
            or (op.get("op") == "recommend" and op.get("mode") in {"more", "refresh", "first"})
            for op in edit.semantic_operations
        )
        legacy_page_only = (not edit.semantic_operations
            and (edit.recommendation_mode in {"more", "refresh"}
                 or edit.max_recommendations is not None
                 or edit.max_agents is not None or edit.target_agents is not None))
        reuse_brief = bool(prior and prior.agent_recommendation
            and not any((edit.purpose, edit.display_name, edit.add_references, edit.remove_references))
            and edit.agent_policy in {None, prior.agent_policy}
            and (count_or_page_only or legacy_page_only))
        try:
            # Reinterpreting a mixed edit (e.g. name + cap) does not reset the
            # existing proposal count/page. Passing first must not be what
            # determines whether those already-computed parameters survive.
            if (target is not None or edit.recommendation_mode or edit.max_recommendations is not None
                    or reuse_brief or (prior and prior.agent_recommendation)):
                recommendation = await self.agent_resolver.recommend(context, purpose, maximum,
                    target_count=target, max_recommendations=count, recommendation_page=page,
                    prior_recommendation=prior.agent_recommendation if prior else None,
                    reuse_brief=reuse_brief,
                    force_mock=force_mock)
            else:
                recommendation = await self.agent_resolver.recommend(context, purpose, maximum, force_mock=force_mock)
            if recommendation is None:
                return failed(ParticipantRecommendationError("ranking", "recommendation_unavailable", retryable=True))
            return recommendation
        except ParticipantRecommendationError as exc:
            return failed(exc)
        except Exception as exc:
            return failed(ParticipantRecommendationError.from_exception(
                exc, stage="preparation", latency_ms=round((time.monotonic() - started) * 1000)))

    async def interpret(self, context, draft, *, force_mock=False, route_candidates=None):
        from .continuation import timeout_seconds, setting
        from .participant_operations import (OPERATION_PROMPT, OperationResult,
            build_operation_context, operation_output_schema, parse_operation_result,
            compile_operations, operation_instructions)
        edit, complete = self.parse(context, draft)
        if (complete and draft is not None and draft.pending_requirements and edit.action == "edit"
                and not edit.withdraw_requirement_ids and not edit.discard_pending_requirement):
            # A pre-LLM shortcut cannot decide whether this fresh edit completes
            # an older opaque request. Give the model the current pending IDs
            # and let it explicitly declare linkage/completeness in this batch.
            complete = False
        if complete and route_candidates is None:
            self.continuation_metrics["fastPath"] += 1
            return edit, "deterministic"
        if force_mock:
            return ParticipantEdit(action="ignore" if route_candidates else "clarify"), "mock_clarification"
        candidates = route_candidates or ([draft] if draft else [])
        started = time.monotonic()
        self.continuation_metrics["llmCalls"] += 1
        try:
            payload = build_operation_context(context, candidates, self.resolver)
            from .participant_generation_profiles import requester_context
            payload = requester_context(payload, os.getenv("GM_PARTICIPANT_REQUESTER_CONTEXT", "baseline"))
            # GF-33: compound proposals need headroom; this is a ceiling, not
            # a request to pad short decisions. Explicit host overrides remain.
            budget = setting("GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS", 1024, 128, 1024)
            protocol = os.getenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy").strip().lower()
            if protocol not in {"legacy", "typed", "typed_repair"}:
                raise ValueError("unsupported_participant_operation_protocol")
            typed = protocol in {"typed", "typed_repair"}
            lifecycle_profile = os.getenv("GM_PARTICIPANT_LIFECYCLE_GUIDANCE", "baseline")
            decision_profile = os.getenv("GM_PARTICIPANT_GENERATION_PROFILE", "baseline")
            instructions, schema, parser = operation_instructions(payload, lifecycle_profile=lifecycle_profile,
                decision_profile=decision_profile), operation_output_schema(), parse_operation_result
            if typed:
                from .participant_semantic_retry import bounded_typed_proposal
                parsed, meta = await bounded_typed_proposal(payload, caller=run_structured_skill,
                    compile_proposal=lambda p: compile_operations(p, context, candidates, self.resolver),
                    model=os.getenv("GM_GROUP_FORMATION_LLM_MODEL", DEFAULT_GM_MODEL),
                    timeout=timeout_seconds(), budget=budget, repair=protocol == "typed_repair")
                self.continuation_metrics["llmCalls"] += len(meta["semanticAttempts"]) - 1
            else:
                parsed, meta = await asyncio.wait_for(run_structured_skill(
                payload, instructions=instructions,
                output_name="participant_operations", output_schema=schema,
                parse_output=parser, max_output_tokens=budget,
                model=os.getenv("GM_GROUP_FORMATION_LLM_MODEL", DEFAULT_GM_MODEL),
                timeout_seconds=timeout_seconds(), retry_limit=0, retry_structured_output=False,
                tool_description="Parse participant operations only; never execute invitations.",
            ), timeout=timeout_seconds() + .25)
            usage = meta.get("usage") or {}
            input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
            output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
            trace = {"protocol": "participant-typed-proposals/1" if typed else "participant-operations/1", "maxOutputTokens": budget,
                     "inputTokens": input_tokens, "outputTokens": output_tokens,
                     "inputCharacters": len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))}
            if typed:
                trace.update(semanticCalls=len(meta["semanticAttempts"]), semanticAttempts=meta["semanticAttempts"],
                             repairEnabled=protocol == "typed_repair",
                             firstPassRawSchemaValid=meta["semanticAttempts"][0]["rawSchemaValid"])
            if input_tokens is not None and output_tokens is not None:
                self.continuation_metrics["usageSamples"] += 1
                self.continuation_metrics["inputTokens"] += int(input_tokens)
                self.continuation_metrics["outputTokens"] += int(output_tokens)
            if isinstance(parsed, OperationResult):
                result, mode = compile_operations(parsed, context, candidates, self.resolver)
                trace["proposedOperations"] = (parsed._raw_operations if parsed._raw_operations is not None
                                               else [op.model_dump() for op in parsed.ops])
                trace["rawSchemaValid"] = parsed._raw_schema_valid
                trace["formatRepairs"] = parsed._format_repairs
                trace["proposedRoute"] = parsed.route
                trace["proposedAsk"] = parsed.ask
                result.semantic_metrics = {**result.semantic_metrics, **trace}
                if result.action == "ignore":
                    self.continuation_metrics["unrelated"] += 1
                if result.semantic_metrics.get("rejectionCode"):
                    self.continuation_metrics["rejectedOperations"] += 1
                return result, mode
            # Compatibility for in-process adapters returning the prior typed edit.
            # Provider JSON is always validated against OperationResult above.
            if not isinstance(parsed, ParticipantEdit):
                raise TypeError("unexpected_participant_operation_result")
            # Legacy in-process adapters share the same semantic ownership:
            # validate the structured proposal, never compare it to a regex edit.
            original_legacy_edit = parsed.model_dump()
            parsed = parsed.model_copy(deep=True)
            parsed.semantic_metrics["proposedLegacyEdit"] = original_legacy_edit
            if not _edit_shape_valid(parsed):
                return ParticipantEdit(action="clarify", semantic_metrics={
                    "rejectionCode": "protocol", "proposedLegacyEdit": original_legacy_edit}), "llm_ungrounded"
            if parsed.query_after_edit or parsed.withdraw_requirement_ids:
                return ParticipantEdit(action="clarify"), "llm_ungrounded"
            if parsed.action == "ignore":
                self.continuation_metrics["unrelated"] += 1
                return ParticipantEdit(action="ignore"), "llm_unrelated"
            if parsed.target_draft_id:
                draft = next((d for d in candidates if d.id == parsed.target_draft_id), None)
                if draft is None:
                    return ParticipantEdit(action="clarify"), "llm_ungrounded"
            elif len(candidates) > 1:
                return ParticipantEdit(action="clarify", clarification_reason="请引用对应建群卡片或带上群名，当前有多个草稿。"), "llm_ambiguous"
            if draft:
                parsed.target_draft_id = draft.id
                if any(getattr(context, key) != getattr(draft, key) for key in
                       ("tenant_id", "platform", "origin_group_key", "requester_id")):
                    return ParticipantEdit(action="clarify", semantic_metrics={
                        "rejectionCode": "draft", "proposedLegacyEdit": original_legacy_edit}), "llm_ungrounded"
            if parsed.display_name is not None and not 1 <= len(parsed.display_name.strip()) <= MAX_NAME_LENGTH:
                return ParticipantEdit(action="clarify", semantic_metrics={
                    "rejectionCode": "name", "proposedLegacyEdit": original_legacy_edit}), "llm_ungrounded"
            if parsed.selected_agent_proposal is not None:
                proposals = draft.agent_recommendation.recommendations if draft and draft.agent_recommendation else []
                evidence = parsed.selection_evidence or ""
                if (not 1 <= parsed.selected_agent_proposal <= len(proposals)
                        or (evidence and evidence not in context.text)):
                    return ParticipantEdit(action="clarify"), "llm_ungrounded"
                # A semantic choice is not a request to regenerate all proposals.
                if parsed.refresh_agents or parsed.agent_policy is not None:
                    return ParticipantEdit(action="clarify", semantic_metrics={
                        "rejectionCode": "mixed", "proposedLegacyEdit": original_legacy_edit}), "llm_ungrounded"
            if parsed.action == "edit" and not any((parsed.add_references, parsed.remove_references,
                    parsed.purpose, parsed.display_name, parsed.agent_policy, parsed.selected_agent_proposal,
                    parsed.max_humans is not None, parsed.max_total_members is not None,
                    parsed.max_agents is not None, parsed.target_agents is not None,
                    parsed.target_humans is not None, parsed.target_total_members is not None,
                    parsed.clear_limits, parsed.refresh_agents)):
                return ParticipantEdit(action="clarify", clarification_reason="尚未确定本条回答要修改的内容，请说明群用途、成员或要选择的方案。"), "llm_ambiguous"
            return parsed, "llm"
        except Exception as exc:
            # No credentials/timeouts/provider failures must not trigger generic
            # intent fallback or a side effect. Preserve the existing draft.
            from httpx import ConnectError, ConnectTimeout, TimeoutException
            is_timeout = isinstance(exc, (TimeoutError, TimeoutException))
            connection_failure = isinstance(exc, (ConnectError, ConnectTimeout))
            self.continuation_metrics["timeouts" if is_timeout else "errors"] += 1
            self.continuation_metrics["lastFailureType"] = type(exc).__name__
            failure = getattr(exc, "category", type(exc).__name__)
            attempts = getattr(exc, "semantic_attempts", [])
            if attempts:
                self.continuation_metrics["llmCalls"] += len(attempts) - 1
            self.continuation_metrics["lastFailureCategory"] = failure
            failure_meta = getattr(exc, "planner_meta", None) or getattr(exc, "response_meta", None) or {}
            usage = failure_meta.get("usage") or {}
            input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
            output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
            if input_tokens is not None and output_tokens is not None:
                self.continuation_metrics["usageSamples"] += 1
                self.continuation_metrics["inputTokens"] += int(input_tokens)
                self.continuation_metrics["outputTokens"] += int(output_tokens)
            return ParticipantEdit(action="clarify",
                semantic_metrics={"failureCategory": failure, "inputTokens": input_tokens, "outputTokens": output_tokens,
                                  "failureStage": "connection" if connection_failure else "interpretation",
                                  **({"semanticAttempts": attempts, "semanticCalls": len(attempts)} if attempts else {})},
                clarification_reason=(
                    "本条操作超出解析输出预算，请分两句描述；原草稿未修改。" if failure == "output_truncated"
                    else "暂时无法连接建群解析服务，本条修改未执行，原草稿已保留；请稍后重试。" if connection_failure
                    else "建群解析服务响应超时，本条修改未执行，原草稿已保留；请稍后重试。" if is_timeout
                    else "本次建群修改解析暂不可用，原草稿已保留；请稍后重试。")), "llm_unavailable"
        finally:
            self.continuation_metrics["llmMs"] += round((time.monotonic() - started) * 1000)

    def apply(self, context, edit, mode="deterministic", *, expected_revision=None, preceding_agent_session_id=None, agent_recommendation=None, draft_id=None):
        """Prepare a draft; no language, DTO field or parser mode can create it."""
        return self._apply(context, edit, mode, expected_revision=expected_revision,
            preceding_agent_session_id=preceding_agent_session_id,
            agent_recommendation=agent_recommendation, draft_id=draft_id)

    def confirm_from_card(self, context, *, draft_id, expected_revision, operation_id):
        """Called only by the authenticated host card callback, never the LLM.

        The host must verify the click's authenticated actor/source before this
        call.  This method separately fences its human actor, scope, generation,
        displayed draft/revision and idempotency binding.  A text request that
        happens to contain these strings still goes through ``apply``.
        """
        from dataclasses import replace
        from .participant_creation_policy import card_confirmation, validate_card_receipt
        capability = card_confirmation(self.repository, context, draft_id=draft_id,
            expected_revision=expected_revision, operation_id=operation_id)
        callback_context = replace(context, message_id="participant-card-confirm:" + operation_id)
        if not self.repository.is_context_current(callback_context):
            raise ValueError("participant_group_reset")
        prior_receipt = self.repository.load_receipt(callback_context, callback_context.message_id)
        if prior_receipt is not None:
            validate_card_receipt(prior_receipt, capability)
        return self._apply(callback_context, ParticipantEdit(action="confirm"), "card_confirmation",
            expected_revision=expected_revision, draft_id=draft_id, _card_confirmation=capability)

    def _apply(self, context, edit, mode="deterministic", *, expected_revision=None,
            preceding_agent_session_id=None, agent_recommendation=None, draft_id=None,
            _card_confirmation=None):
        from .participant_field_constraints import (proposal_guards, check_guards, FieldConstraintViolation,
            rejection_edit)
        from .participant_creation_policy import (await_card_confirmation,
            record_card_confirmation, validate_card_receipt, isolate_untrusted_creation_metadata,
            finish_card_registration)
        from .continuation import window_seconds
        from .participant_pending import (PendingResolutionConflict, pending_requirement, resolve_requirements,
            validate_pending_resolutions, finish_pending_resolutions, finish_quantity_bookkeeping)
        from .participant_recovery import identify_requirement, withdraw_items
        if not _edit_shape_valid(edit):
            raise ValueError("participant_edit_protocol_conflict")
        if edit.display_name is not None and not 1 <= len(edit.display_name.strip()) <= MAX_NAME_LENGTH:
            edit = ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "name"},
                clarification_reason=f"群名请填写1至{MAX_NAME_LENGTH}个字符；本次未截断名称，也未修改其他字段。")
        if edit.discard_pending_requirement and (edit.action != "edit" or edit.confirm_after_edit):
            raise ValueError("pending_requirement_withdrawal_not_authorized")
        if edit.action == "confirm" and _card_confirmation is None:
            # GF38: pure language confirmation is a read-only card handoff.
            # In particular it does not refresh TTL, re-resolve the roster,
            # reconcile quantities, clear pending work, or revive a terminal.
            if not self.repository.is_context_current(context):
                raise ValueError("participant_group_reset")
            if context.requester_type != "human":
                raise ValueError("card_confirmation_human_required")
            if draft_id and edit.target_draft_id and draft_id != edit.target_draft_id:
                raise ValueError("draft_id_mismatch")
            prior = self.repository.load(context, draft_id or edit.target_draft_id)
            if prior is None:
                raise ValueError("draft_not_found")
            if expected_revision is not None and expected_revision != prior.revision:
                raise ValueError("draft_revision_conflict")
            audit = edit.semantic_metrics.get("decisionAudit")
            proposed = audit.get("proposedOperations", []) if isinstance(audit, dict) else []
            check_guards(proposal_guards(proposed if isinstance(proposed, list) else [], prior), prior)
            draft = self.query_result(prior, edit, mode)
            draft.operation_notice = None
            await_card_confirmation(draft, edit, read_only=True)
            return draft
        if edit.action == "query":
            return self.query_result(self.repository.load(context, draft_id), edit, mode)
        pending = pending_requirement(context, edit) if edit.action == "clarify" else None
        if edit.action == "clarify" and pending is None:
            prior = self.repository.load(context, draft_id)
            if prior is not None:
                # A rejected interpretation is a read-only response, not a new
                # version of the user's roster, purpose, or session deadline.
                if not self.repository.is_context_current(context):
                    raise ValueError("participant_group_reset")
                if expected_revision is not None and expected_revision != prior.revision:
                    raise ValueError("draft_revision_conflict")
                draft = self.query_result(prior, edit, mode)
                draft.operation_notice = edit.clarification_reason or "尚未确定本句要执行的建群操作，原草稿未修改；请说明修改对象。"
                draft.status = "needs_input"
                draft.issues = [draft.operation_notice, *prior.issues]
                return draft
        def change(prior):
            if _card_confirmation is not None and (prior is None
                    or prior.status in {"created", "cancelled", "blocked"}):
                raise ValueError("draft_not_confirmable")
            # GF37: resuming preparation cannot create an absent draft or
            # reopen a terminal one, including through the structured API.
            resumes_preparation = edit.action == "show" or any(
                op.get("op") == "control" and op.get("mode") == "resume"
                for op in edit.semantic_operations)
            if edit.defer_creation and resumes_preparation and (prior is None
                    or prior.status in {"created", "cancelled", "blocked"}):
                raise ValueError("draft_not_resumable")
            resolution_originals = validate_pending_resolutions(context, prior, edit, self.resolver)
            # Rebind only the model's explicit assertions, including no-effect
            # operations. Never infer an omitted protection from current text.
            audit = edit.semantic_metrics.get("decisionAudit")
            proposed = audit.get("proposedOperations", []) if isinstance(audit, dict) else []
            transaction_guards = proposal_guards(proposed if isinstance(proposed, list) else [], prior)
            protected_ids = set(edit.semantic_metrics.get("protectedMemberIds", []))
            preserved_counts = edit.semantic_metrics.get("preservedCountValues", {})
            if protected_ids and (prior is None or not protected_ids.issubset(
                    {p.directory_id for p in prior.participants if p.kind == "human"})):
                raise ValueError("draft_revision_conflict")
            if preserved_counts:
                from .participant_operations import _base_count
                if (prior is None or any(target not in {"agent", "human", "total"}
                        or type(value) is not int or _base_count(prior, target, {}) != value
                        for target, value in preserved_counts.items())):
                    raise ValueError("draft_revision_conflict")
            if edit.defer_creation and (edit.action == "confirm" or edit.confirm_after_edit):
                raise ValueError("creation_deferred")
            if edit.semantic_metrics.get("identityAnswerBinding"):
                # Old compiled bindings are checked against actual current
                # candidates/revision; their linguistic proof is not replayed.
                from .participant_followup_bindings import identity_questions
                answer = edit.semantic_metrics["identityAnswerBinding"]
                if (prior is None or answer.get("revision") != prior.revision or not any(
                        question["reference"] == answer.get("reference")
                        and answer.get("candidateId") in {str(p["id"]) for p in question["candidates"]}
                        for question in identity_questions(context, prior, self.resolver))):
                    raise ValueError("draft_revision_conflict")
            for answer in edit.semantic_metrics.get("identityQuestionBindings", []):
                from .participant_followup_bindings import validate_identity_answer
                if validate_identity_answer(answer.get("questionId"), answer.get("candidateId"),
                        answer.get("evidence"), context, prior, self.resolver) != answer:
                    raise ValueError("draft_revision_conflict")
            if (edit.action in {"start", "edit", "confirm"}
                    and (edit.action == "start" or prior is None or prior.status not in {"created", "cancelled"})):
                # All execution entries share the same final-field invariant.
                # Audit metadata cannot grant a shortcut permission to silently
                # drop a target, nor can a fresh request borrow an old cap.
                _validate_quantities(_project_quantities(prior, edit))
            if edit.withdraw_requirement_ids:
                excluded = {"action", "target_draft_id", "withdraw_requirement_ids", "semantic_metrics", "semantic_operations"}
                if (edit.action != "edit" or prior is None
                        or edit.target_draft_id != prior.id
                        or edit.model_dump(exclude=excluded) != ParticipantEdit(action="edit").model_dump(exclude=excluded)):
                    raise ValueError("pending_requirement_withdrawal_not_authorized")
                withdraw_items(prior, edit.withdraw_requirement_ids)  # Exact IDs, scope and duplicates.
            if edit.action == "ignore" and prior is not None:
                return prior
            if edit.selected_agent_proposal is not None:
                proposals = prior.agent_recommendation.recommendations if prior and prior.agent_recommendation else []
                if not 1 <= edit.selected_agent_proposal <= len(proposals):
                    raise ValueError("participant_agent_proposal_not_found")
            if edit.action == "start" or prior is None:
                draft = ParticipantDraft(
                    id="pgd_" + _digest(self.repository.scope(context), context.message_id),
                    tenant_id=context.tenant_id, platform=context.platform,
                    origin_group_key=context.origin_group_key, requester_id=context.requester_id,
                    purpose=edit.purpose or "", name_source="default",
                    max_agents_source="default",
                    preceding_agent_session_id=preceding_agent_session_id,
                )
            else:
                draft = prior.model_copy(deep=True)
                if draft.status in {"created", "cancelled"}:
                    return draft
                if edit.action != "show":
                    draft.revision += 1
            if edit.action != "clarify":
                draft.last_related_at = time.time()
                draft.continuation_window_seconds = window_seconds()
                draft.dialogue_state = "paused" if edit.action == "pause" else "active"
            draft.source_message_ids = list(dict.fromkeys([*draft.source_message_ids, context.message_id]))[-100:]
            draft.parser_mode = mode
            draft.routing_trace = {"mode": mode, "semanticCalls": 1 if mode.startswith("llm") else 0,
                                   **edit.semantic_metrics}
            isolate_untrusted_creation_metadata(draft.routing_trace)
            if edit._recommendation_failure is not None:
                draft.routing_trace["recommendationFailure"] = deepcopy(edit._recommendation_failure)
            draft.routing_trace["operations"] = edit.semantic_operations
            draft.operation_notice = None
            draft.schema_version = "participant-draft/2"
            if edit.action in {"pause", "show"}:
                return draft
            if edit.action == "cancel":
                draft.status = "cancelled"
                draft.issues = []
                draft.pending_questions = []
                draft.pending_requirements = []
                return draft
            if edit.action in {"clarify", "ignore"}:
                if pending and not any(p.get("text") == pending["text"] for p in draft.pending_requirements):
                    draft.pending_requirements.append(identify_requirement(draft, pending))
                draft.status = "needs_input"
                draft.issues = [edit.clarification_reason or "尚未确定本句要执行的建群操作，原草稿已保留；请补充修改对象或期望结果。"]
                self._questions(draft)
                return draft
            if edit.action != "confirm":
                if edit.withdraw_requirement_ids:
                    draft.pending_requirements = withdraw_items(draft, edit.withdraw_requirement_ids)
                    draft.operation_notice = "已撤回指定的待处理要求；其他要求和名单保留，尚未建群。"
                if edit.target_agents is not None:
                    from .agent_target_policy import remember_target
                    # Strictness is structured policy, not a second reading of
                    # adverbs in the user's count instruction.
                    policy = "strict" if draft.agent_target_policy == "strict" else "ordinary"
                    remember_target(draft, edit.target_agents, policy, context.message_id)
                draft.pending_requirements = resolve_requirements(
                    draft.pending_requirements, context, edit, self.resolver)
                purpose_changed = edit.purpose is not None and edit.purpose != draft.purpose
                for reference in edit.remove_references:
                    resolved_ids = {p["id"] for p in self.resolver.resolve(reference, context)}
                    draft.references = [r for r in draft.references if r != reference and not (
                        len(resolved_ids) == 1 and any(p["id"] in resolved_ids for p in self.resolver.resolve(r, context)))]
                # An exact visible identity answers a prior same-name question.
                # Replace only ambiguous references containing that identity.
                for reference in edit.add_references:
                    resolved = self.resolver.resolve(reference, context)
                    if len(resolved) == 1:
                        identifier = resolved[0]["id"]
                        draft.references = [r for r in draft.references if not (
                            len(self.resolver.resolve(r, context)) > 1
                            and any(p["id"] == identifier for p in self.resolver.resolve(r, context)))]
                draft.references = list(dict.fromkeys([*draft.references, *edit.add_references]))
                for field in edit.clear_limits:
                    if field in {"max_humans", "max_total_members", "target_agents", "target_humans", "target_total_members"}:
                        setattr(draft, field, None)
                        if field == "target_agents":
                            draft.agent_target_policy = "legacy"
                    elif field == "max_agents":
                        draft.max_agents = 8  # Product safety limit still applies.
                        draft.max_agents_source = "default"
                for field in ("display_name", "purpose", "max_humans", "max_total_members", "agent_policy", "max_agents",
                              "target_agents", "target_humans", "target_total_members"):
                    value = getattr(edit, field)
                    if value is not None:
                        setattr(draft, field, value)
                if edit.max_agents is not None:
                    draft.max_agents_source = "explicit"
                if edit.display_name is not None:
                    draft.name_source = edit.name_source or "explicit"
                if (edit.purpose and draft.name_source == "default"
                        and not any("display_name" in guard.fields for guard in transaction_guards)):
                    draft.display_name = suggested_name(edit.purpose) or draft.display_name
                    draft.name_source = "suggested"
                if draft.agent_policy == "forbidden":
                    draft.agent_selection_mode = "proposal"
                    draft.manual_agent_brief = None
                    draft.custom_agent_summary = None
                    draft.selected_agent_ids = []
                    draft.selected_agent_recommendation_id = None
                    draft.agent_recommendation = None
                    draft.agent_request = ""
                    draft.agent_recommendation_error = None
                    draft.target_agents = None
                    draft.agent_target_policy = "legacy"
                elif edit.refresh_agents or (purpose_changed and draft.agent_policy == "requested"):
                    draft.agent_request = self.agent_purpose(context, prior, edit)
                    draft.agent_recommendation = agent_recommendation
                    if draft.agent_selection_mode != "custom":
                        draft.selected_agent_ids = []
                    draft.selected_agent_recommendation_id = None
                    failure = edit._recommendation_failure or {}
                    reason = {
                        "semantic_timeout": "Agent 推荐服务超时",
                        "semantic_transport_error": "暂时无法连接 Agent 推荐服务",
                        "invalid_model_proposal": "Agent 推荐结果未通过格式校验",
                        "semantic_contract_rejected": "Agent 推荐结果未通过约束校验",
                        "quantity_conflict": "当前总成员名额不足以容纳要求的 Agent 数量",
                    }.get(failure.get("code"), "Agent 推荐暂未完成")
                    remembered = (f"已记住当前需要 {draft.target_agents} 个 Agent；"
                                  if draft.target_agents is not None else "Agent 需求已保留；")
                    recovery = ("请明确调整人数或上限。" if failure.get("code") == "quantity_conflict"
                                else "可稍后说“重新推荐Agent”，不会重复增加人数。")
                    draft.agent_recommendation_error = (None if agent_recommendation else
                        remembered + reason + "。" + recovery + "真人名单已保留。")
                if edit.selected_agent_proposal is not None:
                    proposals = draft.agent_recommendation.recommendations if draft.agent_recommendation else []
                    index = edit.selected_agent_proposal - 1
                    if 0 <= index < len(proposals):
                        draft.agent_selection_mode = "proposal"
                        draft.custom_agent_summary = None
                        selected = proposals[index]
                        draft.selected_agent_ids = [a.agent_id for a in selected.agents]
                        draft.selected_agent_recommendation_id = selected.id
                        draft.agent_recommendation_error = None
                        draft.operation_notice = f"已选择方案 {edit.selected_agent_proposal:02d}。"
                    else:
                        draft.agent_recommendation_error = "该 Agent 方案不存在，请查看当前卡片后重新选择。"
            # Only a new confirmation reconciles legacy manual roster edits;
            # readonly queries or unrelated messages never migrate a draft.
            if _card_confirmation is not None:
                from .agent_target_policy import align_ordinary_custom_target
                if align_ordinary_custom_target(self, context, draft):
                    draft.operation_notice = f"已按你手动选择的名单更新 Agent 数量为 {len(draft.selected_agent_ids)}；原数量要求已保留在历史中。"
            old_ids = {p.directory_id for p in draft.participants}
            self._resolve(draft, context)
            if edit.pending_resolutions:
                draft.pending_requirements, resolution_audit = finish_pending_resolutions(
                    context, prior, draft, edit, self.resolver, resolution_originals)
                draft.routing_trace["pendingResolutionAudit"] = resolution_audit
                self._resolve(draft, context)
            elif edit.action == "edit" and draft.pending_requirements:
                draft.pending_requirements, quantity_audit = finish_quantity_bookkeeping(context, draft, edit)
                if quantity_audit:
                    draft.routing_trace["quantityCompletionAudit"] = quantity_audit
                    self._resolve(draft, context)
            new_ids = {p.directory_id for p in draft.participants}
            if edit.action == "confirm" and new_ids != old_ids:
                draft.issues.append("可用成员名单已变化，请核对新版名单后再次确认建群。")
            if edit.confirm_after_edit and edit.refresh_agents:
                draft.issues.append("推荐条件已更新，请核对新方案并选择后再次确认；不会自动确认新生成的名单。")
            if edit.confirm_after_edit and draft.issues:
                draft.operation_notice = (draft.operation_notice or "本轮修改已处理。") + "尚未建群，请先解决下方待确认事项。"
            draft.status = "needs_input" if draft.issues else "ready"
            # Explicit model assertions cover derived effects too. A violation
            # rolls back all draft/receipts, without reinterpreting language.
            check_guards(transaction_guards, prior, after=draft)
            if protected_ids - {p.directory_id for p in draft.participants if p.kind == "human"}:
                raise FieldConstraintViolation("human_roster", "structured member-preservation assertion")
            for target, original in preserved_counts.items():
                current = (sum(p.kind == "human" for p in draft.participants) if target == "human"
                           else _base_count(draft, "agent", {}) if target == "agent"
                           else len(draft.participants))
                if current != original:
                    field = {"human": "target_humans", "agent": "target_agents", "total": "target_total_members"}[target]
                    raise FieldConstraintViolation(field, "structured count-preservation assertion")
            if _card_confirmation is not None and not draft.issues:
                # First-release execution is explicitly mock-only. No inherited
                # development default can accidentally invite real people.
                if (os.getenv("GM_AGENT_ENVIRONMENT", "development").lower() == "production"
                        or os.getenv("GM_GROUP_PROVISIONING_MODE") != "mock" or not self.registrar):
                    draft.status = "blocked"
                    draft.issues = ["尚未接入真人 IM 邀请适配器，未创建群或发送邀请。"]
                else:
                    draft.status = "created"
                    draft.execution_mode = "mock"
                    draft.external_group_id = "mock_people_" + draft.id
                    for participant in draft.participants:
                        participant.invitation_status = "added"
            self._questions(draft)
            if _card_confirmation is not None:
                record_card_confirmation(draft, _card_confirmation)
            elif edit.confirm_after_edit:
                await_card_confirmation(draft, edit)
            if edit.query_after_edit:
                if edit.action != "edit" or edit.confirm_after_edit:
                    raise ValueError("post_query_not_authorized")
                notice = self.query_result(draft, edit, mode).operation_notice or ""
                notice = notice.replace("未修改名单。", "").replace("名单未修改。", "")
                notice = notice.replace("未重新推荐或修改名单。", "本次查询未另行推荐。")
                draft.operation_notice = "本轮修改已处理，以下为更新后的草稿（未发送邀请）：\n" + notice
                draft.routing_trace["postQuery"] = edit.query_kind
            return draft
        try:
            result = self.repository.mutate(context, change, expected_revision=expected_revision, draft_id=draft_id)
        except _QuantityConflict as exc:
            return self.apply(context, _quantity_rejection(edit, exc), mode,
                              expected_revision=expected_revision, draft_id=draft_id)
        except PendingResolutionConflict as exc:
            # The business transaction has rolled back. Record its refusal as
            # non-executable source/audit, never run the unlinked remainder or
            # treat a failed completion assertion as successful progress.
            metrics = deepcopy(edit.semantic_metrics)
            metrics.update(rejectionCode=str(exc), failureStage="execution")
            if isinstance(metrics.get("decisionAudit"), dict):
                metrics["decisionAudit"].update(outcome="rejected", effectiveOperations=[])
                metrics["decisionAudit"]["rejections"] = [{"code": str(exc), "stage": "execution"}]
            rejected = ParticipantEdit(action="clarify", semantic_metrics=metrics,
                clarification_reason="本轮操作未执行：声明完成的待处理要求与实际结果不一致；原草稿和未完成要求已保留，请重新完整说明。")
            return self.apply(context, rejected, mode, expected_revision=expected_revision, draft_id=draft_id)
        except FieldConstraintViolation as exc:
            rejected = rejection_edit(exc)
            metrics = deepcopy(edit.semantic_metrics)
            metrics.update(rejected.semantic_metrics)
            if isinstance(metrics.get("decisionAudit"), dict):
                metrics["decisionAudit"].update(outcome="rejected", effectiveOperations=[])
            rejected.semantic_metrics = metrics
            return self.apply(context, rejected, mode, expected_revision=expected_revision, draft_id=draft_id)
        # Deterministic registration is replay-safe. A crash here is recoverable
        # by replaying the same event; no external invitation/delete operation.
        if _card_confirmation is not None:
            validate_card_receipt(result, _card_confirmation)
        if (_card_confirmation is not None and result.status == "created"
                and result.execution_mode == "mock"):
            if result.routing_trace["creationGate"]["status"] == "created":
                return result  # A completed card receipt is replayed, not re-registered.
            group_key = self.registrar(result)
            # Persist the actual result and audit in both the source draft and
            # its idempotency receipt; no extra revision or pointer takeover.
            result = finish_card_registration(self.repository, context, _card_confirmation, group_key)
        return result

    @staticmethod
    def query_result(prior, edit, mode):
        """Read-only answer: no repository write, revision change or TTL refresh."""
        if prior is None:
            raise ValueError("draft_not_found")
        draft = prior.model_copy(deep=True)
        draft.parser_mode = mode
        draft.routing_trace = {"mode": mode, "semanticCalls": int(mode.startswith("llm")),
                               **edit.semantic_metrics, "operations": edit.semantic_operations, "readOnly": True}
        from .participant_creation_policy import isolate_untrusted_creation_metadata
        isolate_untrusted_creation_metadata(draft.routing_trace)
        proposals = prior.agent_recommendation.recommendations if prior.agent_recommendation else []
        requested = edit.query_proposals or list(range(1, min(3, len(proposals)) + 1))
        human_candidates = edit.query_kind == "candidates" and any(
            op.get("op") == "query" and op.get("target") in {"human", "members"}
            for op in edit.semantic_operations)
        if human_candidates:
            choices = [f"{u.get('reference', '')}：" + ("、".join(
                str(c.get("displayName", "")) for c in u.get("candidates", [])) or "当前名录暂无匹配")
                for u in draft.unresolved]
            draft.operation_notice = ("当前人选核对结果：\n" + "\n".join(choices) if choices else
                "当前没有待消歧的人选。可继续提供姓名或岗位，使用宿主可见名录核对。") + "\n未修改名单或推荐 Agent。"
        elif edit.query_kind in {"why", "compare", "candidates"} and proposals:
            lines = []
            for number in requested[:5]:
                if 1 <= number <= len(proposals):
                    proposal = proposals[number - 1]
                    lines.append(f"方案 {number:02d}：{'、'.join(a.display_name for a in proposal.agents)}；{proposal.explanation}")
                    if edit.query_kind == "why":
                        lines.extend(f"{a.display_name}：{a.reason}" for a in proposal.agents)
            draft.operation_notice = "以下依据当前已有推荐说明，未重新推荐或修改名单。\n" + "\n".join(lines)
        elif edit.query_kind in {"why", "compare", "candidates"}:
            draft.operation_notice = "当前尚无 Agent 推荐方案；可以先说明需要哪些协作能力。名单未修改。"
        else:
            humans = [p.display_name for p in draft.participants if p.kind == "human"]
            agents = [p.display_name for p in draft.participants if p.kind == "agent"]
            draft.operation_notice = (f"当前草稿「{draft.display_name}」：\n"
                + "真人成员：" + ("、".join(humans) or "暂无") + "\n"
                + "Agent成员：" + ("、".join(agents) or "暂无") + "\n"
                + f"已解析成员共 {len(draft.participants)} 位（真人 {len(humans)} 位、Agent {len(agents)} 个），"
                + f"{len(draft.unresolved)} 位真人待核对。未修改名单。")
            limits = []
            for label, target, maximum in (("真人", draft.target_humans, draft.max_humans),
                                          ("Agent系统" if draft.max_agents_source == "default" else "Agent", draft.target_agents, draft.agent_limit),
                                          ("总成员", draft.target_total_members, draft.max_total_members)):
                limits.append(f"{label}：目标 {target if target is not None else '未指定'}，上限 {maximum if maximum is not None else '未指定'}")
            draft.operation_notice += "\n" + "；".join(limits) + "。真人与总成员均包含发起人。"
            if draft.unresolved:
                draft.operation_notice += "\n待核对人选：" + "、".join(str(p.get("reference", "")) for p in draft.unresolved)
            if draft.pending_requirements:
                draft.operation_notice += "\n待处理要求：" + "；".join(str(p.get("text", "")) for p in draft.pending_requirements)
        return draft

    @staticmethod
    def _questions(draft):
        questions = []
        if draft.status not in {"created", "cancelled"}:
            if len(draft.participants) < 2 and draft.agent_policy != "requested":
                if _purpose_missing(draft):
                    questions.append(("purpose", "这个群主要用来做什么？"))
                questions.append(("human_members", "准备邀请哪些人？可以直接回复姓名或明确岗位；不需要 Agent 也可以建群。"))
            if draft.unresolved:
                questions.append(("human_identity", "请补充待核对成员的完整姓名或 ID。"))
            if draft.pending_requirements:
                questions.append(("pending_amendment", "还有未处理的修改要求，请补充原要求的具体对象或明确撤回，不能直接跳过建群。"))
            if draft.agent_policy == "requested" and not draft.selected_agent_ids:
                questions.append(("agent_selection", "你想使用哪套 Agent 方案？可以说方案序号、名称或需要的能力。"))
            if draft.status == "ready":
                questions.append(("confirmation", "请核对当前完整名单，确认无误后在卡片上点击确认建群。"))
        draft.pending_questions = [{"id": f"{draft.id}:{draft.revision}:{field}", "field": field,
                                    "prompt": prompt, "revision": draft.revision} for field, prompt in questions]
        if draft.status not in {"created", "cancelled", "blocked"}:
            from .participant_quantities import quantity_questions
            draft.pending_questions.extend(quantity_questions(draft))

    def _resolve(self, draft, context):
        draft.participants = [Participant(directory_id=context.requester_id,
            display_name=context.requester_name, source="requester")]
        draft.unresolved = []
        draft.issues = ["还有待处理的建群要求：" + str(p.get("text", "")) + "；请先明确该要求，再确认建群。"
                        for p in draft.pending_requirements]
        seen = {context.requester_id}
        for reference in draft.references:
            candidates = self.resolver.resolve(reference, context)
            if len(candidates) != 1:
                draft.unresolved.append({"reference": reference,
                    "status": "ambiguous" if candidates else "unresolved",
                    "candidates": [{"id": p["id"], "displayName": p["displayName"]} for p in candidates]})
                continue
            person = candidates[0]
            if person["id"] not in seen:
                seen.add(person["id"])
                draft.participants.append(Participant(directory_id=person["id"], display_name=person["displayName"],
                    source="directory_role" if person.get("matchedRole") else "named",
                    source_references=[reference],
                    reason=f"宿主名录岗位匹配：{reference}" if person.get("matchedRole") else "用户明确指定"))
            else:
                existing = next(p for p in draft.participants if p.directory_id == person["id"])
                existing.source_references = list(dict.fromkeys([*existing.source_references, reference]))
        if draft.unresolved:
            draft.issues.append("有姓名未找到或存在同名，请提供当前群成员的完整显示名或 ID。")
            missing = [p["reference"] for p in draft.unresolved if p["status"] == "unresolved"]
            ambiguous = [p["reference"] for p in draft.unresolved if p["status"] == "ambiguous"]
            if missing:
                draft.issues.append("当前可查询成员名单中未找到：" + "、".join(missing) + "。已保留待核对；未向这些人发送邀请。")
            if ambiguous:
                draft.issues.append("存在多个匹配人选：" + "、".join(ambiguous) + "。请从候选中指定具体成员。")
        human_count = len(draft.participants)
        if human_count < 2 and draft.agent_policy != "requested":
            draft.issues.append("准备邀请谁？请提供具体姓名。仅描述用途不会自动添加 Agent。")
        if draft.agent_policy == "requested":
            if draft.agent_recommendation_error:
                draft.issues.append(draft.agent_recommendation_error)
            if not draft.selected_agent_ids:
                draft.issues.append("请查看 Agent 推荐并选择，例如“选择第1个Agent方案”；推荐不等于已邀请。")
            elif not self.agent_resolver or (not draft.agent_recommendation and not draft.manual_agent_brief):
                draft.issues.append("缺少可验证的 Agent 推荐，请重新推荐。")
            else:
                authorized_team = next((t for t in (draft.agent_recommendation.recommendations if draft.agent_recommendation else [])
                    if t.id == draft.selected_agent_recommendation_id and [a.agent_id for a in t.agents] == draft.selected_agent_ids), None)
                if not authorized_team and draft.agent_selection_mode != "custom":
                    draft.issues.append("Agent 选择与当前方案不一致，请重新选择。")
                else:
                    try:
                        if draft.agent_selection_mode == "custom":
                            brief = draft.agent_recommendation.brief if draft.agent_recommendation else draft.manual_agent_brief
                            agents, issue = self.agent_resolver.validate_custom(context, brief, draft.selected_agent_ids)
                            draft.custom_agent_summary = self.agent_resolver.custom_summary(brief, agents) if not issue else None
                        else:
                            agents, issue = self.agent_resolver.validate_selected(context, draft.agent_recommendation, draft.selected_agent_ids)
                    except Exception:
                        agents, issue = [], "暂时无法核实 Agent 名录，未创建或发送邀请；请稍后重试。"
                    if issue:
                        draft.issues.append(issue)
                    else:
                        for agent in agents:
                            if agent.id in seen:
                                draft.issues.append("人类与 Agent 的平台身份冲突，当前不能创建，请联系管理员核对身份映射。")
                                continue
                            draft.participants.append(Participant(kind="agent", directory_id=agent.id,
                                display_name=agent.display_name, source="selected_recommendation",
                                reason="用户手动选择；已校验目录权限与安全条件" if draft.agent_selection_mode == "custom" else next(a.reason for a in authorized_team.agents if a.agent_id == agent.id)))
        agent_count = sum(p.kind == "agent" for p in draft.participants)
        for label, limit, count in (("真人", draft.max_humans, human_count),
                ("Agent", draft.agent_limit, agent_count),
                ("总成员", draft.max_total_members, len(draft.participants))):
            if limit is not None and count > limit:
                draft.issues.append(f"{label}上限已更新为 {limit}，但当前名单为 {count}；请明确调整名单，不会擅自删除指定成员。")
        for label, target, count in (("真人", draft.target_humans, human_count),
                ("Agent", draft.target_agents, agent_count),
                ("总成员", draft.target_total_members, len(draft.participants))):
            if target is not None and target != count:
                draft.issues.append(f"{label}目标数量为 {target}，当前已选 {count}；请补齐或调整选择，未将上限误当作目标人数。")

    @staticmethod
    def content(draft):
        if draft.status == "cancelled":
            return "已取消本次建群，没有发送邀请。"
        names = "、".join(p.display_name for p in draft.participants)
        humans = sum(p.kind == "human" for p in draft.participants)
        agents = sum(p.kind == "agent" for p in draft.participants)
        if draft.status == "created":
            return f"已在模拟器创建「{draft.display_name}」（Mock），{humans} 位真人、{agents} 个 Agent。未向真实 IM 发送邀请。"
        if draft.dialogue_state == "paused":
            return f"「{draft.display_name}」建群已暂停，草稿已保留，未发送邀请。回复“继续建群”或引用本卡片可恢复。"
        return ((draft.operation_notice + "\n" if draft.operation_notice else "")
                + f"建群草稿「{draft.display_name}」：{names or '等待名单'}。\n"
                f"真人 {humans} 位（包含你），Agent {agents} 个。\n"
                + ("\n".join(draft.issues) if draft.issues else "请核对名单；可以继续说“加入某人”“去掉某人”，或“确认建群”。"))
