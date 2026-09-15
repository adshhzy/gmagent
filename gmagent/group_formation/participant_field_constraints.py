"""Read-only, source-owned field guards, separate from model-proposed writes.

The finite grammar recognizes explicit field preservation, not arbitrary intent.
Unknown clauses stay with the semantic compiler. Guards never generate edits or
borrow previous user instructions. The final draft is checked inside the CAS
transaction, before registration, including derived changes such as cap shrink.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .participant_names import mask_name_values


LABELS = {
    "display_name": "群名", "purpose": "群用途", "human_roster": "真人名单",
    "agent_roster": "Agent名单", "agent_policy": "Agent需求",
    "target_humans": "真人目标人数", "max_humans": "真人人数上限",
    "target_agents": "Agent目标人数", "max_agents": "Agent人数上限",
    "target_total_members": "总成员目标人数", "max_total_members": "总成员人数上限",
}
_NUMBER = r"[0-9零〇一二两三四五六七八九十]+"
_SUBJECT = r"Agent|agent|智能体|机器人|真人|人类|总成员|总人数"
_KEEP = r"(?:先|暂时)?(?:保持不变|维持不变|不变|照旧|别动|不动|不要改|不调整)"
_OTHER = re.compile(rf"(?:其他|其它|其余)(?:的)?(?:字段|配置|设置)?(?:都|全部)?{_KEEP}(?:吧)?")
_NAMED = re.compile(rf"(?P<field>群名|群用途|用途|建群目的|真人名单|Agent名单|agent名单|"
    rf"(?:{_SUBJECT})(?:的)?(?:人数|数量)?(?:上限|目标(?:人数|数量)?))"
    rf"(?:也)?(?P<keep>(?:先|暂时)?(?:(?:保持|维持)(?P<number>{_NUMBER})(?:个|位|名)?(?:不变)?|{_KEEP}))(?:吧)?")
_CEILING_LINE = re.compile(rf"(?P<subject>{_SUBJECT})(?P<number>{_NUMBER})(?:个|位|名)(?:的)?(?:线|上限){_KEEP}")
_ROSTER_UNCHANGED = re.compile(r"(?P<scope>真人|人类|Agent|agent)?(?:成员)?名单(?:先|暂时)?(?:留着|保持不变|维持不变|不动|别动)(?:吧)?")
_QUANTITY_FIELD = rf"(?:{_SUBJECT})(?:的)?(?:人数|数量)?(?:上限|(?:精确|确切|固定)?目标(?:人数|数量)?)"
_WITHDRAWAL_DENIAL = r"(?:不要|别|不能|不允许|不准|不得|禁止|不想|不愿意|不用|无需|不必)"
_WITHDRAWAL = r"(?:取消|解除|撤回|撤销|去掉|删掉)"
_QUANTITY_PRESERVATIONS = tuple(re.compile(pattern, re.I) for pattern in (
    rf"(?:请)?(?:先|暂时)?{_WITHDRAWAL_DENIAL}(?:再)?{_WITHDRAWAL}(?P<field>{_QUANTITY_FIELD})(?:了|吧)?",
    rf"(?:请)?(?:先|暂时)?{_WITHDRAWAL_DENIAL}(?:再)?(?:把|将)(?P<field>{_QUANTITY_FIELD}){_WITHDRAWAL}(?:了|吧)?",
    rf"(?P<field>{_QUANTITY_FIELD})(?:先|暂时)?{_WITHDRAWAL_DENIAL}(?:再)?{_WITHDRAWAL}(?:了|吧)?",
))
FIELD_GUARD_PROMPT = (
    "fieldGuards为宿主已提取的不变字段约束，不为对应分句输出操作；只翻译其他修改/查询。"
    "仅有不变要求时query/status。上限不变不是目标或名单不变；其他不变不是preserve_people或count/keep。"
)


@dataclass(frozen=True)
class FieldGuard:
    fields: frozenset[str]
    evidence: str
    literal: int | None = None


class FieldConstraintViolation(ValueError):
    def __init__(self, field, evidence):
        self.field, self.evidence = field, evidence
        super().__init__(f"要求保持{LABELS[field]}不变，但本轮操作或现状与该要求冲突；本轮名单和配置未修改，要求保留待处理，请明确修正或撤回后再建群。")


def _field(label):
    if label in {"群名", "用途", "群用途", "建群目的", "真人名单", "Agent名单", "agent名单"}:
        return {"群名": "display_name", "用途": "purpose", "群用途": "purpose", "建群目的": "purpose",
                "真人名单": "human_roster", "Agent名单": "agent_roster", "agent名单": "agent_roster"}[label]
    stem = "total_members" if label.startswith(("总成员", "总人数")) else "humans" if label.startswith(("真人", "人类")) else "agents"
    return ("max_" if label.endswith("上限") else "target_") + stem


def _clauses(text):
    # Quoted field data must never become a guard or an exception scope.
    masked = mask_name_values(text)
    masked = re.sub(r'[「“"‘][^」”"’]*[」”"’]', "[field-data]", masked)
    return [c.strip() for c in re.split(r"[，,；;。！？!?\n]", masked) if c.strip()]


def _explicit_edit_fields(clause):
    """Narrow source exceptions for 'everything else'; not model authority."""
    if re.search(r"如果|假如|假设|转述|(?:同事|他|她|老板|有人)说|不改|别改|不要改", clause):
        return set()
    if re.match(r"(?:请|只|仅|把|先|帮我)*(?:群名)(?:改为|改成|叫|设为)", clause):
        return {"display_name"}
    if re.match(r"(?:请|只|仅|把|先)*(?:用途|群用途|建群目的)(?:改为|改成|设为)", clause):
        return {"purpose"}
    match = re.fullmatch(rf"(?:请|只|仅|把|先)*(?P<subject>{_SUBJECT})(?:的)?(?:人数|数量)?"
        rf"(?P<kind>上限|目标(?:人数|数量)?|人数限制|限制)(?:改成|改为|调到|调成|设为|撤掉|取消|解除)"
        rf"(?:{_NUMBER}(?:个|位|名)?)?(?:吧)?", clause, re.I)
    # '人数限制' already consumed by the optional prefix in some readings.
    if not match:
        return set()
    stem = "total_members" if match['subject'] in {"总成员", "总人数"} else "humans" if match['subject'] in {"真人", "人类"} else "agents"
    if match['kind'] in {"人数限制", "限制"}:
        return {"target_" + stem, "max_" + stem}
    return {("max_" if match['kind'] == "上限" else "target_") + stem}


def source_guards(text):
    from .participant_operations import _integer, _reversible_informational
    clauses = _clauses(text)
    guards = []
    for clause in clauses:
        if _reversible_informational(clause) or re.search(r"(?:同事|朋友)说", clause):
            continue
        if _OTHER.fullmatch(clause):
            exceptions = set().union(*(_explicit_edit_fields(c) for c in clauses))
            guards.append(FieldGuard(frozenset(set(LABELS) - exceptions), clause))
        elif match := _ROSTER_UNCHANGED.fullmatch(clause):
            scope = match["scope"]
            fields = ({"human_roster"} if scope in {"真人", "人类"} else
                      {"agent_roster"} if scope else
                      {"human_roster", "agent_roster", "agent_policy"})
            guards.append(FieldGuard(frozenset(fields), clause))
        elif match := _NAMED.fullmatch(clause):
            literal = _integer(match['number']) if match['number'] else None
            guards.append(FieldGuard(frozenset({_field(match['field'])}), clause, literal))
        elif match := _CEILING_LINE.fullmatch(clause):
            guards.append(FieldGuard(frozenset({_field(match['subject'] + "上限")}), clause, _integer(match['number'])))
    return guards


def guard_projection(text):
    return [{"keep": sorted(g.fields), "evidence": g.evidence,
             **({"assert": g.literal} if g.literal is not None else {})} for g in source_guards(text)]


def quantity_preservation_operation(op, context, draft):
    """Bind an explicit keep/null proposal to its one complete quantity field.

    This is deliberately not a source_guards rule: 'cannot cancel the cap' does
    not forbid a separately requested cap adjustment when the model proposes
    only that adjustment. When the model explicitly asserts keep, the assertion
    must constrain the whole batch; it cannot be silently dropped for a query.
    Unknown tails, truncated evidence, polite clear requests and wrong subjects
    do not constitute this protocol operation.
    """
    if draft is None:
        return None
    return _quantity_preservation_assertion(op, context)


def _quantity_preservation_assertion(op, context):
    """Source/shape proof only; does not read, guess or write a prior value."""
    if (op.op != "count" or op.mode != "keep"
            or op.target not in {"agent", "human", "total"} or op.value is not None):
        return None
    evidence = op.evidence.strip()
    if evidence not in _clauses(context.text):
        return None
    compact = re.sub(r"\s+", "", evidence)
    match = next((match for pattern in _QUANTITY_PRESERVATIONS
                  if (match := pattern.fullmatch(compact))), None)
    if match is None:
        return None
    field = _field(match["field"])
    stem = {"agent": "agents", "human": "humans", "total": "total_members"}[op.target]
    if field not in {"max_" + stem, "target_" + stem}:
        return None
    return FieldGuard(frozenset({field}), evidence)


def constraint_operation(op, guards, draft):
    """Equivalent no-write representations only; never drop a bad write sibling."""
    if draft is None:
        return False
    matching = [g for g in guards if op.evidence == g.evidence]
    if not matching:
        return False
    fields = set().union(*(g.fields for g in matching))
    if op.op == "members" and op.mode == "keep" and op.target in {"human", "members", None} and op.value is None:
        # A quantity keep assertion must not make an unrelated roster action
        # valid just because the two operations reuse the same evidence. Only
        # explicit roster preservation has this no-write member representation;
        # "other fields" remains a source guard, not a guessed member action.
        named = _NAMED.fullmatch(op.evidence)
        roster = (_ROSTER_UNCHANGED.fullmatch(op.evidence)
                  or (named and named["field"] == "真人名单"))
        return bool(roster and "human_roster" in fields
                    and fields <= {"human_roster", "agent_roster", "agent_policy"})
    if op.op == "count" and op.mode in {"keep", "max"} and op.target in {"agent", "human", "total"}:
        own = {"agent": {"max_agents", "target_agents"}, "human": {"max_humans", "target_humans"},
               "total": {"max_total_members", "target_total_members"}}[op.target]
        if op.mode == "keep" and op.value is None:
            # "Other fields" is not a quantity assertion. A count may bind only
            # the fields of its own explicit subject, never one convenient
            # overlap with a wider roster/name/policy protection.
            return bool(fields) and fields <= own
        if type(op.value) is int and len(fields) == 1 and fields <= own:
            field = next(iter(fields))
            if op.mode == "max" and not field.startswith("max_"):
                return False
            return getattr(draft, field) == op.value and any(g.literal == op.value for g in matching)
    return False


def _value(draft, field):
    if field == "human_roster":
        return (frozenset(draft.references), frozenset(p.directory_id for p in draft.participants if p.kind == "human"))
    if field == "agent_roster":
        return frozenset(draft.selected_agent_ids)
    return getattr(draft, field)


def check_guards(guards, prior, after=None, edits=None):
    if prior is None:
        return
    for guard in guards:
        for field in sorted(guard.fields):
            before = _value(prior, field)
            if guard.literal is not None and before != guard.literal:
                raise FieldConstraintViolation(field, guard.evidence)
            if after is not None and _value(after, field) != before:
                raise FieldConstraintViolation(field, guard.evidence)
            if edits is not None and field == "human_roster" and (edits.get("add_references") or edits.get("remove_references")):
                raise FieldConstraintViolation(field, guard.evidence)
            if edits is not None and field == "agent_roster" and (edits.get("selected_agent_proposal")
                    or edits.get("refresh_agents")
                    or (edits.get("agent_policy") is not None and edits["agent_policy"] != prior.agent_policy)):
                raise FieldConstraintViolation(field, guard.evidence)
            if edits is not None and field not in {"human_roster", "agent_roster"}:
                value = edits.get(field)
                if field in edits.get("clear_limits", []):
                    value = 8 if field == "max_agents" else None
                    if value != before:
                        raise FieldConstraintViolation(field, guard.evidence)
                elif value is not None and value != before:
                    raise FieldConstraintViolation(field, guard.evidence)
                # Cap lowering may clear an old exact goal in apply().
                if field.startswith("target_") and before is not None:
                    cap = edits.get(field.replace("target_", "max_"))
                    if cap is not None and cap < before:
                        raise FieldConstraintViolation(field, guard.evidence)


def rejection_edit(exc):
    from .participants import ParticipantEdit
    return ParticipantEdit(action="clarify", clarification_reason=str(exc),
        semantic_metrics={"rejectionCode": "evidence", "constraintField": exc.field,
                          "constraintEvidence": exc.evidence})


def _audited_quantity_guards(context, audit):
    """Re-prove assertions from an atomically rejected original proposal."""
    if (not isinstance(audit, dict) or audit.get("outcome") != "rejected"
            or audit.get("proposedRoute") != "related" or audit.get("proposedAsk") is not None
            or audit.get("effectiveOperations") != [] or not isinstance(audit.get("proposedOperations"), list)):
        return []
    from .participant_operations import Operation
    guards = []
    for raw in audit["proposedOperations"]:
        try:
            operation = Operation.model_validate(raw)
        except (ValueError, TypeError):
            continue
        guard = _quantity_preservation_assertion(operation, context)
        if guard is not None:
            guards.append(guard)
    return guards


def _plain_status_clause(clause):
    """Closed read-only clause proof; an unknown edit tail is not discarded."""
    from .participant_quantities import status_query
    return status_query(clause) or bool(re.fullmatch(
        r"(?:请|帮我)?(?:看看|看一下|看下|查看|列出|展示|给我看)(?:当前|现在|现有)?"
        r"(?:的)?(?:名单|设置|配置|人数|数量|方案)(?:一下|吧)?", clause))


def pending_constraint(context, field, audit=None):
    """Keep the whole failed request, including unclassified remainders."""
    from .participant_pending import _literal_member_objects
    guards = source_guards(context.text)
    declared_guards = _audited_quantity_guards(context, audit)
    declared_reason = (any(field in guard.fields for guard in declared_guards)
                       and not any(field in guard.fields for guard in guards))
    guards.extend(declared_guards)
    if field not in LABELS or not any(field in guard.fields for guard in guards):
        return None
    # A keep assertion is not an unexecuted request to change the kept field.
    # Preserve only the source's actual unfinished edits, or an opaque tail.
    fields, opaque, outstanding = (set() if declared_reason else {field}), False, False
    for clause in _clauses(context.text):
        if any(clause == guard.evidence for guard in guards):
            continue
        if declared_reason and _plain_status_clause(clause):
            continue
        requested = _explicit_edit_fields(clause)
        if not requested and _literal_member_objects(clause):
            requested = {"human_roster"}
        fields.update(requested)
        outstanding = True
        if not requested:
            opaque = True
    if declared_reason and not outstanding:
        # A rejected pure preservation/status batch has no amendment to retain.
        # Do not turn an execution guard or model error into a phantom blocker.
        return None
    return {"text": context.text[:1600], "reason": "field_constraint", "messageId": context.message_id,
            "remainingFields": sorted(fields), "opaque": opaque}


def resolve_constraint(requirement, context, edit):
    """Only current explicit edits resolve fields; never replay old operations."""
    from .participant_pending import _literal_member_objects
    addressed = set()
    for clause in _clauses(context.text):
        addressed.update(_explicit_edit_fields(clause))
        if _literal_member_objects(clause) and (edit.add_references or edit.remove_references):
            addressed.add("human_roster")
    # A mentioned field that was not actually proposed for mutation is no answer.
    changed = {field for field in LABELS if field not in {"human_roster", "agent_roster"}
               and (getattr(edit, field, None) is not None or field in edit.clear_limits)}
    if edit.add_references or edit.remove_references:
        changed.add("human_roster")
    remaining = set(requirement.get("remainingFields", [])) - (addressed & changed)
    return {**requirement, "remainingFields": sorted(remaining)}, not remaining and not requirement.get("opaque", True)
