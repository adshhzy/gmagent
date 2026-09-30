"""Opt-in loopback simulator bridge. Duck-types Core; no imports from GM.

This is explicitly NOT a production IM identity or complete-history adapter.
"""
from __future__ import annotations

from .context import authorize, digest
from .contracts import Fact, Message, Snapshot
from .errors import ReplyError


def readable(raw):
    meta = raw.get("metadata") or {}
    revoked = {"withdrawn", "deleted", "retracted", "recalled"}
    return not (
        any(raw.get(k) or meta.get(k) for k in ("withdrawn", "deleted", "is_withdrawn", "is_deleted"))
        or str(raw.get("status", "")).lower() in revoked
        or any(str(meta.get(k) or "").lower() not in ("", "active") for k in ("lifecycleStatus", "lifecycle_status"))
    )


class SimulatorContextProvider:
    def __init__(self, core):
        self.core = core

    async def read(self, principal, group, target_ids):
        authorize(principal, group)
        try:
            raw = await self.core.state_consistent(group)
        except KeyError:
            raise ReplyError("forbidden", "模拟群不可用", 403) from None
        members = raw.get("groupMembers") or raw.get("group_members") or []
        member_ids = {str(m.get("id") or m.get("name")) for m in members}
        if principal.actor_id not in member_ids:
            raise ReplyError("forbidden", "当前模拟发言人不在群内", 403)
        messages = {}
        unavailable = {str(m.get("id")) for m in raw.get("messages", []) if not readable(m)}
        for item in raw.get("messages", []):
            mid = str(item.get("id") or "")
            if not mid:
                continue
            deleted = mid in unavailable
            messages[mid] = Message(id=mid, revision=digest(item), author=str(item.get("author") or ""),
                author_id=item.get("authorId") or item.get("author_id"),
                text="" if deleted else str(item.get("text") or ""),
                timestamp=str(item.get("timestamp") or ""), reply_to=item.get("replyToMessageId") or item.get("reply_to_message_id"), deleted=deleted)
        facts = []
        # Field projection only: no decision logs, model calls, private memories or actions.
        for record in [*raw.get("tasks", []), *raw.get("goalTracks", [])]:
            state = record.get("business_state") or {}
            if not (state.get("commit") or {}).get("command_id"):
                continue
            for name in ("summary", "progress", "next_step"):
                field = state.get(name) or {}
                sources = field.get("value_evidence_message_ids") or field.get("evidence_message_ids") or []
                lifecycle = field.get("evidence_message_ids") or []
                all_sources = list(dict.fromkeys([*sources, *lifecycle]))
                if (field.get("status", "active") == "active" and field.get("value") and all_sources
                        and all(mid in messages and not messages[mid].deleted for mid in all_sources)):
                    facts.append(Fact(id=f"{record.get('id', '')}:{name}", text=str(field["value"]), source_ids=all_sources))
        group_meta = raw.get("group") or {}
        return Snapshot(group_id=group, scope=digest([principal.user_id, member_ids and sorted(member_ids)]),
            acl_version=digest(members), cursor=digest([m.model_dump() for m in messages.values()]),
            gm_version=digest([f.model_dump() for f in facts]), messages=list(messages.values()), facts=facts,
            notices=["参考模拟器已处理的消息；未处理队列和更早历史可能尚未纳入。",
                     "GM 摘要覆盖位置未知，具体事实须核对原消息。"])
