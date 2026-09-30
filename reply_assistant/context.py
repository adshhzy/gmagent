from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from typing import Protocol

import httpx

from .contracts import Principal, Snapshot
from .errors import ReplyError


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def authorize(principal: Principal, group: str):
    if group not in principal.groups:
        raise ReplyError("forbidden", "没有当前群的访问权限", 403)


class ContextProvider(Protocol):
    async def read(self, principal: Principal, group: str, target_ids: list[str]) -> Snapshot: ...


class HTTPContextProvider:
    """Host-owned authenticated read projection; accepts no client-supplied history."""
    def __init__(self, url: str, token: str = ""):
        self.url, self.token = url, token

    async def read(self, principal, group, target_ids):
        authorize(principal, group)
        if not self.url:
            raise ReplyError("context_unavailable", "尚未配置宿主群上下文接口", 503)
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
                response = await client.post(self.url, headers={"Authorization": f"Bearer {self.token}"},
                    json={"tenant_id": principal.tenant_id, "user_id": principal.user_id,
                          "group_id": group, "target_ids": target_ids})
            if response.status_code in (401, 403, 404):
                raise ReplyError("forbidden", "群上下文访问已失效", 403)
            response.raise_for_status()
            result = Snapshot.model_validate(response.json())
            if result.group_id != group:
                raise ReplyError("context_mismatch", "上下文群标识不一致", 502)
            return result
        except ReplyError:
            raise
        except (httpx.HTTPError, ValueError):
            raise ReplyError("context_unavailable", "暂时无法读取群上下文", 503) from None


class ContextCache:
    """Bounded immutable prepared packs. Always reauthorize and read a fresh snapshot.

    The simulator has no authoritative delta API. Hash all supplied data including
    edits; reuse preparation, never claim this saves an upstream read or proves
    complete history. Cache is per-user until the host can attest equal visibility.
    """
    def __init__(self, budget: int, limit: int = 128):
        self.budget, self.limit = budget, limit
        self.entries = OrderedDict()

    def prepare(self, principal, snapshot, targets):
        stamp = digest(snapshot.model_dump())
        key = digest([principal.tenant_id, principal.user_id, principal.scope_version,
                      snapshot.scope, snapshot.acl_version, stamp, sorted(targets)])
        if key in self.entries:
            self.entries.move_to_end(key)
            return json.loads(self.entries[key]), stamp, True
        available = {m.id: m for m in snapshot.messages if not m.deleted}
        if any(mid not in available for mid in targets):
            raise ReplyError("target_unavailable", "选中的消息不可用或不在当前可读历史中", 409)
        # Targets, their reply chains and GM evidence are protected from truncation.
        required = set(targets)
        for fact in snapshot.facts:
            required.update(fact.source_ids)
        pending = list(required)
        while pending:
            message = available.get(pending.pop())
            if message and message.reply_to in available and message.reply_to not in required:
                required.add(message.reply_to)
                pending.append(message.reply_to)
        chosen = set(required)
        base = {"facts": [f.model_dump() for f in snapshot.facts],
                "notices": snapshot.notices, "covered_through": snapshot.covered_through}
        def pack(ids):
            return {**base, "messages": [m.model_dump() for m in snapshot.messages if m.id in ids and not m.deleted]}
        def size(ids):
            return len(json.dumps(pack(ids), ensure_ascii=False))
        if size(chosen) > self.budget:
            raise ReplyError("context_too_large", "必要依据过多，请缩小回复范围", 422)
        for message in reversed(snapshot.messages):
            if not message.deleted and message.id not in chosen:
                if size(chosen | {message.id}) <= self.budget:
                    chosen.add(message.id)
        result = pack(chosen)
        if len(chosen) < len(available):
            result["notices"] = [*result["notices"], "仅纳入预算内相关历史；没有完整群聊覆盖保证。"]
        self.entries[key] = json.dumps(result, ensure_ascii=False)
        while len(self.entries) > self.limit:
            self.entries.popitem(last=False)
        return result, stamp, False

    def clear_user(self, principal):
        # Conservative eviction on session deletion/authorization loss.
        self.entries.clear()
