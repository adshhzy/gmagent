from __future__ import annotations

import asyncio
import copy
import json
import time

from .context import ContextCache, digest
from .contracts import Snapshot
from .errors import ReplyError
from .model import PROMPT_VERSION
from .store import Store
from .research import ResearchCache, SearchGateway
from .agent import ReplyAgent


class ReplyService:
    def __init__(self, settings, provider, model, store=None, search=None):
        self.settings, self.provider, self.model = settings, provider, model
        self.store = store or Store(settings)
        self.cache = ContextCache(settings.max_context_chars)
        self.tasks = {}
        self.capacity = asyncio.Semaphore(4)
        self.search = search or SearchGateway(settings)
        self.research_cache = ResearchCache(settings.research_cache_ttl)

    async def _complete(self, stage, payload, data):
        # Count attempted calls, including timeouts and invalid model output.
        data["model_calls"] = data.get("model_calls", 0) + 1
        result, usage = await self.model.complete(stage, payload)
        data["metrics"].append(usage)
        return result

    async def snapshot(self, principal, group, targets, *, allow_draft_only=False):
        from .context import authorize
        authorize(principal, group)
        try:
            snapshot = await self.provider.read(principal, group, targets)
        except ReplyError as error:
            if not allow_draft_only or targets or error.code != "context_unavailable":
                raise
            snapshot = Snapshot(group_id=group, scope=digest([principal.tenant_id, principal.user_id]),
                acl_version=principal.scope_version, cursor="draft-only",
                notices=["群上下文暂不可用，本次仅依据你的原稿润色。"])
        if snapshot.group_id != group:
            raise ReplyError("context_mismatch", "群上下文不一致", 502)
        return snapshot

    async def start(self, principal, sid, request):
        session = self.store.session(sid, principal)
        # Authorize via current host state before idempotent result access/reservation.
        await self.snapshot(principal, session["group_id"], request.target_ids, allow_draft_only=request.mode == "polish")
        if len(self.tasks) >= 32:
            raise ReplyError("busy", "回复服务繁忙，请稍后重试", 429)
        run, session, fresh = self.store.reserve(sid, principal, request)
        if fresh:
            task = asyncio.create_task(self._execute(run, session, principal))
            self.tasks[run["id"]] = task
            task.add_done_callback(lambda _: self.tasks.pop(run["id"], None))
        current = self.store.session(sid, principal)
        return {"run_id": run["id"], "revision": run["revision"], "status": run["status"],
                "workspace_revision": current["data"].get("workspace_revision", 0)}

    async def _execute(self, run, session, principal):
        rid, data = run["id"], copy.deepcopy(run["data"])
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.settings.run_timeout), self.capacity:
                if not self.store.update(rid, "fetching", data):
                    return
                request = data["request"]
                check_ids = list(dict.fromkeys(request["target_ids"] + list(session["data"].get("last_dependencies", {}))))
                snapshot = await self.snapshot(principal, session["group_id"], check_ids, allow_draft_only=request["mode"] == "polish")
                context, stamp, hit = self.cache.prepare(principal, snapshot, request["target_ids"])
                previous = session["data"]
                if previous.get("last_acl_stamp") and self.freshness({
                    "acl_stamp": previous["last_acl_stamp"], "dependencies": previous.get("last_dependencies", {})
                }, snapshot) == "invalidated":
                    raise ReplyError("new_branch_required", "先前依据或权限已改变，请开始新回复", 409)
                # Previous candidates are not authority and are omitted if their context changed.
                history = session["data"].get("user_requests", [])
                payload = {"context": context, "task": request,
                           "reply_author": {"user_id": principal.actor_id or principal.user_id},
                           "original_anchor": session["data"].get("anchor"), "user_edits": history,
                           "current_requirements": request.get("requirements"),
                           "approved_history": previous.get("history", [])}
                if request.get("base_run_id"):
                    base = self.store.run(request["base_run_id"], principal)
                    if self.freshness(base["data"], snapshot) == "invalidated":
                        raise ReplyError("source_changed", "所选版本的依据已改变", 409)
                    payload["selected_base"] = self.store.select_variant(base["data"]["proposal"], request.get("base_variant_id"))
                if len(json.dumps(payload, ensure_ascii=False)) > self.settings.max_context_chars + 30000:
                    raise ReplyError("new_branch_required", "本轮编辑历史较长，请开始新回复", 422)
                data.update(context_stamp=stamp, acl_stamp=digest([snapshot.scope, snapshot.acl_version]),
                            notices=context["notices"], cache_hit=hit, prompt_version=PROMPT_VERSION,
                            model=self.settings.model)
                agent = ReplyAgent(self, rid, principal, session, payload, data)
                proposal = await agent.run()
                context = payload["context"]
                data["proposal"] = proposal.model_dump()
                data["dependencies"] = {m["id"]: digest(m) for m in context["messages"]}
                data["duration_ms"] = round((time.monotonic() - started) * 1000)
                data["validation_status"] = "passed"
                latest = await self.snapshot(principal, session["group_id"], list(data["dependencies"]), allow_draft_only=request["mode"] == "polish")
                if self.freshness(data, latest) == "invalidated":
                    raise ReplyError("source_changed", "生成期间原消息或访问范围改变，请重新生成", 409)
                self.store.finish(rid, principal, data)
        except TimeoutError:
            data.update(error="本轮已达到时间预算，原稿已保留", error_code="run_timeout")
            self.store.update(rid, "failed", data)
        except asyncio.CancelledError:
            self.store.update(rid, "cancelled", data)
        except ReplyError as error:
            data.update(error=error.message, error_code=error.code)
            self.store.update(rid, "failed", data)
        except Exception:
            # Provider bodies, chat text and credentials must not appear in public errors.
            data.update(error="回复处理失败，原稿已保留", error_code="internal_error")
            self.store.update(rid, "failed", data)

    @staticmethod
    def check_proposal(proposal, request, context, research=None):
        messages = {m["id"]: m for m in context["messages"]}
        problems = []
        sources = {s["id"]: s for s in (research or {}).get("sources", [])}
        for evidence in proposal.web_evidence:
            source = sources.get(evidence.source_id)
            if not source or evidence.quote not in source["content"] or evidence.claim not in proposal.text:
                problems.append("外部来源 ID、逐字引用或对应草稿论点不匹配")
        if not set(proposal.reply_to) <= messages.keys():
            problems.append("reply_to 包含不可读消息")
        if proposal.status == "draft" and not set(request["target_ids"]) <= set(proposal.reply_to):
            problems.append("遗漏明确选中的回复对象")
        if proposal.status == "draft" and request["mode"] == "compose" and not proposal.reply_to:
            problems.append("生成回复必须明确回复对象；对象未知应澄清")
        for evidence in proposal.evidence:
            message = messages.get(evidence.message_id)
            if not message or message["revision"] != evidence.revision or evidence.quote not in message["text"]:
                problems.append("来源 ID、版本或原文片段不匹配")
        for variant in proposal.variants:
            candidate = proposal.model_copy(update={"text": variant.text, "evidence": variant.evidence,
                "web_evidence": variant.web_evidence, "variants": []})
            problems.extend(f"版本 {variant.id}: {p}" for p in ReplyService.check_proposal(candidate, request, context, research))
        return problems

    @staticmethod
    def freshness(data, snapshot):
        if data.get("acl_stamp") != digest([snapshot.scope, snapshot.acl_version]):
            return "invalidated"
        messages = {m.id: digest(m.model_dump()) for m in snapshot.messages if not m.deleted}
        if any(messages.get(mid) != value for mid, value in data.get("dependencies", {}).items()):
            return "invalidated"
        return "fresh" if data.get("context_stamp") == digest(snapshot.model_dump()) else "stale"

    def progress(self, rid, principal):
        """Owner-scoped metadata only: polling must never fetch host chat data."""
        run = self.store.run(rid, principal)
        session = self.store.session(run["session_id"], principal)
        data = run["data"]
        return {"run_id": rid, "session_id": run["session_id"], "revision": run["revision"],
                "workspace_revision": session["data"].get("workspace_revision", 0),
                "status": run["status"], "error": data.get("error"), "error_code": data.get("error_code"),
                "model_calls": data.get("model_calls", len(data.get("metrics", []))),
                "tool_calls": data.get("tool_calls", 0), "search_calls": data.get("search_calls", 0),
                "page_calls": data.get("page_calls", 0), "duration_ms": data.get("duration_ms"),
                "budget_remaining": data.get("budget_remaining", {})}

    @staticmethod
    def _check_ids(data):
        return list(dict.fromkeys(data.get("request", {}).get("target_ids", []) + list(data.get("dependencies", {}))))

    def _public_result(self, run, session, snapshot):
        rid, data = run["id"], run["data"]
        freshness = self.freshness(data, snapshot) if "proposal" in data else "unknown"
        status = "invalidated" if freshness == "invalidated" and run["status"] in ("completed", "needs_input") else run["status"]
        public = {"run_id": rid, "session_id": run["session_id"], "revision": run["revision"],
                  "workspace_revision": session["data"].get("workspace_revision", 0),
                  "status": status, "freshness": freshness, "composer_revision": data.get("request", {}).get("composer_revision"),
                  "error": data.get("error"), "error_code": data.get("error_code"),
                  "notices": data.get("notices", []), "cache_hit": data.get("cache_hit", False),
                  "duration_ms": data.get("duration_ms"), "model_calls": data.get("model_calls", len(data.get("metrics", []))),
                  "search_calls": data.get("search_calls", 0),
                  "tool_calls": data.get("tool_calls", 0), "page_calls": data.get("page_calls", 0),
                  "budget_remaining": data.get("budget_remaining", {}), "tool_trace": data.get("tool_trace", [])}
        if status == "invalidated":
            # Notices may originate from host data; returning an old notice can
            # reveal text after a narrower ACL even though the draft is hidden.
            public.update(notices=[], tool_trace=[])
        if status in ("completed", "needs_input"):
            public["before_text"] = data.get("request", {}).get("draft", "")
            public["proposal"] = data["proposal"]
            research = data.get("research", {})
            cited = {e["source_id"] for p in [data["proposal"], *data["proposal"].get("variants", [])] for e in p.get("web_evidence", [])}
            public["research"] = {k: v for k, v in research.items() if k != "sources"}
            public["research"]["sources"] = [{k: v for k, v in s.items() if k != "content"}
                for s in research.get("sources", []) if s["id"] in cited]
            public["research"]["expired"] = bool(research.get("expires_at") and research["expires_at"] <= time.time())
        return public

    async def restore(self, sid, principal):
        for _ in range(2):
            session = self.store.session(sid, principal)
            runs = self.store.runs(sid, principal)
            versions = [run for run in runs if run["status"] in ("completed", "needs_input")]
            workspace = self.store.workspace(session)
            ids = list(dict.fromkeys(workspace["target_ids"] + [mid for run in versions for mid in self._check_ids(run["data"])]))
            snapshot = await self.snapshot(principal, session["group_id"], ids,
                                           allow_draft_only=workspace["mode"] == "polish")
            # A version finishing while the host is read may add dependencies.
            # Retry the authorized read rather than mixing that new selection
            # with a snapshot which never requested its supporting messages.
            current = self.store.session(sid, principal)
            runs = self.store.runs(sid, principal)
            current_versions = [run for run in runs if run["status"] in ("completed", "needs_input")]
            if (current["revision"] != session["revision"]
                    or current["data"].get("workspace_revision", 0) != session["data"].get("workspace_revision", 0)
                    or [r["id"] for r in current_versions] != [r["id"] for r in versions]):
                continue
            active = next((run for run in reversed(runs) if run["revision"] == current["revision"]
                and run["status"] in ("queued", "fetching", "planning", "searching", "generating", "validating")), None)
            return {**self.store.workspace_public(current), "closed": bool(current["data"].get("closed")),
                    "versions": [self._public_result(run, current, snapshot) for run in current_versions],
                    "active_run": self.progress(active["id"], principal) if active else None}
        raise ReplyError("workspace_conflict", "编辑工作区在恢复时有新变化，请重试", 409)

    async def save_workspace(self, sid, principal, request):
        session = self.store.session(sid, principal)
        await self.snapshot(principal, session["group_id"], request.target_ids,
                            allow_draft_only=request.mode == "polish")
        return self.store.save_workspace(sid, principal, request)

    async def select(self, sid, principal, request):
        # Verify membership before fetching any other session's result.
        self.store.session(sid, principal)
        run = self.store.run(request.run_id, principal)
        if run["session_id"] != sid:
            raise ReplyError("base_unavailable", "所选版本不属于当前编辑会话", 409)
        result = await self.result(request.run_id, principal)
        if result["status"] != "completed":
            raise ReplyError("draft_unavailable", "所选版本依据已失效或尚未审核完成", 409)
        self.store.select_variant(result["proposal"], request.variant_id)
        bound = self.store.bind_selection(sid, principal, request)
        result["workspace_revision"] = bound["workspace_revision"]
        return {**bound, "result": result}

    async def result(self, rid, principal):
        run = self.store.run(rid, principal)
        session = self.store.session(run["session_id"], principal)
        data = run["data"]
        check_ids = list(dict.fromkeys(data.get("request", {}).get("target_ids", []) + list(data.get("dependencies", {}))))
        snapshot = await self.snapshot(principal, session["group_id"], check_ids,
                                       allow_draft_only=data.get("request", {}).get("mode") == "polish")
        session = self.store.session(run["session_id"], principal)
        return self._public_result(run, session, snapshot)

    async def preflight(self, rid, principal, request):
        result = await self.result(rid, principal)
        stored = self.store.run(rid, principal)
        session = self.store.session(stored["session_id"], principal)
        if session["data"].get("closed") or (not request.binding_token and session["revision"] != stored["revision"]):
            raise ReplyError("draft_unavailable", "已有新回复版本或上一回复已发送", 409)
        if result["status"] != "completed":
            raise ReplyError("draft_unavailable", "当前建议不可插入，请重新生成", 409)
        if not request.binding_token and request.composer_revision != result["composer_revision"]:
            raise ReplyError("composer_changed", "输入框已修改，已保留你的新内容", 409)
        selected = self.store.select_variant(result["proposal"], request.variant_id)
        if selected.get("web_evidence") and result.get("research", {}).get("expired"):
            raise ReplyError("research_expired", "引用资料已过期，请重新检索后生成", 409)
        if request.binding_token:
            self.store.consume_binding(rid, principal, request)
        return {"allowed": True, "freshness": result["freshness"], "text": selected["text"]}

    async def feedback(self, rid, principal, event):
        result = await self.result(rid, principal)
        if event.kind == "sent":
            run = self.store.run(rid, principal)
            session = self.store.session(run["session_id"], principal)
            snapshot = await self.snapshot(principal, session["group_id"], [event.message_id] if event.message_id else [])
            confirmed = next((m for m in snapshot.messages if m.id == event.message_id and not m.deleted), None)
            if not confirmed or confirmed.author_id != (principal.actor_id or principal.user_id):
                raise ReplyError("send_unconfirmed", "宿主尚未确认该消息已发送", 409)
        if event.kind == "inserted" and result["status"] != "completed":
            raise ReplyError("draft_unavailable", "当前建议不可插入", 409)
        self.store.feedback(rid, principal, event)
        if event.kind == "sent":
            for pending in self.store.runs(session["id"], principal):
                if pending["status"] == "cancelled" and pending["id"] in self.tasks:
                    self.tasks[pending["id"]].cancel()

    async def stop(self):
        jobs = list(self.tasks.values())
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
