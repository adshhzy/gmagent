"""Compact semantic operations. Compilation is read-only; the host authorizes effects.

Short person/draft references are per-request projections, never identities
invented by a model. All limits and ambiguity checks use the uncropped inputs.
"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StrictInt, StrictStr, ValidationError



OPERATION_PROMPT = (
    "解析本句输出JSON。route=related/unrelated/ambiguous，draft=编号/null；related须ask=null且ops非空，ambiguous须ops=[]及原因码。"
    "每op五键op/target/mode/value/evidence；仅target/mode/value可null；evidence非空，evidence只截取顶层text，历史摘要不是证据。"
    "set只设purpose/name/agentPolicy：mode=null,value为完整用途/群名或requested/forbidden。群名是数据，含移除/取消也仅改名；不得截短或混用字段。请起名用set/name/suggest，value必须填写生成的≤40字名字。"
    "members只管真人：op固定members，target=human，value姓名/p引用数组。mode=add添加/remove删除/replace替换[旧,新]/keep仅留所列/preserve保留所列不删其他。别删A=preserve；A不用拉了=remove；A还是算进来且当前不在=add。preserve是mode不是op，禁止set/members。"
    "请求合适的Agent由系统推荐，不需要用户指定Agent身份。"
    "count:target=agent/human/total；max上限/exact目标/delta增减/clear_max撤上限/clear_target撤目标/clear撤两者；撤销value=null，其余整数。真人三位=count/human/exact/3，不禁Agent、不选人。"
    "count/agent会自动申请并更新推荐，只调人数不另输出recommend/set。配两个Agent=exact2，增加到四个=exact4，再加一个=delta1。"
    "delta用counts对应Base，不用上限；0已知，null才问count_base。纯真人群加入两个Agent=delta2；省略主体只继承唯一quantityTargets/数量问题。"
    "recommend:target=null,mode=first首次/more备选/refresh换批；N套用value=N，否则null；每套N个Agent是count/agent/exact/N，绝非方案套数。"
    "select:target/mode=null,value方案编号。query:target=null,mode=status状态/why原因/compare比较/candidates备选；why/compare的value为本句方案编号数组或null。问当前状态即query，未决/未知数不变成澄清，不用ask=query。"
    '如看看名单：{"route":"related","draft":1,"ask":null,"ops":[{"op":"query","target":null,"mode":"status","value":null,"evidence":"看看名单"}]}。'
    "control:target/value=null,mode=start新草稿/create创建/cancel取消/pause暂停/resume恢复/defer暂不创建。仅暂缓=pause；选择/查询/修改但别创建=defer。无草稿先start。按现在的建=create，未决由宿主门禁阻断；选方案建群须select+create。"
    "缺人用原名，不造p0，撤销未解析人选不需先确认身份。代词用recentReferent；同名/草稿/指代不唯一才澄清。"
    "questions按field回答；human_identity用answer_identity/human/null/[问题id,p引用]。"
    "保持字段用set/字段/keep/null；count/keep_max保持上限、keep_target保持目标、keep保持实际人数，不能抄旧数字作exact。只要真人=set/agentPolicy/forbidden；人数含发起人。"
    "转述、假设、条件、引用不当命令；如果A不参加再删A=ambiguous/control，假设询问用query。先改后查按ops顺序；先查后改澄清。待办不自动重放，选择/确认不代表撤回。"
)

PENDING_RESOLUTION_PROMPT = (
    "pendingAmendments仅为未执行的历史要求，不是当前指令。明确撤回用withdraw_pending，target/mode=null,value=[id]，不得附带其他动作。"
    "本句重新提出旧要求时，先输出本句全部业务操作，再用resolve_pending/target=null/mode=complete或partial/value=[id,所对应op的1起始序号...]；如[id,1,2]，整数平铺，不嵌套。"
    "完整覆盖整条历史要求且textComplete=true才complete；只处理一部分用partial，未知余项保留。不得仅凭相似人名/字段判完成。quantityRequirements须逐字段/关系/值满足：exact目标不完成max上限，clear_target不撤max；未处理项仍待办，不能编造本句未授权的动作补齐。"
    "只链接本批set/members/count/select/answer_identity，不链接保护、query/control/recommend；证据仍是本句。恢复要求不得同批create，查询/确认不解除待办。"
    "同批查询放在resolve_pending后；另一条待办暂不处理只保留它，不输出pause/defer。"
)


LONG_EVIDENCE_PROMPT = (
    "长文本：evidence仅取text内不超过40字的连续片段，不抄长段；"
    "value仍保留完整用途或群名，不能因证据短而摘要、截断。"
)


EMPTY_DRAFT_PROMPT = (
    "当前无草稿：本句要求新建时draft=null，ops先给control/start/target=null/value=null，"
    "再给本句用途、群名、成员或数量操作；仅有set/count不会新建。"
    "只想恢复不存在的旧草稿则ambiguous/draft，不猜新建；闲聊仍unrelated。"
)

PAUSED_DRAFT_PROMPT = (
    "dialogue=paused的暂停草稿仍存在：继续原建群用对应draft编号和control/resume，"
    "不是start/create；查询不恢复、闲聊不修改。明确另建才start，不继承旧群用途或成员；"
    "多草稿指代不清则ambiguous/draft。转述、条件或名字中的继续不是恢复命令。"
)

LIFECYCLE_CANDIDATE_PROMPT = (
    "生命周期按本句目标区分：查看旧草稿=query/status；继续筹备原来的群=control/resume，"
    "active和paused都可resume，保留原draft，不是start或create。"
    "只有要求另一份新草稿才control/start且draft=null；只有要求把当前方案正式建成群才control/create。"
    "暂停筹备=control/pause；查询/修改但不创建=原操作+control/defer。"
    "例：接着弄刚才那个群吧→resume；看看刚才暂停的建群草稿→query；"
    "另外建个群→start；按名单正式建群→create。查询不恢复，恢复不创建，"
    "另建不继承旧字段，多草稿指代不清则ambiguous/draft；否定、转述、条件和名称值不是控制授权。"
)


def operation_instructions(payload, *, lifecycle_profile="baseline", decision_profile="baseline"):
    """Local generation hints use context state/length, never classify prose.

    No hints repair, reject, or change a proposal after model generation.
    Experimental generation guidance is opt-in; baseline bytes stay unchanged.
    """
    from .participant_generation_profiles import generation_instructions
    if lifecycle_profile != "baseline" and decision_profile != "baseline":
        raise ValueError("conflicting_participant_generation_profiles")
    base = generation_instructions(OPERATION_PROMPT, decision_profile)
    lifecycle = ""
    if payload.get("draftCount") == 0 and not payload.get("drafts"):
        lifecycle = EMPTY_DRAFT_PROMPT
    elif any(draft.get("dialogue") == "paused" for draft in payload.get("drafts", [])):
        lifecycle = PAUSED_DRAFT_PROMPT
    if lifecycle_profile == "gf36_candidate" and payload.get("drafts"):
        lifecycle = LIFECYCLE_CANDIDATE_PROMPT
    elif lifecycle_profile not in {"baseline", "gf36_candidate"}:
        raise ValueError("unsupported_lifecycle_guidance_profile")
    return (base + (PENDING_RESOLUTION_PROMPT if any(
        draft.get("pendingAmendments") for draft in payload.get("drafts", [])) else "")
        + (LONG_EVIDENCE_PROMPT if len(payload.get("text", "")) > 120 else "") + lifecycle)


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["set", "members", "count", "recommend", "select", "query", "control", "answer_identity", "withdraw_pending", "resolve_pending"]
    target: Literal["purpose", "name", "agentPolicy", "agent", "human", "total", "members", "proposal", "draft"] | None = None
    mode: Literal["add", "remove", "replace", "keep", "preserve", "keep_max", "keep_target", "max", "exact", "delta", "clear", "clear_max", "clear_target", "defer", "first", "more", "refresh",
                  "why", "compare", "status", "candidates", "create", "cancel", "pause", "resume", "start", "suggest", "complete", "partial"] | None = None
    value: StrictStr | StrictInt | list[StrictStr | StrictInt] | None = None
    evidence: StrictStr = Field(min_length=1, max_length=120)

    def protocol_errors(self):
        """Check field combinations separately from compact wire-shape validity.

        Keep legacy null/subject aliases already accepted by the compiler. No
        coercion, default, alternative action, or dropped sibling is produced.
        """
        targets, modes = {
            "set": ({"purpose", "name", "agentPolicy"}, {None, "suggest", "keep"}),
            "members": ({None, "human", "members"}, {"add", "remove", "replace", "keep", "preserve"}),
            "count": ({"agent", "human", "total"}, {"max", "exact", "delta", "clear", "clear_max", "clear_target", "keep", "keep_max", "keep_target"}),
            "recommend": ({None, "agent", "proposal"}, {"first", "more", "refresh"}),
            "select": ({None, "agent", "proposal"}, {None}),
            "query": ({None, "human", "members", "agent", "total", "proposal", "draft"}, {"why", "compare", "status", "candidates"}),
            "control": ({None, "draft"}, {"start", "create", "cancel", "pause", "resume", "defer"}),
            "answer_identity": ({"human"}, {None}),
            "withdraw_pending": ({None}, {None}),
            "resolve_pending": ({None}, {"complete", "partial"}),
        }[self.op]
        errors = []
        if self.target not in targets:
            errors.append("target")
        if self.mode not in modes or (self.op == "set" and self.mode == "suggest" and self.target != "name"):
            errors.append("mode")
        return errors


class OperationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    route: Literal["related", "unrelated", "ambiguous"]
    draft: StrictInt | None = Field(default=None, ge=1)
    ops: list[Operation] = Field(default_factory=list, max_length=8)
    ask: Literal["draft", "identity", "count", "count_base", "evidence", "proposal", "mixed", "too_complex", "query", "control"] | None = None
    # Internal provenance must not expand the provider or public operation schema.
    _raw_operations: list | None = PrivateAttr(default=None)
    _format_repairs: list[str] = PrivateAttr(default_factory=list)
    _raw_schema_valid: bool = PrivateAttr(default=True)
    _preserve_only_indices: set[int] = PrivateAttr(default_factory=set)
    _bound_person_refs: dict[str, str] | None = PrivateAttr(default=None)


def operation_output_schema():
    schema = OperationResult.model_json_schema()
    # Generate one canonical spelling; the parser still accepts documented
    # aliases from older adapters. This constrains generation, never rewrites
    # an already-produced proposal (including an invalid one).
    for branch in schema["$defs"]["Operation"]["properties"]["target"]["anyOf"]:
        if "enum" in branch:
            branch["enum"] = [v for v in branch["enum"] if v not in {"members", "proposal", "draft"}]
    for branch in schema["properties"]["ask"]["anyOf"]:
        if "enum" in branch:
            branch["enum"] = [v for v in branch["enum"] if v != "query"]

    def strict(node):
        if isinstance(node, dict):
            node.pop("default", None)
            node.pop("title", None)
            if node.get("type") == "object":
                node["required"] = list(node.get("properties", {}))
                node["additionalProperties"] = False
            for value in node.values():
                strict(value)
        elif isinstance(node, list):
            for item in node:
                strict(item)

    strict(schema)
    return schema


def parse_operation_result(raw):
    payload = json.loads(raw)
    original = deepcopy(payload)
    repairs = []
    try:
        OperationResult.model_validate(original)
        raw_valid = True
    except ValidationError:
        raw_valid = False
    if isinstance(payload, dict):
        for key in ("draft", "ask"):
            if payload.get(key) == "null":
                payload[key] = None
                repairs.append(f"{key}:literal_null")
        for index, op in enumerate(payload.get("ops", []) if isinstance(payload.get("ops"), list) else []):
            if isinstance(op, dict):
                for key in ("target", "mode", "value"):
                    if op.get(key) == "null" and not (key == "value" and op.get("op") in ("set", "members")):
                        op[key] = None
                        repairs.append(f"ops.{index}.{key}:literal_null")
                # Only lossless, unambiguous shapes. No new identity, missing
                # evidence, extra operation, arbitrary key or numeric coercion.
                if op.get("op") == "remove" and op.get("target") == "human" and op.get("mode") == "remove":
                    op["op"] = "members"
                    repairs.append(f"ops.{index}.op:human_remove_alias")
                values = op.get("value")
                if (op.get("op") == "members" and op.get("target") in (None, "human", "members")
                        and op.get("mode") == "replace" and isinstance(values, list) and len(values) == 1
                        and isinstance(values[0], list) and len(values[0]) == 2
                        and all(type(v) is str for v in values[0])):
                    op["value"] = values[0]
                    repairs.append(f"ops.{index}.value:unwrap_replacement_pair")
                elif (op.get("op") == "members" and op.get("target") in (None, "human", "members")
                        and op.get("mode") == "replace" and isinstance(values, list) and len(values) == 2
                        and all(isinstance(v, list) and len(v) == 1 and type(v[0]) is str for v in values)):
                    op["value"] = [v[0] for v in values]
                    repairs.append(f"ops.{index}.value:unwrap_replacement_singletons")
                if (op.get("op") == "select" and op.get("target") is None and op.get("mode") is None
                        and isinstance(values, list) and len(values) == 1 and type(values[0]) is int):
                    op["value"] = values[0]
                    repairs.append(f"ops.{index}.value:unwrap_selection_index")
                evidence = op.get("evidence")
                if isinstance(evidence, list) and len(evidence) == 1 and type(evidence[0]) is str:
                    op["evidence"] = evidence[0]
                    repairs.append(f"ops.{index}.evidence:unwrap_single_span")
    parsed = OperationResult.model_validate(payload)
    parsed._raw_operations = original.get("ops", [])
    parsed._format_repairs = repairs
    parsed._raw_schema_valid = raw_valid
    return parsed


def _value(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _people(context, drafts, resolver):
    from .participant_followup_bindings import identity_questions
    full = resolver.candidates(context)
    mentioned = str(context.text)
    existing = {p.directory_id for d in drafts for p in d.participants if p.kind == "human"}
    unresolved = {str(c.get("id")) for d in drafts for u in d.unresolved for c in u.get("candidates", [])}
    unresolved.update(str(p["id"]) for d in drafts for q in identity_questions(context, d, resolver)
                      for p in q["candidates"])
    references = {r for d in drafts for r in d.references}

    def rank(person):
        aliases = [str(a) for a in person.get("aliases", [])]
        if any(len(a) >= 2 and a in mentioned for a in aliases):
            return 0
        if person.get("id") in unresolved:
            return 1
        if person.get("id") in existing or references.intersection(aliases):
            return 2
        return 3

    # Stable order permits compilation to reconstruct exactly the same refs.
    visible = sorted(full, key=rank)[:12]
    return full, visible, {f"p{i + 1}": p for i, p in enumerate(visible)}


def _person_projection(person, ref, full):
    name = str(person.get("displayName", ""))
    aliases = [a for a in person.get("aliases", []) if a != person.get("id")]
    shared = set(aliases)
    matches = sum(bool(shared.intersection(p.get("aliases", []))) for p in full)
    return {"ref": ref, "name": name[:60], "roles": [str(r)[:24] for r in person.get("roleLabels", [])[:3]],
            "nameMatches": matches}


def _recent_referents(context, full):
    for message in reversed(context.external_context.get("participantRecentConversation", [])[-3:]):
        text = str(message.get("text", ""))[:120] if isinstance(message, dict) else ""
        matches = {p.get("id") for p in full if any(len(str(a)) >= 2 and str(a) in text
            for a in p.get("aliases", []) if a != p.get("id"))}
        if matches:
            return matches
    return set()


def _pending_quantity_projection(item):
    """Expose only existing, valid typed scope; opaque prose creates no slots.

    Do not expose a valid prefix of an invalid record: the model might mistake
    that prefix for the full requirement. The source record remains untouched.
    """
    from .participant_quantity_requirements import FIELD_SUBJECT, valid_slot

    slots = item.get("quantityRequirements")
    if (not isinstance(slots, list) or not slots or not all(valid_slot(slot) for slot in slots)
            or len({slot["field"] for slot in slots}) != len(slots)
            or item.get("quantityTargets") != sorted({FIELD_SUBJECT[slot["field"]] for slot in slots})):
        return {}
    return {"quantityRequirements": [{key: slot[key] for key in ("field", "relation", "value")}
                                     for slot in slots]}


def build_operation_context(context, drafts, resolver):
    from .continuation import recent_quantity_targets
    from .participant_recovery import focused_pending
    from .participant_pending import pending_source_complete

    full, visible, refs = _people(context, drafts, resolver)
    by_id = {p.get("id"): ref for ref, p in refs.items()}
    projected = []
    for index, draft in enumerate(drafts[:5], 1):
        proposals = draft.agent_recommendation.recommendations if draft.agent_recommendation else []
        human_count = sum(p.kind == "human" for p in draft.participants)
        # The interpreter and compiler must see the same trusted arithmetic base.
        bases = {target: _base_count(draft, target, {}) for target in ("agent", "human", "total")}
        projected.append({
            "n": index, "name": draft.display_name[:60], "purpose": draft.purpose[:180],
            "state": draft.status, "dialogue": draft.dialogue_state, "agentPolicy": draft.agent_policy,
            "quantityTargets": recent_quantity_targets(draft, context),
            "counts": {"human": human_count, "agent": len(draft.selected_agent_ids),
                "agentBaseKnown": bases["agent"] is not None,
                "agentBase": bases["agent"], "humanBase": bases["human"], "totalBase": bases["total"],
                "maxHuman": draft.max_humans, "maxTotal": draft.max_total_members, "maxAgent": draft.agent_limit,
                "maxAgentSource": draft.max_agents_source,
                "exactHuman": getattr(draft, "target_humans", None),
                "exactTotal": getattr(draft, "target_total_members", None),
                "exactAgent": getattr(draft, "target_agents", None)},
            "members": [{"ref": by_id.get(p.directory_id), "name": p.display_name[:60], "kind": p.kind}
                        for p in draft.participants[:16]],
            "memberCount": len(draft.participants),
            "selected": next((i + 1 for i, p in enumerate(proposals) if p.id == draft.selected_agent_recommendation_id), None),
            "questions": [{"id": q.get("id"), "revision": q.get("revision", draft.revision),
                           "field": str(q.get("field", ""))[:32], "prompt": str(q.get("prompt", ""))[:70]}
                          for q in draft.pending_questions[:4] if q.get("revision", draft.revision) == draft.revision],
            "questionCount": len(draft.pending_questions),
            "unresolved": [{"name": str(u.get("reference", ""))[:60], "matches": len(u.get("candidates", [])),
                "choices": [{"ref": by_id.get(c.get("id")), "name": str(c.get("displayName", ""))[:60]}
                            for c in u.get("candidates", [])[:4]]} for u in draft.unresolved[:6]],
            "unresolvedCount": len(draft.unresolved),
            "pendingAmendments": [{"id": item.get("id"),
                "text": str(item.get("originalText", item.get("text", "")))[:400],
                "textComplete": pending_source_complete(item),
                "reason": str(item.get("reason", ""))[:24], **_pending_quantity_projection(item)}
                for item in focused_pending(draft, context.text)],
            "pendingAmendmentCount": len(draft.pending_requirements),
            "proposals": [{"n": n + 1, "names": [a.display_name[:40] for a in p.agents[:8]],
                "capabilities": list(dict.fromkeys(cap for a in p.agents for cap in
                    [*getattr(a, "matched_required_capabilities", []), *getattr(a, "matched_optional_capabilities", [])]))[:8]}
                for n, p in enumerate(proposals[:5])],
            "proposalCount": len(proposals),
        })
        from .participant_followup_bindings import identity_questions
        questions = identity_questions(context, draft, resolver)
        if questions:
            projected[-1]["identityQuestions"] = [
                {"id": q["id"], "reference": q["reference"], "candidateCount": len(q["candidates"]),
                 "choices": [{"ref": by_id[p["id"]], "name": str(p.get("displayName", ""))[:60],
                              "roles": [str(r)[:24] for r in p.get("roleLabels", [])[:3]]}
                             for p in q["candidates"] if p["id"] in by_id]}
                for q in questions[:4]]
    recent = context.external_context.get("participantRecentConversation", [])[-3:]
    referents = _recent_referents(context, full)
    # Historical prose is useful to the host for reference resolution, but
    # replaying old imperatives next to the current utterance invites evidence
    # copying. The model only receives the resulting per-turn referents. Keep
    # the current verbatim source last and uniquely named `text`.
    historical = []
    for message in recent:
        if not isinstance(message, dict):
            continue
        source = str(message.get("text", ""))[:120]
        mentioned = [p for p in full if any(len(str(alias)) >= 2 and str(alias) in source
                     for alias in p.get("aliases", []) if alias != p.get("id"))]
        historical.append({"people": [by_id[p["id"]] for p in mentioned if p.get("id") in by_id],
                           "peopleCount": len(mentioned)})
    return {"drafts": projected, "draftCount": len(drafts),
        "people": [_person_projection(p, ref, full) for ref, p in refs.items()],
        "peopleCount": len(full), "peopleOmitted": len(full) > len(visible),
        # The current speaker is trusted event metadata, not a name guessed
        # from "I" in prose or from the first directory/draft participant.
        # Missing/hidden/cropped identity stays unknown; no directory bypass.
        "requesterRef": by_id.get(str(context.requester_id)),
        "recentReferent": by_id.get(next(iter(referents))) if len(referents) == 1 else None,
        "recent": historical, "textTruncated": len(context.text) > 1600, "text": context.text[:1600]}


_ASK = {
    "protocol": "本次解析结果的操作字段组合不符合协议，未执行任何修改；原草稿已保留，请重试。",
    "draft": "请引用对应建群卡片或说明群名，避免修改错误的草稿。",
    "identity": "人选尚不唯一，请补充姓名或引用具体候选；未修改名单。",
    "count": "请说明调整真人、Agent还是总人数，以及上限、确切数量或增减量。",
    "count_base": "当前尚未选定人数，不能把上限当作已有数量；请指定目标数量或先选择方案。",
    "evidence": "本条操作缺少明确依据，原草稿已保留；请明确要修改的内容。",
    "name_length": "群名需为 1 至 40 个字符，请提供完整且符合长度的名称；未截短或修改原草稿。",
    "proposal": "请指定当前方案编号，或说明要选哪一套；没有自动选择。",
    "mixed": "这句话包含尚不能一起执行的操作，请先明确本次要处理的建群事项。",
    "too_complex": "本条建群操作较多，请分成两条消息补充，尚未执行任何修改。",
    "query": "可以询问推荐原因、方案比较、当前名单或可选成员，请说明想了解哪项。",
    "control": "尚未获得针对当前名单的明确确认，请引用最新建群卡片说明要执行、暂停或取消。",
}


class _InvalidOperation(ValueError):
    pass


def _fail(code="evidence"):
    raise _InvalidOperation(code)


# Numeric representation and pre-LLM routing helpers only. These do not
# validate a semantic proposal; the compiler below never calls text classifiers.
def _integer(value):
    if type(value) is int:
        return value
    if not isinstance(value, str):
        return None
    text = value.strip().replace("两", "二").replace("〇", "零")
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    digits = {char: index for index, char in enumerate("零一二三四五六七八九")}
    if text and all(char in digits for char in text):
        return int("".join(str(digits[char]) for char in text))
    if not re.fullmatch(r"[一二三四五六七八九十百千]+", text):
        return None
    total, number = 0, 0
    for char in text:
        if char in digits:
            number = digits[char]
        else:
            total += (number or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            number = 0
    return total + number

_SUBJECTS = re.compile(r"agent|智能体|机器人|助手|真人|人类|同事|总成员|总人数|全部成员|总共|一共|全群|成员|人数", re.I)

def _subject(word):
    if re.fullmatch(r"agent|智能体|机器人|助手", word, re.I):
        return "agent"
    if word in {"真人", "人类", "同事", "人数"}:
        return "human"
    return "total"

def _explicit_count_targets(text):
    """Bind complete quantity subjects instead of borrowing their substrings."""
    result = set()
    for clause in re.split(r"[，,；;。！？!?\n]|其中|此外|另外|并且|同时", text):
        words = [match[0] for match in _SUBJECTS.finditer(clause)]
        has_agent = any(_subject(word) == "agent" for word in words)
        has_explicit_human = any(word in {"真人", "人类", "同事"} for word in words)
        has_roster_kind = any(_subject(word) in {"human", "agent"} for word in words)
        for word in words:
            # Agent目标人数 is an Agent constraint, not human-clear authority.
            if word == "人数" and has_agent and not has_explicit_human:
                continue
            if word in {"总共", "一共"} and has_roster_kind:
                continue
            result.add(_subject(word))
    return result

def _base_count(draft, target, edits):
    exact = {"agent": "target_agents", "human": "target_humans", "total": "target_total_members"}[target]
    if edits.get(exact) is not None:
        return edits[exact]
    if draft is None:
        return None
    if getattr(draft, exact, None) is not None:
        return getattr(draft, exact)
    if target == "agent":
        if edits.get("selected_agent_proposal"):
            return len(draft.agent_recommendation.recommendations[edits["selected_agent_proposal"] - 1].agents)
        if draft.selected_agent_ids:
            return len(draft.selected_agent_ids)
        # A pure-human draft is a known zero, unlike an unselected Agent
        # recommendation. Keep this function shared by the prompt and compiler.
        if (draft.agent_policy not in {"not_requested", "forbidden"}
                or draft.agent_recommendation or draft.agent_recommendation_error
                or draft.agent_request or draft.selected_agent_recommendation_id
                or any(p.kind == "agent" for p in draft.participants)):
            return None
        for requirement in draft.pending_requirements:
            targets = set(requirement.get("quantityTargets") or [])
            if "agent" in targets or (not targets and requirement.get("reason") in {"count", "count_base"}):
                # Earlier versions rejected a first literal addition because
                # zero was represented as null. That failed request is not an
                # executed count; allow its retry without discarding reminders.
                if requirement.get("reason") != "count_base":
                    return None
        return 0
    if draft.unresolved:
        return None
    if target == "human":
        return sum(p.kind == "human" for p in draft.participants)
    if draft.agent_policy == "requested" and not draft.selected_agent_ids:
        return None
    return len(draft.participants)


def _compile_operations(result, context, drafts, resolver):
    """Compile declared operations, never reinterpret the user's language.

    GF-31: source evidence is checked for literal provenance only. All semantic
    roles, negation, field scopes, selection and control intent belong to the
    model. Rejection is restricted to protocol, identity, scope and state.
    """
    from .participants import ParticipantEdit
    from .participant_field_constraints import FieldGuard, check_guards, FieldConstraintViolation, rejection_edit

    def rejected(code="evidence", grounded=False):
        return ParticipantEdit(action="clarify", clarification_reason=_ASK.get(code, _ASK["evidence"]),
            semantic_metrics={"rejectionCode": code}), (
                "llm_ops_ungrounded" if grounded else "llm_ops_ambiguous")

    if not isinstance(result, OperationResult):
        try:
            result = OperationResult.model_validate(result)
        except (ValidationError, TypeError):
            return rejected("protocol", True)
    if result.route == "unrelated":
        if result.ops or result.ask is not None:
            return rejected("protocol", True)
        return ParticipantEdit(action="ignore"), "llm_ops_unrelated"
    if result.route == "ambiguous":
        if result.ops:
            return rejected("protocol", True)
        return rejected(result.ask or "draft")
    if result.ask is not None:
        return rejected(result.ask)
    if len(context.text) > 1600 or len(drafts) > 5 or not result.ops:
        return rejected("too_complex")
    errors = [{"operationIndex": i, "op": op.op, "fields": fields}
              for i, op in enumerate(result.ops) if (fields := op.protocol_errors())]
    if errors:
        edit, mode = rejected("protocol", True)
        edit.semantic_metrics.update(protocolValid=False, protocolErrors=errors)
        return edit, mode
    if result.draft is None:
        if len(drafts) > 1:
            return rejected("draft")
        draft = drafts[0] if drafts else None
    elif not 1 <= result.draft <= len(drafts):
        return rejected("draft", True)
    else:
        draft = drafts[result.draft - 1]
    if draft is not None:
        if any(getattr(draft, field) != getattr(context, field) for field in
               ("tenant_id", "platform", "origin_group_key", "requester_id")):
            return rejected("draft", True)
        reply = context.external_context.get("participantReply") or {}
        if reply.get("draftId") and (
                not context.reply_to_message_id or reply["draftId"] != draft.id
                or reply.get("revision") != draft.revision
                or reply.get("requesterId", draft.requester_id) != draft.requester_id):
            return rejected("draft", True)
        if any(op.op == "control" and op.mode == "start" for op in result.ops):
            # Explicit new-draft control does not inherit the old draft's caps,
            # no-op field values, pending items, or ended status.
            draft = None
        elif draft.status in {"created", "cancelled", "blocked"} and any(op.op != "query" for op in result.ops):
            return rejected("draft", True)
    full, visible, refs = _people(context, drafts, resolver)
    if result._bound_person_refs is not None:
        # Reuse the original per-request projection, whose p numbering may
        # include other drafts. Only current exact IDs can be rebound; this
        # private map is not part of the model/public wire schema.
        rebound = {}
        for ref, identifier in result._bound_person_refs.items():
            matches = [person for person in full if str(person.get("id")) == identifier]
            if not re.fullmatch(r"p[1-9][0-9]*", ref) or len(matches) != 1:
                return rejected("identity", True)
            rebound[ref] = matches[0]
        if len({str(p["id"]) for p in rebound.values()}) != len(rebound):
            return rejected("identity", True)
        refs = rebound
    edit = {"action": "edit", "target_draft_id": draft.id if draft else None,
            "semantic_operations": [op.model_dump() for op in result.ops],
            "semantic_metrics": {"operationCount": len(result.ops), "validationPolicy": "objective-execution/1"}}
    controls, queries, mutation_indices, no_effect, guards = [], [], [], [], []
    protected_members, preserved_counts, policy_effects = set(), {}, set()
    count_indices, recommendation_indices = [], []
    recommendation_request = None
    writes = {}

    def write(field, value):
        # Two incompatible declared writes cannot be collapsed by last-write wins.
        if field in writes and writes[field] != value:
            _fail("mixed")
        if field in edit.get("clear_limits", []):
            _fail("count")
        writes[field] = value
        edit[field] = value

    def person(raw):
        if not isinstance(raw, str) or not raw or len(raw) > 120:
            _fail("identity")
        if raw in refs:
            return str(refs[raw]["id"])
        resolved = resolver.resolve(raw, context)
        if len(resolved) > 1:
            _fail("identity")
        if resolved:
            return str(resolved[0]["id"])
        # Unresolved literal names remain unresolved, never a guessed identity.
        if raw not in context.text or re.fullmatch(r"p[0-9]+", raw):
            _fail("identity")
        return raw

    try:
        for index, op in enumerate(result.ops):
            if op.evidence not in context.text:
                # Unique comma-width equivalence is a lossless provenance
                # check, not natural-language interpretation or span trimming.
                canonical = op.evidence.replace("，", ",")
                if "," not in canonical or context.text.replace("，", ",").count(canonical) != 1:
                    _fail("evidence")
                edit["semantic_metrics"].setdefault("normalizations", []).append("evidence_comma_width")
            value = op.value
            if op.op == "set":
                key = {"purpose": "purpose", "name": "display_name", "agentPolicy": "agent_policy"}[op.target]
                if op.mode == "keep":
                    if draft is None or value is not None:
                        _fail("protocol")
                    guards.append(FieldGuard(frozenset({key}), op.evidence))
                    no_effect.append(index)
                    continue
                if not isinstance(value, str) or not value.strip():
                    _fail("protocol")
                if key == "display_name":
                    if not 1 <= len(value) <= 40:
                        _fail("name_length")
                    edit["name_source"] = "suggested" if op.mode == "suggest" else "explicit"
                elif key == "agent_policy":
                    if value not in {"requested", "forbidden"}:
                        _fail("protocol")
                    policy_effects.add(value)
                    edit["refresh_agents"] = value == "requested"
                # Explicit names remain literal; purpose is the model's full
                # semantic value, not a second evidence span. Its current-turn
                # evidence is checked above; never rewrite or infer the value.
                if key == "display_name" and op.mode != "suggest" and value not in context.text:
                    _fail("evidence")
                if key in writes and writes[key] != value:
                    _fail("mixed")
                writes[key] = value
                if (draft is not None and value == getattr(draft, key)
                        and key != "agent_policy"
                        and (key != "display_name" or edit["name_source"] == draft.name_source)):
                    no_effect.append(index)
                    continue
                write(key, value)
                mutation_indices.append(index)
            elif op.op in {"members", "answer_identity"}:
                if op.op == "answer_identity":
                    from .participant_followup_bindings import validate_identity_answer
                    if (not isinstance(value, list) or len(value) != 2
                            or not all(isinstance(v, str) for v in value) or value[1] not in refs):
                        _fail("identity")
                    binding = validate_identity_answer(value[0], str(refs[value[1]]["id"]),
                        op.evidence, context, draft, resolver)
                    if binding is None or any(b["questionId"] == binding["questionId"]
                            for b in edit["semantic_metrics"].get("identityQuestionBindings", [])):
                        _fail("identity")
                    edit["semantic_metrics"].setdefault("identityQuestionBindings", []).append(binding)
                    edit.setdefault("add_references", []).append(binding["candidateId"])
                    mutation_indices.append(index)
                    continue
                if op.mode in {"keep", "preserve"} and value is None:
                    if draft is None:
                        _fail("draft")
                    protected_members.update(p.directory_id for p in draft.participants if p.kind == "human")
                    no_effect.append(index)
                    continue
                if not isinstance(value, list) or not 1 <= len(value) <= 30:
                    _fail("identity")
                people = [person(raw) for raw in value]
                if len(set(people)) != len(people):
                    _fail("identity")
                if index in result._preserve_only_indices or op.mode == "preserve":
                    if draft is None or op.mode not in {"keep", "preserve"}:
                        _fail("protocol")
                    current = {p.directory_id for p in draft.participants if p.kind == "human"}
                    if not set(people).issubset(current):
                        _fail("identity")
                    protected_members.update(people)
                    no_effect.append(index)
                    continue
                add, remove = [], []
                if op.mode == "add":
                    add = people
                elif op.mode == "remove":
                    remove = people
                elif op.mode == "replace":
                    if len(people) != 2:
                        _fail("protocol")
                    remove, add = people[:1], people[1:]
                else:
                    if draft is None:
                        add = people
                    else:
                        kept = set(people)
                        remove = [r for r in draft.references if r not in kept and not any(
                            str(p["id"]) in kept for p in resolver.resolve(r, context))]
                        add = people
                removal_ids = {str(p["id"]) for r in remove for p in resolver.resolve(r, context)}
                if context.requester_id in remove or context.requester_id in removal_ids:
                    _fail("identity")
                edit.setdefault("add_references", []).extend(add)
                edit.setdefault("remove_references", []).extend(remove)
                mutation_indices.append(index)
            elif op.op == "count":
                target = op.target
                maximum = {"agent": "max_agents", "human": "max_humans", "total": "max_total_members"}[target]
                exact = {"agent": "target_agents", "human": "target_humans", "total": "target_total_members"}[target]
                if op.mode in {"keep", "keep_max", "keep_target"}:
                    if draft is None or (value is not None and (op.mode != "keep" or type(value) is not int)):
                        _fail("protocol")
                    if op.mode == "keep":
                        preserved_counts[target] = _base_count(draft, target, {})
                        if preserved_counts[target] is None:
                            _fail("count_base")
                        if value is not None and value != preserved_counts[target]:
                            _fail("count")
                    else:
                        guards.append(FieldGuard(frozenset({maximum if op.mode == "keep_max" else exact}), op.evidence))
                    no_effect.append(index)
                    continue
                if op.mode in {"clear", "clear_max", "clear_target"}:
                    if value is not None:
                        _fail("protocol")
                    fields = [maximum] if op.mode == "clear_max" else [exact] if op.mode == "clear_target" else [maximum, exact]
                    for field in fields:
                        if field in writes:
                            _fail("count")
                    edit.setdefault("clear_limits", []).extend(fields)
                    mutation_indices.append(index)
                    continue
                if type(value) is not int:
                    _fail("protocol")
                number = value
                if op.mode == "delta":
                    if target in {"human", "total"} and any(o.op in {"members", "answer_identity"} for o in result.ops):
                        _fail("count_base")
                    base = _base_count(draft, target, {})
                    if base is None:
                        _fail("count_base")
                    number += base
                if not (0 if target == "agent" else 1) <= number <= (8 if target == "agent" else 10000):
                    _fail("count")
                write(maximum if op.mode == "max" else exact, number)
                if target == "agent":
                    policy = "forbidden" if number == 0 else "requested"
                    policy_effects.add(policy)
                    edit["agent_policy"] = policy
                    edit["refresh_agents"] = number != 0
                    if number:
                        count_indices.append(index)
                mutation_indices.append(index)
            elif op.op == "recommend":
                if value is not None and (type(value) is not int or not 1 <= value <= 5):
                    _fail("proposal")
                request = (op.mode, value)
                if recommendation_request is not None and recommendation_request != request:
                    _fail("proposal")
                recommendation_request = request
                recommendation_indices.append(index)
                if value is not None:
                    write("max_recommendations", value)
                edit.update(recommendation_mode=op.mode, refresh_agents=True, agent_policy="requested")
                policy_effects.add("requested")
                mutation_indices.append(index)
            elif op.op == "select":
                proposals = draft.agent_recommendation.recommendations if draft and draft.agent_recommendation else []
                if type(value) is not int or not 1 <= value <= min(5, len(proposals)):
                    _fail("proposal")
                write("selected_agent_proposal", value)
                edit["selection_evidence"] = op.evidence
                mutation_indices.append(index)
            elif op.op == "query":
                if value is not None:
                    values = value if isinstance(value, list) else [value]
                    proposals = draft.agent_recommendation.recommendations if draft and draft.agent_recommendation else []
                    if not values or any(type(v) is not int or not 1 <= v <= len(proposals) for v in values):
                        _fail("proposal")
                    edit.setdefault("query_proposals", []).extend(values)
                queries.append((index, op.mode))
            elif op.op == "withdraw_pending":
                if (draft is None or not isinstance(value, list) or not value
                        or not all(isinstance(v, str) for v in value)
                        or len(value) != len(set(value))):
                    _fail("protocol")
                from .participant_recovery import pending_items
                available = {r.get("id") for r in pending_items(draft)}
                if not set(value).issubset(available):
                    _fail("identity")
                edit.setdefault("withdraw_requirement_ids", []).extend(value)
                mutation_indices.append(index)
            elif op.op == "resolve_pending":
                from .participant_recovery import pending_items, focused_pending
                from .participant_pending import pending_source_complete, pending_source_digest
                if (draft is None or not isinstance(value, list) or len(value) < 2
                        or type(value[0]) is not str
                        or any(type(i) is not int or not 1 <= i <= len(result.ops) for i in value[1:])
                        or len(set(value[1:])) != len(value[1:])):
                    _fail("protocol")
                available = {r["id"]: r for r in pending_items(draft)}
                item = available.get(value[0])
                # Completion covers the entire model-visible requirement, not
                # a cropped prefix or a guessed legacy identity.
                visible_ids = {r["id"] for r in focused_pending(draft, context.text)}
                if item is None or value[0] not in visible_ids:
                    _fail("identity")
                if op.mode == "complete" and not pending_source_complete(item):
                    _fail("too_complex")
                linked = [result.ops[i - 1] for i in value[1:]]
                if any(not (
                        o.op == "set" and o.mode != "keep"
                        or o.op == "members" and o.mode in {"add", "remove", "replace", "keep"} and o.value is not None
                        or o.op == "count" and o.mode not in {"keep", "keep_max", "keep_target"}
                        or o.op in {"select", "answer_identity"}) for o in linked):
                    _fail("protocol")
                if any(r["requirement_id"] == value[0] for r in edit.get("pending_resolutions", [])):
                    _fail("mixed")
                edit.setdefault("pending_resolutions", []).append({
                    "requirement_id": value[0], "operation_indices": value[1:],
                    "mode": op.mode, "revision": draft.revision,
                    "source_digest": pending_source_digest(item), "evidence": op.evidence})
                mutation_indices.append(index)
            elif op.op == "control":
                if value is not None:
                    _fail("protocol")
                controls.append(op.mode)
        if len(policy_effects) > 1:
            _fail("mixed")
        if count_indices and recommendation_request == ("first", None):
            # Protocol-defined refresh effects are shared, not inferred from
            # verbs or evidence overlap. Both original operations stay audited.
            edit["semantic_metrics"]["sharedRecommendationEffects"] = [{
                "recommendationOperationIndex": i, "quantityOperationIndices": count_indices,
                "mode": "first", "preservesProposalCountAndPage": True} for i in recommendation_indices]
        removed = {str(p["id"]) for r in edit.get("remove_references", []) for p in resolver.resolve(r, context)}
        added = {str(p["id"]) for r in edit.get("add_references", []) for p in resolver.resolve(r, context)}
        if (removed.intersection(protected_members) or removed.intersection(added)
                or set(edit.get("remove_references", [])).intersection(edit.get("add_references", []))):
            _fail("mixed")
        if preserved_counts:
            current_humans = {p.directory_id for p in draft.participants if p.kind == "human"}
            final_humans = (current_humans - removed) | added
            selected = edit.get("selected_agent_proposal")
            final_agent_count = (len(draft.agent_recommendation.recommendations[selected - 1].agents)
                if selected else 0 if edit.get("agent_policy", draft.agent_policy) == "forbidden"
                else _base_count(draft, "agent", edit))
            for target, original in preserved_counts.items():
                current = (len(final_humans) if target == "human" else final_agent_count if target == "agent"
                           else len(final_humans) + final_agent_count if final_agent_count is not None else None)
                if current != original:
                    _fail("count")
                if target in {"agent", "total"} and edit.get("refresh_agents"):
                    exact = edit.get("target_agents", draft.target_agents)
                    if exact is None or (target == "agent" and exact != original):
                        _fail("count")
        if "defer" in controls:
            if len(controls) == 2 and set(controls) == {"resume", "defer"}:
                # GF37: explicitly resume preparation while forbidding creation.
                # Only dispatch flags are projected here: both model operations
                # remain in semantic_operations and decisionAudit, in original
                # order. Never infer this pair from the user's words.
                if draft is None:
                    _fail("draft")
                controls = ["resume"]
            else:
                if any(c != "defer" for c in controls) or not (mutation_indices or queries):
                    _fail("mixed")
                controls = []
            edit["defer_creation"] = True
        if edit.get("withdraw_requirement_ids") and (controls or queries or len(mutation_indices) != 1):
            _fail("mixed")
        if edit.get("pending_resolutions") and (controls or edit.get("defer_creation")
                or edit.get("withdraw_requirement_ids")):
            _fail("mixed")
        if edit.get("pending_resolutions"):
            edit["semantic_metrics"]["personBindings"] = {ref: str(person["id"]) for ref, person in refs.items()}
        if queries:
            if controls or len({mode for _, mode in queries}) != 1:
                _fail("mixed")
            query_kind = queries[0][1]
            if mutation_indices:
                if draft is None or min(i for i, _ in queries) < max(mutation_indices):
                    _fail("mixed")
                if edit.get("refresh_agents") and query_kind != "status":
                    _fail("mixed")
                edit.update(query_after_edit=True, query_kind=query_kind)
            else:
                edit.update(action="query", query_kind=query_kind)
        elif controls:
            if len(controls) != 1:
                _fail("mixed")
            command = controls[0]
            if command in {"cancel", "pause"} and mutation_indices:
                _fail("mixed")
            if command == "create":
                if draft is None:
                    _fail("draft")
                if mutation_indices:
                    edit["confirm_after_edit"] = True
                else:
                    edit["action"] = "confirm"
            elif command == "resume" and mutation_indices:
                edit["action"] = "edit"
            else:
                edit["action"] = {"cancel": "cancel", "pause": "pause", "resume": "show", "start": "start"}[command]
        elif not mutation_indices and no_effect:
            edit.update(action="query", query_kind="status")
        if draft is None and edit["action"] not in {"start", "query"}:
            _fail("draft")
        if edit.get("selected_agent_proposal") and edit.get("refresh_agents"):
            _fail("mixed")
        for key in ("add_references", "remove_references", "clear_limits", "query_proposals"):
            if key in edit:
                edit[key] = list(dict.fromkeys(edit[key]))
        check_guards(guards, draft, edits=edit)
        for maximum, target in (("max_agents", "target_agents"), ("max_humans", "target_humans"),
                                ("max_total_members", "target_total_members")):
            cap = edit.get(maximum, getattr(draft, maximum, 8 if maximum == "max_agents" else None))
            if maximum == "max_agents" and maximum not in edit and draft is not None:
                cap = draft.agent_limit
            if maximum in edit.get("clear_limits", []):
                cap = 8 if maximum == "max_agents" else None
            goal = None if target in edit.get("clear_limits", []) else edit.get(target, getattr(draft, target, None))
            if cap is not None and goal is not None and goal > cap:
                return ParticipantEdit(action="clarify",
                    clarification_reason=f"目标为{goal}，上限为{cap}，两项配置冲突；本轮未修改或建群。",
                    semantic_metrics={"rejectionCode": "count", "stateConflict": True,
                        "quantityConflict": {"target": target, "goal": goal, "cap": cap}}), "llm_ops_ambiguous"
        if guards:
            edit["semantic_metrics"]["fieldConstraints"] = [
                {"fields": sorted(g.fields), "evidence": g.evidence} for g in guards]
        if protected_members:
            edit["semantic_metrics"]["protectedMemberIds"] = sorted(protected_members)
        if preserved_counts:
            edit["semantic_metrics"]["preservedCountValues"] = preserved_counts
        if no_effect:
            edit["semantic_metrics"].update(ignoredNoops=len(no_effect), noEffectOperationIndices=no_effect)
            edit["semantic_operations"] = [op for i, op in enumerate(edit["semantic_operations"]) if i not in no_effect]
        return ParticipantEdit.model_validate(edit), "llm_ops"
    except FieldConstraintViolation as exc:
        return rejection_edit(exc), "llm_ops_ungrounded"
    except _InvalidOperation as exc:
        return rejected(str(exc), True)
    except (ValidationError, TypeError, KeyError):
        return rejected("protocol", True)


def compile_operations(result, context, drafts, resolver):
    """Immutable proposal boundary: validation never becomes another decision."""
    proposal = result.model_dump() if isinstance(result, OperationResult) else deepcopy(result)
    original_ops = deepcopy(proposal.get("ops", [])) if isinstance(proposal, dict) else []
    edit, mode = _compile_operations(result, context, drafts, resolver)
    no_effect = set(edit.semantic_metrics.get("noEffectOperationIndices", []))
    expected = [op for i, op in enumerate(original_ops) if i not in no_effect]
    def meaning(operations):
        return [{key: op.get(key) for key in ("op", "target", "mode", "value")} for op in operations]
    if edit.action not in {"clarify", "ignore"} and meaning(edit.semantic_operations) != meaning(expected):
        from .participants import ParticipantEdit
        edit = ParticipantEdit(action="clarify", clarification_reason="模型提案与编译结果不一致，未执行；请重新说明。",
                               semantic_metrics={"rejectionCode": "evidence", "decisionConflict": True})
        mode = "llm_ops_ungrounded"
    outcome = ("rejected" if edit.action == "clarify" else
               "unrelated" if edit.action == "ignore" else
               "no_effect" if not edit.semantic_operations else "validated")
    edit.semantic_metrics["decisionAudit"] = {
        "policy": "llm-decision-fidelity/1", "proposedRoute": proposal.get("route") if isinstance(proposal, dict) else None,
        "proposedAsk": proposal.get("ask") if isinstance(proposal, dict) else None,
        "proposedOperations": original_ops, "effectiveOperations": deepcopy(edit.semantic_operations),
        "outcome": outcome,
        "noEffectOperationIndices": edit.semantic_metrics.get("noEffectOperationIndices", []),
    }
    return edit, mode


__all__ = ["OPERATION_PROMPT", "Operation", "OperationResult", "operation_output_schema",
           "parse_operation_result", "build_operation_context", "compile_operations"]
