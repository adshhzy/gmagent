"""Offline command + conversation replay against actual previous SQLite state."""
from __future__ import annotations
import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gmagent.group_formation.participants import ParticipantFormationService, ParticipantEdit
from gmagent.group_formation.member_editor import candidates, update_members
from gmagent.group_formation.participant_agents import ParticipantAgentResolver
from gmagent.group_formation.service import GroupFormationService
from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.integration_store import IntegrationStore
from gmagent.scenarios.module_runtime import ScenarioDispatchContext

DATASET = ROOT / "group_formation_eval/member_editor_conversations_v1.json"


def evaluate():
    corpus = json.loads(DATASET.read_text(encoding="utf-8"))
    rows = []
    for scenario in corpus["scenarios"]:
        with tempfile.TemporaryDirectory(prefix="gm-member-editor-") as directory, patch.dict(os.environ,
                {"GM_AGENT_ENVIRONMENT":"development", "GM_GROUP_PROVISIONING_MODE":"mock"}):
            created = {}
            def registrar(draft):
                created[draft.id] = [p.directory_id for p in draft.participants]
                return "mock_" + draft.id
            service = ParticipantFormationService(IntegrationStore(Path(directory) / "test.sqlite"), registrar=registrar,
                agent_resolver=ParticipantAgentResolver(GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"))))
            members = tuple({"id":i,"displayName":name,"actorType":"human"} for i,name in
                [("owner","梁清"),("supply","韩舟"),("finance","何嘉"),("qa","杜妍")])
            context = ScenarioDispatchContext(tenant_id="member-eval",platform="im",origin_group_key="synthetic-source",
                requester_id="owner",requester_name="梁清",requester_type="human",requester_permissions=(),
                message_id="initial-state",text="拉韩舟、何嘉建一个销售复盘群",group_members=members)
            initial, complete = service.parse(context, None)
            if not complete:
                raise ValueError("invalid initial fixture")
            draft = service.apply(context, initial)
            agents = candidates(service, context, draft.id, kind="agent")["items"]
            if len(agents) < 2:
                raise ValueError("directory fixture needs two available Agents")
            def identifier(value):
                return agents[int(value[-1])]["id"] if value.startswith("$agent") else value
            for index, turn in enumerate(scenario["turns"], 1):
                before = service.repository.load(context, draft.id)
                context = replace(context, message_id=f"member-editor-turn-{index}", text=turn.get("text", "卡片编辑"))
                errors = []
                caught = None
                try:
                    if "text" in turn:
                        if "edit" in turn:
                            operation = ParticipantEdit.model_validate(turn["edit"])
                        else:
                            operation, complete = service.parse(context, before)
                            if not complete:
                                raise ValueError("offline_language_parse_incomplete")
                        service.apply(context, operation, draft_id=before.id, expected_revision=before.revision)
                    else:
                        raw = {"draftId":before.id,"operationId":context.message_id,
                               "expectedRevision":before.revision + turn.get("revisionOffset",0),
                               "removeReferences":turn.get("removeReferences",[]),
                               **{verb:[{"kind":kind,"id":identifier(value)} for kind,value in turn.get(verb,[])] for verb in ("add","remove")}}
                        result = update_members(service, context, raw)
                        if turn.get("replay") and update_members(service, context, raw) != result:
                            errors.append("idempotency_mismatch")
                except ValueError as exc:
                    caught = str(exc)
                draft = service.repository.load(context, before.id)
                expected_error = turn.get("expectedError")
                if expected_error:
                    if not caught or expected_error not in caught: errors.append("expected_error_missing")
                    if before.model_dump() != draft.model_dump(): errors.append("rejected_command_mutated_state")
                elif caught:
                    errors.append(caught)
                actual = {"expectedHumans":sorted(p.directory_id for p in draft.participants if p.kind == "human"),
                    "expectedAgents":sum(p.kind == "agent" for p in draft.participants), "expectedStatus":draft.status,
                    "expectedName":draft.display_name,"expectedTargetHumans":draft.target_humans,"expectedUnresolved":len(draft.unresolved)}
                for key, value in actual.items():
                    expected = sorted(turn[key]) if key == "expectedHumans" and key in turn else turn.get(key)
                    if key in turn and expected != value: errors.append(f"{key}: expected {expected!r}, got {value!r}")
                if draft.purpose != before.purpose: errors.append("purpose_overwritten")
                if draft.status == "created" and created.get(draft.id) != [p.directory_id for p in draft.participants]: errors.append("creation_roster_mismatch")
                rows.append({"scenarioId":scenario["id"],"turn":index,"expectedReaction":turn["expectedReaction"],
                             "passed":not errors,"errors":errors,"revisionBefore":before.revision,"revisionAfter":draft.revision})
    return {"schemaVersion":"participant-member-editor-report/1","providerMode":"offline",
            "datasetSha256":hashlib.sha256(DATASET.read_bytes()).hexdigest(),"productionReadinessEvidence":False,
            "languageAccuracy":None,"scenarios":len(corpus["scenarios"]),"turnCount":len(rows),
            "passedTurns":sum(r["passed"] for r in rows),"passed":all(r["passed"] for r in rows),"turns":rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = evaluate()
    if args.output.resolve().is_relative_to(DATASET.parent.resolve()):
        parser.error("Do not write reports over datasets")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k != "turns"}, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)
