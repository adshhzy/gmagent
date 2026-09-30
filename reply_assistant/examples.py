"""Synthetic practice rooms, local simulator only. Never writes into GM state."""
from __future__ import annotations

import json
import secrets
import time
from pathlib import Path

from fastapi import Request
from pydantic import BaseModel

from .context import authorize
from .contracts import Snapshot
from .errors import ReplyError


def catalog():
    return json.loads((Path(__file__).parent / "examples" / "cases.json").read_text(encoding="utf-8"))


class ExampleProvider:
    def __init__(self, fallback):
        self.fallback = fallback
        self.rooms = {}

    def owned(self, principal, group):
        authorize(principal, group)
        room = self.rooms.get(group)
        if not room or room["owner"] != (principal.tenant_id, principal.user_id) or room["expires"] < time.monotonic():
            raise ReplyError("forbidden", "练习群已过期或不属于当前浏览器，请重新加载案例", 403)
        return room

    def load(self, principal, case_id):
        case = next((c for c in catalog() if c["id"] == case_id), None)
        if not case:
            raise ReplyError("case_missing", "案例不存在", 404)
        if principal.actor_id != "lin":
            raise ReplyError("forbidden", "请以案例发言人林悦打开练习群", 403)
        self.rooms = {k: v for k, v in self.rooms.items() if v["expires"] > time.monotonic()}
        if len(self.rooms) >= 100:
            raise ReplyError("case_capacity", "练习群数量已达上限，请关闭旧案例", 429)
        group = "reply-case:" + secrets.token_hex(16)
        snapshot = Snapshot(group_id=group, scope=principal.user_id, acl_version="1", cursor="1",
            gm_version="synthetic-1", messages=case["messages"], facts=case.get("facts", []),
            notices=["合成案例：GM 摘要仅供参考，以原消息及更新为准。"])
        room = {"owner": (principal.tenant_id, principal.user_id), "expires": time.monotonic() + 7200,
                "snapshot": snapshot, "case": case, "step": 0}
        self.rooms[group] = room
        return self.view(room)

    def view(self, room):
        return {"group_id": room["snapshot"].group_id, "case": room["case"], "step": room["step"],
                "snapshot": room["snapshot"].model_dump()}

    def advance(self, principal, group, expected_step):
        room = self.owned(principal, group)
        if expected_step != room["step"] or room["step"] >= len(room["case"]["steps"]) - 1:
            raise ReplyError("step_conflict", "步骤已变化，请重新加载案例", 409)
        step = room["case"]["steps"][room["step"] + 1]
        snapshot = room["snapshot"].model_copy(deep=True)
        change = step.get("change")
        if change:
            message = next(m for m in snapshot.messages if m.id == change["id"])
            message.revision = str(int(message.revision) + 1)
            if change["kind"] == "recall":
                message.deleted, message.text = True, ""
                snapshot.facts = [f for f in snapshot.facts if message.id not in f.source_ids]
            else:
                message.text = change["text"]
            snapshot.cursor = str(int(snapshot.cursor) + 1)
        room["snapshot"] = snapshot
        room["step"] += 1
        return self.view(room)

    async def read(self, principal, group, targets):
        if group.startswith("reply-case:"):
            return self.owned(principal, group)["snapshot"].model_copy(deep=True)
        return await self.fallback.read(principal, group, targets)


class StepRequest(BaseModel):
    expected_step: int


def mount_examples(app, provider, identity, loopback):
    @app.get("/v1/examples")
    async def examples(request: Request):
        loopback(request)
        return {"cases": catalog()}

    @app.post("/v1/examples/{case_id}/load")
    async def load(case_id: str, request: Request):
        loopback(request)
        return provider.load(await identity(request), case_id)

    @app.post("/v1/example-rooms/{group}/step")
    async def advance(group: str, body: StepRequest, request: Request):
        loopback(request)
        return provider.advance(await identity(request, group), group, body.expected_step)

    @app.delete("/v1/example-rooms/{group}")
    async def close(group: str, request: Request):
        loopback(request)
        provider.owned(await identity(request, group), group)
        del provider.rooms[group]
        return {"closed": True}
