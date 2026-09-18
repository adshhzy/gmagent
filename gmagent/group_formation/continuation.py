"""Bounded, actor-scoped conversation routing. No generic intent calls or writes."""
from __future__ import annotations

import os
import json
import re
import time
from datetime import datetime

from .participant_names import mask_name_values


def setting(name, default, minimum, maximum):
    try:
        return max(minimum, min(maximum, int(os.getenv(name, str(default)))))
    except (TypeError, ValueError):
        return default


def window_seconds():
    return setting("GM_PARTICIPANT_CONTINUATION_WINDOW_SECONDS", 180, 0, 1800)


def timeout_seconds():
    return setting("GM_PARTICIPANT_CONTINUATION_TIMEOUT_SECONDS", 3, 1, 8)


def reply_binding(store, group_key, reply_id):
    """Read a trusted card payload by exact outbox id; never scan other groups."""
    if not reply_id:
        return None
    outbox_id = str(reply_id).removeprefix("im:")
    if not outbox_id.startswith("out_"):
        return None
    query = "SELECT payload_json FROM outbox WHERE id=? AND group_key=? AND channel='im'"
    if store.shared_across_replicas:
        query = query.replace("?", "%s")
    with store._connection() as connection:
        row = connection.execute(query, (outbox_id, group_key)).fetchone()
    if not row:
        return {"kind": "unknown"}
    raw = row["payload_json"]
    payload = raw if isinstance(raw, dict) else json.loads(raw)
    draft = payload.get("groupDraft") or {}
    if not draft.get("id"):
        return {"kind": "other"}
    return {"draftId": draft["id"], "revision": draft.get("revision"), "requesterId": draft.get("requesterId")}


def is_recent(draft, now=None):
    return (draft.dialogue_state == "active" and draft.last_related_at > 0
            and (time.time() if now is None else now) - draft.last_related_at < window_seconds())


_NUMBER = r"[0-9零〇一二两三四五六七八九十百千]+"
_QUANTITY_ACTION = re.compile(r"增加|再加|再增|减少|减去|再减|增至|减至|改成|改为|改到|调到|调成|调整|设置|设为|上限|最多|至少|只留|只要|目标|总共|一共")
_QUANTITY_REPORT = re.compile(r"新闻|报道|据说|他说|她说|例如|比如|假如|如果|假设|如何|怎么|增加了|减少了|[“\"「]")
_SHORT_QUANTITY = re.compile(
    rf"^(?:那(?:就)?|嗯[，,]?|请|麻烦)?(?:就)?(?:改成|改为|改到|调到|调成|调整为|调整到|再加|再增|再减|增加|减少)\s*{_NUMBER}\s*(?:个|位|人)?(?:吧|就行|即可|可以吗|好吗)?[。？！?! ]*$")
_GENERIC_NAMES = {"新建协作群", "群", "个群", "一个群"}


def _generic_name(draft):
    """A user may deliberately choose the same text as a default title."""
    return (getattr(draft, "name_source", "legacy") != "explicit"
            and draft.display_name in _GENERIC_NAMES)


def _explicit_quantity_targets(text):
    """Cheap candidate evidence, not a parser and never authority to mutate."""
    text = mask_name_values(text)
    if _QUANTITY_REPORT.search(text):
        return []
    targets = set()
    for part in re.split(r"[，,。；;！!？?]", text):
        if (not re.search(_NUMBER, part) or not _QUANTITY_ACTION.search(part)
                or re.search(r"不要(?:再)?(?:改|调|增加|减少)|不(?:用|需要)(?:改|调)", part)
                or re.search(r"预算|费用|成本|价格|版本|型号|温度|token|字符", part, re.I)
                or re.search(rf"{_NUMBER}\s*(?:页|元|块|秒|分钟|小时|天|%)", part)):
            continue
        if re.search(r"Agent|智能体|机器人|助手", part, re.I):
            targets.add("agent")
        if re.search(r"总人数|总成员|全部成员|总共|一共", part):
            targets.add("total")
        elif re.search(r"真人|人类|同事|人数|成员数", part):
            targets.add("human")
    return sorted(targets)


def recent_quantity_targets(draft, context):
    """Only a bounded, same-actor quantity anchor may ground an omitted subject.

    Host-projected history may include a just-missed explicit quantity request.
    Without its trusted timestamp it must instead be an accepted source message
    of this recent draft. Neither generic task state nor assistant prose counts.
    """
    if draft.status in {"created", "cancelled"} or draft.dialogue_state != "active":
        return []
    now, window = time.time(), window_seconds()
    if not window:
        return []
    for message in reversed(context.external_context.get("participantRecentConversation") or []):
        if message.get("authorId") != context.requester_id:
            continue
        timestamp = message.get("timestamp")
        if timestamp is None:
            if not is_recent(draft, now) or message.get("messageId") not in draft.source_message_ids:
                continue
        else:
            try:
                try:
                    at = float(timestamp)
                except (TypeError, ValueError):
                    parsed_at = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
                    if parsed_at.tzinfo is None:
                        continue
                    at = parsed_at.timestamp()
                age = now - at
            except (TypeError, ValueError):
                continue
            if not 0 <= age < window:
                continue
        text = str(message.get("text") or "")
        targets = _explicit_quantity_targets(text)
        if targets:
            return targets
        # A newer numeric topic invalidates an older implicit count referent.
        # Ordinary nonnumeric chat can be interleaved without erasing the draft.
        if re.search(_NUMBER, text) and message.get("messageId") not in draft.source_message_ids:
            return []
    if not is_recent(draft, now):
        return []
    return sorted({op.get("target") for op in draft.routing_trace.get("operations", [])
                   if op.get("op") == "count" and op.get("target") in {"agent", "human", "total"}})


def _quantity_source_focus(drafts, context):
    """Explicit count edits may resume one consistently referenced draft.

    Only server-supplied recent source IDs count. This intentionally does not
    authorize bare confirmation or extend the window for short count anaphora.
    """
    owners = set()
    for message in context.external_context.get("participantRecentConversation") or []:
        if message.get("authorId") == context.requester_id:
            owners.update(d.id for d in drafts if message.get("messageId") in d.source_message_ids)
    return next((d for d in drafts if d.id in owners), None) if len(owners) == 1 else None


def _pending_start_focus(drafts, context):
    """A labelled answer to the newest empty draft's open slots is correlated."""
    if not drafts or not re.match(r"^(?:\d+[)）.、]\s*)?(?:群名|群用途|用途|拉|邀请)", context.text.strip()):
        return None
    draft = drafts[0]
    if (not is_recent(draft) or draft.revision != 1 or draft.references
            or not _generic_name(draft) or draft.agent_policy == "requested"):
        return None
    if not {"purpose", "human_members"}.issubset({q.get("field") for q in draft.pending_questions}):
        return None
    empty = [d for d in drafts if is_recent(d) and d.revision == 1 and not d.references
             and _generic_name(d)]
    return draft if len(empty) == 1 else None


def route_plan(service, context, *, confirmed_start=False):
    """Strong ownership, one weak semantic candidate, ambiguity, or a cheap miss."""
    from .participants import _START, _NON_ACTION, _AGENT, _NO_AGENT, _RESUME, _CONFIRM, _CANCEL, _PURPOSE, _PAUSE, _LIFECYCLE, _BARE_CREATE
    if context.requester_type != "human" or context.has_attachments:
        return None
    # A literal proposed title may contain lifecycle, Agent or quantity words,
    # or even another draft's name. None of those are routing authority.
    text = mask_name_values(context.text.strip())
    all_drafts = service.repository.list_drafts(context)
    unfinished = [d for d in all_drafts if d.status not in {"created", "cancelled"}]
    recent = [d for d in unfinished if is_recent(d)]
    # Dormant drafts stay addressable, but must not compete with a live request
    # for every unthreaded utterance forever.
    active = recent or unfinished
    reply = context.external_context.get("participantReply") or {}
    if reply.get("kind") == "other":
        return None
    target = next((d for d in all_drafts if d.id == reply.get("draftId")), None)
    if not target and context.reply_to_message_id:
        source = service.repository.lookup_reply_version(context, context.reply_to_message_id)
        if source:
            target, revision = source
            reply = {"revision": revision}
    if target:
        return {"kind": "strong", "draft": target, "replyRevision": reply.get("revision"), "correlated": True}
    # Never bypass scope checking even when a client supplies a draft id.
    if reply.get("draftId"):
        return {"kind": "ambiguity", "drafts": active, "reason": "该建群卡片不属于你在当前群内的请求，未执行修改。"}
    if str(context.reply_to_message_id or "").removeprefix("im:").startswith("out_"):
        return {"kind": "ambiguity", "drafts": [], "reason": "无法验证所引用建群卡片在当前会话中的归属，未修改任何草稿。"} if active else None
    if context.reply_to_message_id and not service.is_new_request(context):
        # A known reference to ordinary chat beats an unrelated active draft.
        return None
    if (_BARE_CREATE.fullmatch(text) and len(unfinished) == 1 and len(recent) == 1
            and recent[0].status != "blocked" and len(recent[0].participants) > 1
            and not context.reply_to_message_id):
        return {"kind": "strong", "draft": recent[0], "correlated": True}
    named = [d for d in all_drafts if (d.status not in {"created", "cancelled"} or _RESUME.search(text))
             and (d.id in text or (not _generic_name(d) and d.display_name in text))]
    # Lifecycle continuation wins over the lexical “建群” start match. It only
    # selects a candidate here; parse/compile still validates every operation.
    lifecycle = bool(_LIFECYCLE.search(text) or _PAUSE.fullmatch(text))
    fresh = bool((service.is_new_request(context) or confirmed_start) and not _NON_ACTION.search(text) and not lifecycle)
    # Participant types are draft fields, never a version/renderer selector.
    explicitly_new = bool(re.search(r"另外|另一个|另建|再建|再.*建一个|新开|新建(?:一个|个)", text))
    focus = _pending_start_focus(unfinished, context) if not fresh else None
    if focus and not any(d.id in text for d in named):
        return {"kind": "strong", "draft": focus, "correlated": True}
    if len(named) == 1 and not explicitly_new:
        return {"kind": "strong", "draft": named[0], "correlated": True}
    if fresh and (not active or explicitly_new):
        limit = setting("GM_PARTICIPANT_MAX_ACTIVE_DRAFTS", 2, 1, 5)
        if sum(is_recent(d) for d in active) >= limit:
            return {"kind": "ambiguity", "drafts": active, "reason": "活跃建群请求已达上限，请指定一个草稿继续或先暂停它。"}
        return {"kind": "start", "draft": service.repository.load(context)}
    if fresh and active:
        # A lexical start match is not a semantic decision. With exactly one
        # unfinished scoped draft, reuse the existing single-pass router/parser.
        # Do not expand multi-draft guessing or ordinary-chat inspection.
        if len(unfinished) == 1 and not _BARE_CREATE.fullmatch(text):
            return {"kind": "weak", "drafts": active,
                    "routeReason": "single_draft_start_collision"}
        return {"kind": "ambiguity", "drafts": active, "reason": "这是修改已有建群请求，还是另外建一个群？请带上原群名说明修改，或说“另外建一个…群”。"}
    quantity_targets = _explicit_quantity_targets(text)
    short_quantity = bool(_SHORT_QUANTITY.fullmatch(text))
    if len(active) > 1:
        if quantity_targets:
            focus = _quantity_source_focus(active, context)
            if focus:
                return {"kind": "strong", "draft": focus, "correlated": True}
        if quantity_targets or short_quantity:
            return {"kind": "ambiguity", "drafts": active, "reason": "当前有多个建群草稿，请说明要调整哪个群的数量，或引用对应卡片。"}
        if service.claims(context) or _RESUME.search(text) or re.search(r"第[一二三四五1-5]|那个群|建群", text):
            return {"kind": "ambiguity", "drafts": active, "reason": "当前有多个建群草稿，请引用对应卡片或带上群名，避免改错名单。"}
        # Bare weak references across multiple drafts are deliberately not guessed.
        if any(is_recent(d) for d in active) and text and len(text) <= 1000:
            return {"kind": "weak", "drafts": active[:5]}
        return None
    if not active:
        # Idempotent repeats can still display the terminal result.
        latest = service.repository.load(context)
        if latest and (_CONFIRM.fullmatch(text) or _CANCEL.fullmatch(text) or _RESUME.search(text)):
            return {"kind": "strong", "draft": latest}
        return None
    draft = active[0]
    # A validated answer belongs to the current quantity question. Do not send
    # it through weak semantic routing again and risk losing the known slot.
    # Bare answers cannot wake a paused/expired session or choose among drafts.
    from .participant_quantities import answer_operation
    from .participant_operations import _integer
    quantity_answer = answer_operation(context, draft, _integer)
    if quantity_answer is not None:
        if is_recent(draft):
            return {"kind": "strong", "draft": draft}
        if not _AGENT.search(text):
            return None
    if draft.pending_requirements and re.fullmatch(
            r"(?:请)?撤回(?:刚才|上条|上一条)的?(?:修改要求|加人请求)[。！! ]*", text):
        return {"kind": "strong", "draft": draft}
    if short_quantity:
        targets = recent_quantity_targets(draft, context)
        if len(targets) == 1:
            return {"kind": "strong", "draft": draft}
        if len(targets) > 1:
            return {"kind": "ambiguity", "drafts": [draft], "reason": "请说明要调整 Agent、真人还是总人数，避免把数量改到错误的对象。"}
        # Without a bounded referent a bare number must not be guessed, even by
        # the weak parser. A live draft can ask; a dormant one stays out of chat.
        return ({"kind": "ambiguity", "drafts": [draft], "reason": "你想调整 Agent、真人还是总人数？请明确数量对象。"}
                if is_recent(draft) else None)
    agent_action = bool(quantity_targets or (_AGENT.search(text) and re.search(r"加入|加上|不要|不加|不需要|推荐|上限|最多|选择|选|就用|采用", text)))
    edit, complete = service.parse(context, draft)
    if complete and edit.withdraw_requirement_ids:
        return {"kind": "strong", "draft": draft}
    if complete and edit.action == "query":
        # A fully covered read-only query may inspect a paused/dormant draft.
        # This never resumes it or extends its weak conversation window.
        return {"kind": "strong", "draft": draft}
    roster_query = bool(re.search(r"(?:名单|人选).{0,10}(?:谁|哪些|几|多少|还有)|(?:看|查|列).{0,8}(?:名单|成员)", text))
    # Expiry ends weak-chat inspection, not explicit draft editing. Only a
    # completely parsed member command may use this path; generic '加上预算'
    # and an explicitly different destination must not wake a dormant draft.
    member_command = bool(re.match(r"^(?:(?:请|麻烦|还要|再|还|顺便|也)\s*)*(?:拉上|邀请|去掉|移除)", text)
                          or re.fullmatch(r"(?:请|麻烦)?把.{1,80}(?:拉上|加上|加入|邀请)[。！! ]*", text))
    member_edit = bool(member_command and complete and edit.action == "edit"
                       and (edit.add_references or edit.remove_references)
                       and not _NON_ACTION.search(text)
                       and not re.search(r"(?:这个|当前|现有|另一个|其他)群|会议|任务|预算", text))
    explicit_group = bool(re.search(r"建群|群名|草稿|真人|成员名单|(?:继续|接着|恢复|回到|返回).{0,12}(?:群|拉人)", text) or agent_action or roster_query or member_edit)
    if not is_recent(draft) and not explicit_group and not _RESUME.search(text) and not _PURPOSE.fullmatch(text):
        return None
    if not is_recent(draft) and explicit_group:
        # A dormant draft does not inspect ordinary chat, but an explicit return
        # or question about the draft must still reach semantic understanding.
        return {"kind": "strong", "draft": draft}
    concrete_edit = bool(re.search(r"群名|成员|名单|人选|真人|人数|上限|方案|推荐", text) or agent_action
                         or re.fullmatch(r"(?:请|麻烦)?把.{1,80}(?:拉上|加上|加入|邀请)[。！! ]*", text)
                         or re.match(r"^(?:(?:请|麻烦|还要|再|还|顺便|也)\s*)*(?:拉|邀请|加入|加上|移除|去掉)", text))
    if (_RESUME.search(text) or _CONFIRM.fullmatch(text) or _CANCEL.fullmatch(text)
            or lifecycle or _PAUSE.fullmatch(text) or _PURPOSE.fullmatch(text)
            or (complete and edit.action == "query")
            or (service.claims(context) and concrete_edit)
            or (complete and (edit.add_references or edit.remove_references or edit.purpose))):
        # Unknown '把预算...' fragments are not grounded member edits.
        if (edit.add_references and not concrete_edit
                and not all(service.resolver.resolve(r, context) for r in edit.add_references)):
            return {"kind": "weak", "drafts": [draft]} if is_recent(draft) else None
        return {"kind": "strong", "draft": draft}
    if not is_recent(draft) or not text or len(text) > 1000:
        return None
    # Common acknowledgements are not execution authority and do not need an LLM.
    if re.fullmatch(r"(?:好的?|收到|谢谢(?:大家)?|辛苦了|嗯|哈哈)[。！! ]*", text):
        return None
    return {"kind": "weak", "drafts": [draft]}


def compact_draft(draft):
    recommendation = draft.agent_recommendation
    return {
        "id": draft.id, "revision": draft.revision, "status": draft.status,
        "displayName": draft.display_name, "purpose": draft.purpose[:600],
        "references": draft.references, "agentPolicy": draft.agent_policy,
        "maxHumans": draft.max_humans, "maxTotalMembers": draft.max_total_members,
        "maxAgents": draft.max_agents, "pendingQuestions": draft.pending_questions,
        "proposals": [{"number": n + 1, "id": p.id,
                       "agents": [{"id": a.agent_id, "name": a.display_name, "reason": a.reason[:160]} for a in p.agents],
                       "explanation": p.explanation[:240]}
                      for n, p in enumerate(recommendation.recommendations[:5])] if recommendation else [],
    }
