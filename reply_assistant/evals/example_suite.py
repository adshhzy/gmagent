"""Opt-in real-model exercise of the exact simulator cases; synthetic context only.

Execution/contract checks are automatic. Semantic rubrics remain explicitly unreviewed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import hashlib
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from reply_assistant.config import Settings
from reply_assistant.contracts import Preflight, Principal, RunRequest, SessionCreate, VersionSelection, WorkspaceSave
from reply_assistant.errors import ReplyError
from reply_assistant.examples import ExampleProvider, catalog
from reply_assistant.model import ModelGateway, PROMPT_VERSION
from reply_assistant.service import ReplyService


class NoHost:
    async def read(self, *args):
        raise AssertionError("This evaluation cannot read host data")


class CappedGateway(ModelGateway):
    def __init__(self, settings, limit):
        super().__init__(settings)
        self.calls, self.limit = 0, limit

    async def turn(self, messages, tools):
        if self.calls >= self.limit:
            raise ReplyError("evaluation_budget", "本次评测达到调用上限")
        self.calls += 1
        return await super().turn(messages, tools)

    async def complete(self, stage, payload):
        if self.calls >= self.limit:
            raise ReplyError("evaluation_budget", "本次评测达到调用上限")
        self.calls += 1
        return await super().complete(stage, payload)


async def main(args):
    path = Path(args.output)
    if path.exists():
        raise SystemExit("Evaluation reports are immutable; choose a new output path")
    if args.credential_file:
        for line in Path(args.credential_file).read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key in ("REPLY_ASSIST_API_KEY", "DEEPSEEK_API_KEY", "REPLY_ASSIST_SEARCH_API_KEY",
                               "REPLY_ASSIST_SEARCH_PROVIDER", "TAVILY_API_KEY", "BOCHA_API_KEY") and not os.getenv(key):
                os.environ[key] = value.strip().strip('"').strip("'")
    settings = replace(Settings.from_env(), database=":memory:")
    if not settings.api_key:
        raise SystemExit("No reply model credential configured")
    cases = [c for c in catalog() if not args.case or c["id"] in args.case]
    if not cases or (args.case and set(args.case) - {c["id"] for c in cases}):
        raise SystemExit("Unknown case ID")
    provider = ExampleProvider(NoHost())
    model = CappedGateway(settings, args.max_calls)
    if args.recorded_search:
        from reply_assistant.tests.research_fixture import RecordedSearch
        search = RecordedSearch()
    else:
        search = None
    service = ReplyService(settings, provider, model, search=search)
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "model": settings.model,
              "prompt_version": PROMPT_VERSION, "synthetic_only": True,
              "model_call_limit": args.max_calls,
              "search_mode": "fixed-document-fixture-not-live-search" if args.recorded_search else "configured-provider",
              "catalog_sha256": hashlib.sha256(json.dumps(catalog(), ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
              "scope": "Simulator cases; automatic status and lifecycle checks, separate manual semantic review required.", "cases": []}
    path.parent.mkdir(parents=True, exist_ok=True)
    def save():
        report["model_calls"] = model.calls
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        for case in cases:
            principal = Principal(tenant_id="evaluation", user_id="synthetic:lin", actor_id="lin", groups=[])
            room = provider.load(principal, case["id"])
            principal.groups = [room["group_id"]]
            sid = service.store.create(principal, SessionCreate(group_id=room["group_id"], composer_id=case["id"]))["id"]
            record = {"id": case["id"], "title": case["title"], "semantic_review": "unreviewed", "steps": []}
            report["cases"].append(record)
            draft, revision, previous = case["draft"], 0, None
            completed_versions = {}
            requirements = list(case.get("requirements", []))
            for index, step in enumerate(case["steps"]):
                if index:
                    provider.advance(principal, room["group_id"], index - 1)
                if step.get("new_reply"):
                    service.store.delete(sid, principal)
                    sid = service.store.create(principal, SessionCreate(group_id=room["group_id"], composer_id=case["id"]))["id"]
                    draft, revision, previous = case["draft"], 0, None
                    completed_versions = {}
                    requirements = list(case.get("requirements", []))
                row = {"step": index, "rubric": step["expect"]}
                record["steps"].append(row)
                if step.get("change"):
                    if not previous or previous["status"] != "completed":
                        row.update(contract_pass=False, error="No completed prior draft to validate")
                    else:
                        current = await service.result(previous["run_id"], principal)
                        try:
                            await service.preflight(previous["run_id"], principal, Preflight(composer_revision=0))
                            row.update(contract_pass=False, error="Unexpectedly allowed old draft")
                        except ReplyError as error:
                            row.update(contract_pass=current["status"] == "invalidated" and error.code == "draft_unavailable",
                                       status=current["status"], preflight_code=error.code)
                    save()
                    continue
                base_id, variant_id = None, None
                if "requirements" in step:
                    # Full user-maintained list; absence means keep the actual
                    # prior workspace list, including after choosing an old run.
                    requirements = list(step["requirements"])
                base = completed_versions.get(step["select_revision"]) if "select_revision" in step else previous
                if "select_revision" in step and base is None:
                    row.update(contract_pass=False, error="Selected revision has no completed actual result")
                    save()
                    continue
                state = await service.restore(sid, principal)
                saved = await service.save_workspace(sid, principal, WorkspaceSave(
                    workspace_revision=state["workspace_revision"], editor_text=draft,
                    instruction=step["instruction"], mode=step.get("mode", case["mode"]),
                    research=case.get("research", False), target_ids=step.get("target_ids", case["target_ids"]),
                    requirements=requirements))
                if base and base["status"] == "completed":
                    base_id = base["run_id"]
                    variant_id = step.get("select_variant")
                    selected_state = await service.select(sid, principal, VersionSelection(
                        workspace_revision=saved["workspace_revision"], run_id=base_id,
                        variant_id=variant_id, composer_revision=0))
                    selected = service.store.select_variant(selected_state["result"]["proposal"], variant_id)
                    draft = selected["text"]
                    row["base_selection"] = {"run_id": base_id, "revision": base["revision"],
                        "variant_id": variant_id or "primary", "text": draft}
                req = RunRequest(request_id=f"{case['id']}-{index}", base_revision=revision, mode=step.get("mode", case["mode"]), base_run_id=base_id, base_variant_id=variant_id,
                    draft=draft, instruction=step["instruction"], target_ids=step.get("target_ids", case["target_ids"]), composer_revision=0,
                    research=case.get("research", False), refresh_research=step.get("refresh_research", False),
                    requirements=requirements)
                handle = await service.start(principal, sid, req)
                task = service.tasks.get(handle["run_id"])
                if task:
                    await task
                previous = await service.result(handle["run_id"], principal)
                revision = handle["revision"]
                row.update(request=req.model_dump(), result=previous,
                           contract_pass=previous["status"] == step.get("expected_status", "completed"))
                if previous["status"] == "completed":
                    draft = previous["proposal"]["text"]
                    completed_versions[revision] = previous
                    selected = await service.select(sid, principal, VersionSelection(
                        workspace_revision=previous["workspace_revision"], run_id=previous["run_id"], composer_revision=0))
                    checked = await service.preflight(previous["run_id"], principal, Preflight(
                        composer_revision=0, binding_token=selected["binding_token"]))
                    row["preflight"] = {"allowed": checked["allowed"], "text_matches": checked["text"] == draft}
                    row["contract_pass"] = row["contract_pass"] and checked["allowed"] and checked["text"] == draft
                restored = await service.restore(sid, principal)
                row["restored_workspace"] = {"requirements": restored["workspace"]["requirements"],
                    "selected_run_id": restored["workspace"]["selected_run_id"],
                    "version_revisions": [v["revision"] for v in restored["versions"]]}
                data = service.store.run(handle["run_id"], principal)["data"]
                row["audits"] = data.get("audits", [])
                row["attempts"] = data.get("attempts", [])
                row["validation_errors"] = data.get("validation_errors", [])
                save()
                print(json.dumps({"case": case["id"], "step": index + 1, "status": previous["status"],
                                  "contract_pass": row["contract_pass"]}, ensure_ascii=False), flush=True)
            service.store.delete(sid, principal)
            del provider.rooms[room["group_id"]]
        save()
    finally:
        save()
        await service.stop()
        service.store.close()
    if any(not step.get("contract_pass") for c in report["cases"] for step in c["steps"]):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--credential-file")
    parser.add_argument("--output", required=True)
    parser.add_argument("--case", action="append")
    parser.add_argument("--max-calls", type=int, default=40)
    parser.add_argument("--recorded-search", action="store_true", help="Use fixed test excerpts; does not verify live search")
    asyncio.run(main(parser.parse_args()))
