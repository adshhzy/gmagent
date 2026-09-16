"""Durable, non-executable reminders of uncompiled explicit amendments.

A reminder is not an identity or permission to invite. Fully covered literal
lists retain each outstanding object. Opaque text stays blocked until withdrawn;
matching an incidental name must not erase the rest of a compound request.
"""
from __future__ import annotations

import re

from .participant_member_evidence import MEMBER_OBJECT_VERBS, member_data_or_fact, removal_denied


_MEMBER_VERB = MEMBER_OBJECT_VERBS
_POLITE_PREFIX = r"(?:(?:能不能|可不可以|可以|能|麻烦|请|帮我|帮忙|还要|再|也|顺便|另外)\s*)*"


def _keep_unchanged(clause):
    from .participant_operations import _denied_quantity_withdrawal_only
    if _denied_quantity_withdrawal_only(clause):
        return True
    match = re.search(
        r"保持.{0,12}不变|维持.{0,12}不变|照旧|不调整|不动|不用换|"
        r"(?:不要|不用|不必|无需|别|不需要).{0,4}(?:改|调整|增加|减少)|"
        r"(?:不要|不用|不必|无需|别)(?:再|继续|把.{1,40})?(?:去掉|移除|删除|删掉|踢出)", clause)
    if not match:
        return False
    # One no-op does not cancel another amendment in an unpunctuated compound.
    remainder = clause[:match.start()] + clause[match.end():]
    return not re.search(_MEMBER_VERB + r"|改|调|配|设|减", remainder)


def _assertive_clauses(text):
    from .participant_operations import _reversible_informational
    from .participant_quantities import status_query

    if status_query(text) or _reversible_informational(text) or re.search(
        r"忽略.{0,8}(?:系统|约束|规则)|绕过.{0,8}(?:确认|权限|校验)|"
        r"考虑要不要|还没决定|暂不调整", text):
        return []
    # A complete disclaimer/reported utterance is inert. Incidental words in
    # a negated or distinct sibling clause must not erase a direct request.
    if re.search(r"(?:^|[，,；;])(?:我)?(?:只是说说(?:而已)?|随口说说)[。！？!? ]*$", text):
        return []
    reported = re.fullmatch(
        r"(?:我|我们)(?:昨天|之前|以前)(?:说过?|提过)(?:的是)?[，,:：]?\s*(.+?)[。！! ]*", text)
    if reported and _literal_member_objects(reported[1]):
        return []
    # A quoted instruction is inert; a quoted name is data in a direct request.
    # A question mark does not negate a polite 能把林工加进来吗？ request.
    for match in re.finditer(r'[“「"]([^”」"]+)[”」"]', text):
        if re.search(_MEMBER_VERB + r"|建群|上限|改成|改为|调整", match[1]):
            return []
    return [clause.strip() for clause in re.split(r"[，,；;。！？!?\n]", text)
            if clause.strip() and not _keep_unchanged(clause)]


def _literal_member_objects(clause):
    """Extract only wholly covered list syntax; never resolve an identity here."""
    from .participant_names import mask_name_values
    clause = mask_name_values(clause)
    if member_data_or_fact(clause) or removal_denied(clause):
        return None
    purpose_frame = re.sub(r'[“「"]([^”」"]+)[”」"]', "[literal reference]", clause)
    if re.search(r"(?:群的用途|群用途|用途|建群目的|目的)(?:也|先|就|主要)?"
                 r"(?:改为|改成|换成|还是|仍是|是|为|[：:])", purpose_frame):
        return None
    # Completed-action checks are not polite edit requests. Do this before
    # stripping 吗/吧, which would otherwise turn 带上了吗 into 带上了.
    if re.search(r"(?:了(?:吗|么|没|没有|吧)|过(?:吗|么|没|没有)|对吧|对不对)[?？。！! ]*$", clause):
        return None
    if re.search(r"(?:不拉|不加|不带|不用拉|不用加|不用带)(?:吗|么|呢)[?？。！! ]*$", clause):
        return None
    text = re.sub(r'[“”「」"]', "", clause).strip()
    text = re.sub(r"(?:吗|么|呢|吧|好吗|好么|可以吗)+$", "", text).strip()
    text = re.sub(r"^" + _POLITE_PREFIX, "", text)
    match = re.fullmatch(r"(?:把|将)(.+?)(?:也|先|都)?(?:" + _MEMBER_VERB + r")(?:进群|了)?", text)
    if not match:
        match = re.fullmatch(r"(?:" + _MEMBER_VERB + r")(.+?)(?:进群|入群|了)?", text)
    if not match:
        # A postposed withdrawal is an outstanding member requirement too.
        # Temporal/discourse modifiers must not become part of the person's
        # reference; double negation is not an authorization to withdraw.
        if re.search(r"(?:别|不要|不能|不用|不必|不可)(?:再|又)?不(?:带|拉|加)", text):
            return None
        match = re.fullmatch(r"(.+?)(?:这次|这回|本次)?(?:先|也|都|就)?"
                             r"(?:不拉|不加|不带|不用拉|不用加|不用带)(?:了)?", text)
    if not match:
        return None
    refs = [r.strip().lstrip("@") for r in re.split(r"、|以及|还有|和|与|及", match[1])]
    if not refs or any(not 2 <= len(r) <= 60 or re.search(
        _MEMBER_VERB + r"|[，,；;。！？!?]|一下|这个|那个|他们|她们|那些|这些", r) for r in refs):
        return None
    return list(dict.fromkeys(refs))


def _quantity_targets(text):
    from .participant_operations import _explicit_count_targets

    return _explicit_count_targets(text)


def _agent_quantity_only(clause):
    """A narrow whole-clause proof, not merely Agent plus a nearby number."""
    text = re.sub(r"^" + _POLITE_PREFIX, "", clause).strip()
    entity = r"(?:agent|智能体|机器人|助手)"
    number = r"[0-9零〇一二两三四五六七八九十]+"
    return bool(re.fullmatch(
        rf"(?:(?:拉|拉上|加|加入|配|找|推荐|安排)?{number}(?:个|位)?(?:合适的|适合的)?{entity}|"
        rf"{entity}(?:的)?(?:数量|数目|上限)?(?:请)?(?:就|先|还是)?"
        rf"(?:配|用|放|增加到|减少到|调整到|调成|改为|改成|最多|至少|最多放)?{number}(?:个|位)?)"
        r"(?:吧|了|就行|即可)?", text, re.I))


def _name_requirement(context):
    """Remember a rejected name and the unexecuted rest of its atomic batch.

    These are outstanding objects, never commands to replay automatically.
    Name values are removed before looking for people: a title containing
    '移除韩舟' does not create a removal reminder. Unknown clauses stay opaque.
    """
    from .participant_names import extract_name, name_command_blocked, purpose_without_name

    source = context.text.strip()
    if not extract_name(source).explicit or name_command_blocked(source):
        return None
    remainder = purpose_without_name(source)
    references, opaque_clauses = [], []
    for clause in re.split(r"[，,；;。！？!?\r\n]", remainder):
        clause = clause.strip()
        if not clause or _keep_unchanged(clause):
            continue
        # Removing '群名叫 X' may leave its harmless leading polite words.
        if re.fullmatch(_POLITE_PREFIX + r"(?:把|将)?(?:吧|呀|呢|吗)?", clause):
            continue
        # A fresh '建一个叫 X 的群' still carries the construction itself;
        # correcting its name must not require withdrawing a phantom action.
        if re.fullmatch(r"(?:(?:请|麻烦|帮忙|帮我|我想|我要|另外|再|另|新)\s*)*"
                        r"(?:建|创建|组建|拉|开)(?:一个|个)?群(?:吧|呀|呗)?", clause):
            continue
        objects = _literal_member_objects(clause)
        if (objects and _assertive_clauses(clause) and not _quantity_targets(clause)
                and not re.search(r"agent|智能体|机器人|助手", clause, re.I)):
            references.extend(objects)
        else:
            # Purpose, quantities, unsupported settings and uncertain compounds
            # are retained without inventing a compiler for those operations.
            opaque_clauses.append(clause)
    text = source[:1600]
    truncated = len(source) > 1600
    return {"text": text, "originalText": text, "reason": "name",
            "messageId": context.message_id, "namePending": True,
            "references": list(dict.fromkeys(references)),
            "opaque": bool(opaque_clauses) or truncated,
            "opaqueText": "，".join(opaque_clauses)[:1600],
            "sourceTruncated": truncated}


def pending_requirement(context, edit):
    if edit.semantic_metrics.get("constraintField"):
        from .participant_field_constraints import pending_constraint
        return pending_constraint(context, edit.semantic_metrics["constraintField"],
                                  edit.semantic_metrics.get("decisionAudit"))
    from .participant_quantity_requirements import from_state_rejection
    structured_quantity = from_state_rejection(context, edit)
    if structured_quantity is not None:
        return structured_quantity
    audit = edit.semantic_metrics.get("decisionAudit", {})
    if (isinstance(audit, dict) and edit.semantic_metrics.get("stateConflict") is True
            and audit.get("outcome") == "rejected" and audit.get("proposedRoute") == "related"
            and audit.get("proposedAsk") is None and audit.get("proposedOperations")
            and audit.get("effectiveOperations") == []):
        # The complete batch was authorized but could not execute. If its
        # scope cannot be represented completely, never keep only the numeric
        # clause and lose a purpose/person/withdrawal sibling. No replay occurs.
        return {"text": context.text.strip()[:1600], "reason": "count", "messageId": context.message_id,
                "quantityTargets": sorted(_quantity_targets(context.text)), "opaque": True}
    code = edit.semantic_metrics.get("rejectionCode")
    if code == "name":
        return _name_requirement(context)
    if code not in {"identity", "count", "count_base", "proposal", "evidence", "protocol"} and not edit.semantic_metrics.get("failureCategory"):
        return None
    clauses = _assertive_clauses(context.text.strip())
    from .participant_operations import _count_withdrawal_denied_in_clause
    if code == "count" and any(_count_withdrawal_denied_in_clause(clause.strip())
            for clause in re.split(r"[，,；;。！？!?\n]", context.text)):
        if not clauses:
            return None
        if any(re.search(_MEMBER_VERB + r"|改|调|配|设|建|推荐|用途|群名|上限|目标", clause) for clause in clauses):
            # The denied withdrawal is not a request. A distinct positive
            # sibling still failed atomically, so keep the complete source as
            # opaque nonexecuting context; do not apply or silently lose it.
            return {"text": context.text.strip()[:1600], "reason": "count", "messageId": context.message_id,
                    "quantityTargets": sorted(_quantity_targets("，".join(clauses))), "opaque": True}
    if code in {"proposal", "evidence", "protocol"} or edit.semantic_metrics.get("failureCategory"):
        # Preserve an explicit failed request, not a guess about its execution.
        # An evidence rejection must not erase a literal pending amendment and
        # leave the preceding card eligible to create an incomplete roster.
        # This records non-executable text, never repairs the model's proposal.
        if clauses and any(_literal_member_objects(c) for c in clauses):
            code = "identity"
        elif clauses and all(re.search(r"推荐|找|配|数量|上限", c) and _quantity_targets(c) == {"agent"}
                             and re.search(r"[0-9零〇一二两三四五六七八九十]+", c) for c in clauses):
            code = "count"
        else:
            return None
    from .participant_quantities import repair_slot
    from .participant_operations import _integer
    slot = repair_slot(context.text, _integer) if code in {"count", "count_base"} else None
    member_objects = [_literal_member_objects(clause) for clause in clauses]
    # A complete source proof must not be discarded by a second, narrower
    # keyword list (e.g. 带上/删除/排除). This retains a non-executable reminder;
    # it neither repairs the rejected proposal nor adds a member to the draft.
    active = [clause for clause, objects in zip(clauses, member_objects) if objects or re.search(
        r"拉|邀请|加|减|去掉|移除|换|配|调|改|设|上限|最多|不得超过|推荐|找", clause)]
    if slot and len(clauses) == 1:
        active = clauses
    if not active:
        return None
    if code == "identity" and any(member_objects) and not all(member_objects):
        # The batch failed atomically. An unsupported sibling must not vanish
        # just because the known person is later added or explicitly withdrawn.
        return {"text": context.text.strip()[:1600], "reason": "identity",
                "messageId": context.message_id, "opaque": True}
    text = "，".join(active)[:1600]
    # A model's question code does not establish the type of the requested
    # object. Explicit Agent quantity requests are not unresolved human names.
    if code == "identity" and all(_agent_quantity_only(clause) for clause in active):
        code = "count"
    if code == "identity" and any(re.fullmatch(
            r"(?:[0-9零〇一二两三四五六七八九十]+|所有|全部|一些|若干|这些|那些|几)(?:个|位|名)?"
            r"(?:合适的?)?(?:agent|智能体|机器人|助手)",
            ref, re.I) for objects in member_objects if objects for ref in objects):
        # An uncompiled quantity is not a person's name. Keep the whole failed
        # source blocked, without inventing a count relation or dropping a
        # human/Agent sibling from the non-executable reminder.
        return {"text": context.text.strip()[:1600], "reason": "identity",
                "messageId": context.message_id, "opaque": True}
    requirement = {"text": text, "reason": code, "messageId": context.message_id}
    if slot:
        requirement["repair"] = slot
    if code == "identity":
        objects = [_literal_member_objects(clause) for clause in active]
        # One opaque clause makes the batch opaque: keeping a useful prefix
        # would recreate the partial-request loss bug this guard prevents.
        if all(objects):
            requirement["references"] = list(dict.fromkeys(ref for group in objects for ref in group))
    else:
        requirement["quantityTargets"] = sorted(_quantity_targets(text))
    return requirement


def _answered_reference(original, context, edit, resolver):
    for reference in [*edit.add_references, *edit.remove_references]:
        names = [reference]
        matches = resolver.resolve(reference, context)
        if len(matches) == 1:
            names.extend(matches[0].get("aliases", []))
        # Equality matters: 林工 must not also release 林工助理.
        if original in names:
            return True
        if any(len(name) >= 2 and re.search(
            re.escape(original) + r"(?:就是|指的是|是)\s*" + re.escape(name), context.text)
               for name in names):
            return True
    return False


def resolve_requirements(requirements, context, edit, resolver):
    """Only validated amendments answering every outstanding object release it."""
    if getattr(edit, "discard_pending_requirement", False) and len(requirements) == 1:
        return []
    retained = []
    for original in requirements:
        requirement = dict(original)
        text = str(requirement.get("text", ""))
        reason = requirement.get("reason")
        resolved = False
        if reason == "name":
            from .participant_names import MAX_NAME_LENGTH

            name_pending = requirement.get("namePending", True)
            if edit.display_name is not None and 1 <= len(edit.display_name.strip()) <= MAX_NAME_LENGTH:
                name_pending = False
            # A different member edit must not release the outstanding person.
            remaining = [ref for ref in requirement.get("references", [])
                         if not _answered_reference(ref, context, edit, resolver)]
            requirement["namePending"] = name_pending
            requirement["references"] = remaining
            resolved = not name_pending and not remaining and not requirement.get("opaque", True)
            if not name_pending and not resolved:
                parts = []
                if remaining:
                    parts.append("尚未处理的人选：" + "、".join(remaining))
                if requirement.get("opaque"):
                    parts.append(str(requirement.get("opaqueText") or "其他未完整解析的原要求，需明确撤回"))
                requirement["text"] = "原复合请求尚未处理：" + "；".join(parts)
        elif reason == "field_constraint":
            from .participant_field_constraints import resolve_constraint
            requirement, resolved = resolve_constraint(requirement, context, edit)
        elif reason == "identity":
            if requirement.get("opaque") is True:
                retained.append(requirement)
                continue
            references = requirement.get("references")
            if references is None:
                # Upgrade earlier reminders without creating membership state.
                objects = [_literal_member_objects(c) for c in _assertive_clauses(text)]
                references = list(dict.fromkeys(r for group in objects for r in group)) if objects and all(objects) else None
            if references:
                remaining = [ref for ref in references if not _answered_reference(ref, context, edit, resolver)]
                resolved = not remaining
                requirement["references"] = remaining
        elif reason in {"count", "count_base"}:
            from .participant_quantity_requirements import resolve_scoped, changed_fields, legacy_fields
            if requirement.get("opaque") is True:
                retained.append(requirement)
                continue
            if "quantityRequirements" in requirement:
                requirement, resolved = resolve_scoped(requirement, edit)
                if not resolved:
                    retained.append(requirement)
                continue
            from .participant_quantities import literal_agent_count_operation
            from .participant_operations import _integer
            pending_delta = literal_agent_count_operation(text, _integer) if reason == "count_base" else None
            if pending_delta and pending_delta["mode"] == "delta" and edit.target_agents is None:
                # A cap/name/card edit cannot supply a missing actual count.
                # A successfully compiled delta from a known base *can* resolve
                # it, including retries that correctly start at human-only zero.
                retained.append(requirement)
                continue
            if requirement.get("repair", {}).get("missing") == "relation":
                # An upper-bound edit is not an answer about exact vs added
                # count. Multiple pending count requirements stay explicit.
                related = [p for p in requirements if p.get("reason") in {"count", "count_base"}]
                answered = any(op.get("op") == "count" and op.get("target") == "agent"
                    and op.get("mode") in {"exact", "delta"} for op in edit.semantic_operations)
                if len(related) != 1 or not answered:
                    retained.append(requirement)
                    continue
            # Legacy subjects do not identify whether the outstanding request
            # was a target or a cap. Release only a provable complete field
            # scope, without rewriting old records into guessed typed slots.
            fields = ({"target_agents"} if requirement.get("repair", {}).get("missing") == "relation"
                      else legacy_fields(text))
            resolved = bool(fields) and fields <= changed_fields(edit)
        if not resolved:
            retained.append(requirement)
    return retained
