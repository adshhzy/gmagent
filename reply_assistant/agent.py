"""Bounded native tool-calling harness for one private editing turn."""
from __future__ import annotations

import asyncio
import copy
import json
import time
from typing import Literal

from pydantic import Field, ValidationError

from .context import digest
from .contracts import Contract, Proposal
from .errors import ReplyError
from .model import CONTRACT, ROOT
from .research import check_query, public_url


class ReadContext(Contract):
    message_ids: list[str] = Field(min_length=1, max_length=12)


class SearchWeb(Contract):
    query: str = Field(min_length=1, max_length=200)
    freshness: Literal["any", "day", "week", "month", "year"] = "any"


class FetchPage(Contract):
    source_id: str = Field(min_length=1, max_length=100)


SCHEMAS = {"read_group_context": ReadContext, "search_web": SearchWeb,
           "fetch_page": FetchPage, "submit_reply": Proposal}
DESCRIPTIONS = {
    "read_group_context": "按可读消息 ID 补读当前群上下文和 GM 摘要，不修改群状态。",
    "search_web": "检索去除私密信息后的公开问题；结果是搜索片段。可根据结果继续检索。",
    "fetch_page": "用已有 source_id 读取来源正文；只支持已配置的正文提取服务。",
    "submit_reply": "单独提交完整回复或澄清；推荐正文与全部风格版本均需独立审核。"}


class ReplyAgent:
    def __init__(self, service, rid, principal, session, payload, data):
        self.s, self.rid, self.p, self.session = service, rid, principal, session
        self.payload, self.data = payload, data
        self.settings = service.settings
        self.counts = {"tool_calls": 0, "search_calls": 0, "page_calls": 0, "context_calls": 0}
        self.repairs = 0
        self.context_ids = list(payload["task"]["target_ids"])

    def remaining(self):
        return {"model_calls": self.settings.max_model_calls - self.data.get("model_calls", 0),
                **{k: getattr(self.settings, "max_" + k) - v for k, v in self.counts.items()}}

    def checkpoint(self, status="generating"):
        self.data.update(self.counts)
        self.data["budget_remaining"] = self.remaining()
        if not self.s.store.update(self.rid, status, self.data):
            raise asyncio.CancelledError

    def consume(self, kind):
        if self.remaining()[kind] <= 0:
            raise ReplyError("tool_budget_exhausted", f"{kind} 调用预算已用完", 422)
        self.counts[kind] += 1
        self.data.update(self.counts)

    def cache_key(self):
        return self.s.research_cache.key(self.p, self.session["group_id"], self.data["context_stamp"])

    async def run(self):
        enabled = self.payload["task"]["research"]
        cached = self.s.research_cache.get(self.cache_key()) if enabled and not self.payload["task"]["refresh_research"] else None
        research = {"enabled": enabled, "action": "reuse" if cached else "skip" if enabled else "off",
                    "sources": [], "cache_hit": bool(cached), **(cached or {})}
        self.payload["research"] = self.data["research"] = research
        self.payload["current_date_utc"] = time.strftime("%Y-%m-%d", time.gmtime())
        self.payload["budget"] = self.remaining()
        names = ["read_group_context", "submit_reply"] + (["search_web", "fetch_page"] if enabled else [])
        tools = [{"type": "function", "function": {"name": name, "description": DESCRIPTIONS[name],
                  "parameters": SCHEMAS[name].model_json_schema()}} for name in names]
        system = CONTRACT + "\n通过工具提交结果，普通 assistant 文本不是最终回复。\n" + (
            ROOT / "skills" / "reply-editor" / "SKILL.md").read_text(encoding="utf-8")
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(self.payload, ensure_ascii=False)}]
        while self.remaining()["model_calls"] >= 2:  # Reserve an independent audit.
            self.checkpoint()
            if len(json.dumps(messages, ensure_ascii=False)) > self.settings.max_transcript_chars:
                raise ReplyError("context_budget_exhausted", "本次编辑上下文达到预算，请开始新回复", 422)
            self.data["model_calls"] = self.data.get("model_calls", 0) + 1
            message, usage = await self.s.model.turn(copy.deepcopy(messages), tools)
            self.data["metrics"].append(usage)
            self.checkpoint()
            messages.append(message)
            calls = message.get("tool_calls") or []
            if not calls:
                messages.append({"role": "user", "content": "请调用 submit_reply 提交完整结果；剩余预算：" + json.dumps(self.remaining())})
                continue
            mixed = len(calls) > 1 and any(c["function"]["name"] == "submit_reply" for c in calls)
            for call in calls:
                name = call["function"]["name"]
                trace = {"id": call["id"], "name": name, "status": "attempted"}
                self.data.setdefault("tool_trace", []).append(trace)
                try:
                    if name != "submit_reply":
                        self.consume("tool_calls")
                    if mixed:
                        raise ReplyError("tool_batch_invalid", "submit_reply 必须单独调用；本批未执行", 422)
                    if name not in names:
                        raise ReplyError("tool_unavailable", "当前未授权或未定义该工具", 422)
                    args = SCHEMAS[name].model_validate_json(call["function"]["arguments"])
                    if name == "submit_reply":
                        accepted, result = await self.submit(args)
                        if accepted:
                            trace["status"] = "accepted"
                            self.checkpoint()
                            return args
                    else:
                        result = await self.invoke(name, args)
                    trace["status"] = "rejected" if name == "submit_reply" else "completed"
                except ValidationError:
                    trace.update(status="rejected", error_code="tool_arguments_invalid")
                    result = {"error": "tool_arguments_invalid", "message": "参数不符合该工具的 JSON Schema，请重新完整提交"}
                except ReplyError as error:
                    trace.update(status="rejected", error_code=error.code)
                    if error.code in {"forbidden", "source_changed", "validation_failed", "context_budget_exhausted"}:
                        raise
                    result = {"error": error.code, "message": error.message}
                    self.payload.setdefault("tool_errors", []).append({"tool": name, **result})
                    if name in {"search_web", "fetch_page"} and not research["sources"]:
                        research["action"] = "unavailable"
                self.checkpoint()
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": json.dumps({**result, "budget_remaining": self.remaining()}, ensure_ascii=False)})
        raise ReplyError("call_limit", "本次辅助达到模型调用预算，未提交未审核的回复", 422)

    async def invoke(self, name, args):
        research = self.payload["research"]
        if name == "read_group_context":
            self.consume("context_calls")
            known_ids = set(self.context_ids)
            for message in self.payload["context"]["messages"]:
                known_ids.add(message["id"])
                if message.get("reply_to"):
                    known_ids.add(message["reply_to"])
            if not set(args.message_ids) <= known_ids:
                raise ReplyError("message_id_unknown", "只能补读已知消息及其引用链，不能把请求编号当成消息 ID；请向用户澄清", 422)
            # Every message already seen remains a dependency, even if not cited.
            ids = list(dict.fromkeys(self.context_ids + [m["id"] for m in self.payload["context"]["messages"]] + args.message_ids))
            snapshot = await self.s.snapshot(self.p, self.session["group_id"], ids)
            old = self.payload["context"]
            expected = {"acl_stamp": self.data["acl_stamp"], "dependencies": {m["id"]: digest(m) for m in old["messages"]}}
            if self.s.freshness(expected, snapshot) == "invalidated":
                raise ReplyError("source_changed", "补读期间原消息或权限改变，请重新生成", 409)
            context, stamp, _ = self.s.cache.prepare(self.p, snapshot, ids)
            if not set(args.message_ids) <= {m["id"] for m in context["messages"]}:
                raise ReplyError("context_incomplete", "请求的消息不可读或不存在，请澄清", 422)
            self.context_ids = ids
            self.payload["context"] = context
            self.data.update(context_stamp=stamp, notices=context["notices"])
            return {"context": context}
        if name == "search_web":
            self.consume("search_calls")
            check_query(args.query, self.payload["context"])
            self.checkpoint("searching")
            sources = await self.s.search.search(args.query, args.freshness)
            self.checkpoint("searching")
            sources = [s for s in sources if public_url(s["url"])]
            if not sources:
                raise ReplyError("search_empty", "未取得来源，可以改查其他公开问题或澄清，不能声称查证成功", 422)
            existing = {s["id"]: s for s in research["sources"]}
            existing.update({s["id"]: s for s in sources})
            research.update(action="search", cache_hit=False,
                            queries=[*research.get("queries", []), args.query], freshness=args.freshness,
                            sources=list(existing.values()))
        elif name == "fetch_page":
            self.consume("page_calls")
            source = next((s for s in research["sources"] if s["id"] == args.source_id), None)
            if not source:
                raise ReplyError("source_unknown", "只能读取本轮已登记的来源 ID", 422)
            self.checkpoint("searching")
            page = await self.s.search.fetch_page(source)
            self.checkpoint("searching")
            research["sources"] = [s for s in research["sources"] if s["id"] != page["id"]] + [page]
            sources = [page]
        if sum(len(s["content"]) for s in research["sources"]) > 48000 or len(research["sources"]) > 18:
            raise ReplyError("context_budget_exhausted", "外部资料达到内容预算", 422)
        # Do not renew older sources' validity merely because a later query ran.
        old_expiry = research.get("expires_at")
        entry = self.s.research_cache.put(self.cache_key(), research.get("queries", []), research.get("freshness", "any"), research["sources"])
        if old_expiry:
            entry["expires_at"] = min(old_expiry, entry["expires_at"])
            self.s.research_cache.entries[self.cache_key()]["expires_at"] = entry["expires_at"]
        research.update(entry)
        return {"sources": sources}

    async def submit(self, proposal):
        if proposal.status == "needs_context":
            return False, {"error": "use_context_tool", "message": "请调用 read_group_context 补读，不要提交 needs_context"}
        self.data["attempts"].append(proposal.model_dump())
        research = self.payload["research"]
        problems = self.s.check_proposal(proposal, self.payload["task"], self.payload["context"], research)
        if research.get("expires_at", float("inf")) <= time.time() and any(
            p.web_evidence for p in [proposal, *proposal.variants]):
            problems.append("引用资料已过期，请重新检索或澄清，不能以旧资料声称已核实")
        if not problems:
            self.checkpoint("validating")
            audit = await self.s._complete("audit", {**self.payload, "candidate": proposal.model_dump()}, self.data)
            self.data.setdefault("audits", []).append(audit.model_dump())
            problems = audit.violations
        if problems:
            self.data["validation_errors"] = problems
            if self.repairs:
                raise ReplyError("validation_failed", "回复未通过审核，请调整要求后重试", 422)
            self.repairs += 1
            return False, {"validation_errors": problems, "rejected_candidate": proposal.model_dump()}
        return True, {}
