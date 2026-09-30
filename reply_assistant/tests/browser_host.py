"""Isolated browser fixture. Synthetic messages and model; never reads .env/GM DB."""
from __future__ import annotations

import asyncio
import socket

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from reply_assistant.api import create_app
from reply_assistant.config import Settings
from reply_assistant.contracts import Audit, Message, Proposal, Snapshot, SearchPlan
from reply_assistant.tests.research_fixture import RecordedSearch, SOURCE

search = RecordedSearch()

state = {"calls": 0, "reads": 0, "delay": .25, "fail": False, "requests": [], "messages": [Message(id="m1", revision="1", author="同事", author_id="other", text="如果测试通过，我们争取周五给到。")], "denied": False}


class Provider:
    async def read(self, principal, group, targets):
        state["reads"] += 1
        return Snapshot(group_id=group, scope=principal.user_id, acl_version="1", cursor=str(len(state["messages"])), messages=state["messages"])


from reply_assistant.tests.tool_fixture import ProposalFixture, payload_from, tool_call


class Model(ProposalFixture):
    async def turn(self, messages, tools):
        payload = payload_from(messages)
        if payload["task"]["research"] and payload["task"]["mode"] == "compose" and not payload["research"]["sources"]:
            state["calls"] += 1
            return tool_call("search_web", {"query": "HTTP non-idempotent retry RFC 9110"}, len(messages)), {}
        return await super().turn(messages, tools)

    async def complete(self, stage, payload):
        state["calls"] += 1
        if stage != "audit":
            state["requests"].append(payload)
        await asyncio.sleep(state["delay"])
        if state["fail"]:
            from reply_assistant.errors import ReplyError
            raise ReplyError("model_timeout", "测试模型超时，已保留上一版", 504)
        if stage == "audit":
            return Audit(passed=True), {}
        if stage == "research_plan":
            action = "skip" if payload["task"]["mode"] == "polish" else "reuse" if payload["cached_research"] else "search"
            return SearchPlan(action=action, queries=["HTTP non-idempotent retry RFC 9110"] if action == "search" else [], reason="核对公开协议"), {}
        if "对比" in payload["task"]["instruction"]:
            return Proposal(status="draft", text="如果测试通过，我们争取周五给到。", reply_to=payload["task"]["target_ids"],
                variants=[{"id": "friendly", "label": "自然版", "text": "测试过了的话，咱们争取周五给到。", "difference": "语气更自然"},
                          {"id": "formal", "label": "正式版", "text": "以测试通过为前提，我们争取周五交付。", "difference": "语气更正式"}]), {}
        if payload.get("selected_base") and "补充" in payload["task"]["instruction"]:
            return Proposal(status="draft", text=payload["selected_base"]["text"] + "请确认测试窗口。", reply_to=payload["task"]["target_ids"]), {}
        if payload.get("research", {}).get("sources"):
            claim = "非幂等请求不应自动重试，除非确认其实际幂等或原请求未被执行。"
            return Proposal(status="draft", text=claim, reply_to=payload["task"]["target_ids"],
                web_evidence=[{"source_id": SOURCE["id"], "quote": SOURCE["content"], "claim": claim}]), {}
        if not payload["context"]["messages"]:
            return Proposal(status="needs_input", question="请补充活动地点。"), {}
        if payload["context"]["messages"][0].get("author_id") in {"lin", "chen"}:
            message = payload["context"]["messages"][0]
            return Proposal(status="draft", text=message["text"], reply_to=payload["task"]["target_ids"], evidence=[
                {"message_id": message["id"], "revision": message["revision"], "quote": message["text"]}]), {}
        return Proposal(status="draft", text="我们争取周五给到，前提是测试通过。", reply_to=["m1"], evidence=[
            {"message_id": "m1", "revision": "1", "quote": "如果测试通过"}]), {}


app = FastAPI()
app.mount("/reply-assist", create_app(Settings(), provider=Provider(), model=Model(), search=search, simulator=True))


@app.get("/")
async def page():
    return HTMLResponse('''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>回复助手隔离测试</title>
<style>body{font-family:Arial,sans-serif;margin:40px auto;max-width:780px;background:#f3f5f9}form{padding:20px;background:white;border-radius:16px}textarea{width:95%;height:90px;font:16px sans-serif;padding:12px}.composer-toolbar{display:flex;justify-content:space-between}</style>
<h1>项目讨论群 · 辅助回复测试</h1><div id="timeline"><p id="source">同事：如果测试通过，我们争取周五给到。</p></div>
<form><div class="composer-toolbar"><span>以当前成员身份发言</span></div><textarea>如果测试通过，我们争取周五给到。</textarea><button type="submit">发送</button></form>
<script type="module">
import {mountReplyAssistant} from '/reply-assist/assets/widget.js';
const context={groupId:'g',actorId:'u',messages:[{id:'m1',author:'同事',text:'如果测试通过，我们争取周五给到。'}]};
const input=document.querySelector('textarea'); let sent=0;
const widget=mountReplyAssistant({composer:document.querySelector('form'),input,timeline:document.querySelector('#timeline'),getContext:()=>context,locateMessage:id=>{document.querySelector('#source').dataset.located=id;return true;}});
document.querySelector('form').addEventListener('submit',e=>{e.preventDefault();sent++;});
window.testHost={context,widget,input,get sent(){return sent}};
</script></html>''')


@app.get("/stats")
async def stats():
    return {"calls": state["calls"], "searches": len(search.calls), "reads": state["reads"], "requests": state["requests"]}


@app.post("/test-config")
async def configure_test(request: Request):
    config = await request.json()
    for key in ("delay", "fail"):
        if key in config:
            state[key] = config[key]
    return {"ok": True}


if __name__ == "__main__":
    import os
    if os.getenv("REPLY_TEST_REAL_HOST") == "1":
        import server
        app = server.app
        app.state.reply_assistant.model = Model()
        app.state.reply_assistant.search = search
        app.add_api_route("/reply-test-stats", stats)
        app.router.routes.insert(0, app.router.routes.pop())
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    print(f"http://127.0.0.1:{sock.getsockname()[1]}", flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off")).run(sockets=[sock])
