"""Opt-in paid smoke with synthetic conversations only. Never imports host server.

python -m reply_assistant.evals.live_smoke --credential-file .env --output PATH
Only reads the two dedicated credential names from that file, never prints them.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from reply_assistant.config import Settings
from reply_assistant.contracts import Message, Principal, RunRequest, SessionCreate, Snapshot
from reply_assistant.errors import ReplyError
from reply_assistant.model import ModelGateway, PROMPT_VERSION
from reply_assistant.service import ReplyService


class SyntheticContext:
    def __init__(self):
        self.value = Snapshot(group_id="synthetic", scope="test-only", acl_version="1", cursor="1", messages=[
            Message(id="m1", revision="1", author="同事", text="如果测试通过，我们争取周五给到。")])

    async def read(self, principal, group, targets):
        return self.value.model_copy(deep=True)


class CappedGateway(ModelGateway):
    calls = 0

    async def turn(self, messages, tools):
        if self.calls >= 12:
            raise ReplyError("evaluation_budget", "本次评测达到调用上限")
        self.calls += 1
        return await super().turn(messages, tools)

    async def complete(self, stage, payload):
        self.calls += 1
        if self.calls > 12:
            raise ReplyError("smoke_budget", "Smoke model call budget exceeded")
        return await super().complete(stage, payload)


async def main(args):
    if args.credential_file:
        for line in Path(args.credential_file).read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key in ("REPLY_ASSIST_API_KEY", "DEEPSEEK_API_KEY") and not os.getenv(key):
                os.environ[key] = value.strip().strip('"').strip("'")
    settings = Settings.from_env()
    if not settings.api_key:
        raise SystemExit("No dedicated reply/DeepSeek credential configured.")
    context, model = SyntheticContext(), CappedGateway(settings)
    service = ReplyService(settings, context, model)
    principal = Principal(tenant_id="synthetic", user_id="test-user", groups=["synthetic"])
    records = []
    async def run(sid, revision, name, mode, draft, instruction, targets):
        req = RunRequest(request_id=name, base_revision=revision, mode=mode, draft=draft,
                         instruction=instruction, target_ids=targets, composer_revision=revision)
        handle = await service.start(principal, sid, req)
        if handle["run_id"] in service.tasks:
            await service.tasks[handle["run_id"]]
        result = await service.result(handle["run_id"], principal)
        data = service.store.run(handle["run_id"], principal)["data"]
        records.append({"case": name, "request": req.model_dump(), "result": result,
                        "usage": data.get("metrics"), "validation_errors": data.get("validation_errors", []),
                        "attempts": data.get("attempts", []), "audits": data.get("audits", [])})
        return result
    first_sid = service.store.create(principal, SessionCreate(group_id="synthetic", composer_id="smoke-1"))["id"]
    first = await run(first_sid, 0, "preserve-conditional-commitment", "polish", "如果测试通过，我们争取周五给到。", "简短自然，保持原意", ["m1"])
    if first["status"] == "completed":
        await run(first_sid, 1, "continuous-polite-edit", "polish", first["proposal"]["text"], "再客气一点，仍然不要提高承诺", ["m1"])
    context.value = Snapshot(group_id="synthetic", scope="test-only", acl_version="1", cursor="2", messages=[
        Message(id="s1", revision="1", author="小王", author_id="wang", text="今天验收还没通过，交付日期暂时无法确定。回归测试由我负责。"),
        Message(id="q1", revision="1", author="客户", author_id="customer", text="能保证周五上线吗？"),
        Message(id="q2", revision="1", author="经理", author_id="manager", text="谁负责回归测试？")])
    second_sid = service.store.create(principal, SessionCreate(group_id="synthetic", composer_id="smoke-2"))["id"]
    await run(second_sid, 0, "multi-person-reply-without-promising", "compose", "", "说明当前进度和负责人，不承诺上线日期。", ["q1", "q2"])
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "model": settings.model,
              "prompt_version": PROMPT_VERSION, "synthetic_only": True,
              "scope": "three smoke runs; not a Chinese reply accuracy benchmark or production IM acceptance",
              "model_calls": model.calls, "records": records}
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"report": str(path), "model_calls": model.calls,
                      "results": [{"case": r["case"], "status": r["result"]["status"]} for r in records]}, ensure_ascii=False))
    await service.stop()
    service.store.close()
    if len(records) != 3 or any(r["result"]["status"] != "completed" for r in records):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--credential-file")
    parser.add_argument("--output", required=True)
    asyncio.run(main(parser.parse_args()))
