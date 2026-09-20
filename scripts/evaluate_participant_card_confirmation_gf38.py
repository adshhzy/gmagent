"""GF38 isolated card-only execution replay (offline by default).

Live explicitly calls only the operation parser on synthetic current state.
Registration and recommendations always remain stubs. Subsequent turns consume
real persisted state; no turn-level gold resets or production service requests.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.participant_card_confirmation_contract_gf38 import load_dataset, score_turn, summarize
from scripts.evaluate_participant_conversations import RecommendationStub, _seed, _state, _registration_projection
from scripts.evaluate_participant_operations import fixture_context, extract_usage

DEFAULT_CASES = ROOT / "group_formation_eval/card_confirmation_gf38_20260920_v4.json"
COMPILER_ONLY_SCENARIOS = {"gf38_invalid_compound_create":
    "Injected create+defer conflict tests atomic protocol refusal, not a correct natural-language model answer."}


def visible_identities(payload, resolver, context):
    """Measurement-only exact binding to the same visible projection."""
    candidates = resolver.candidates(context)
    refs, owners = {}, {}
    for projected in payload.get("people", []):
        matches = [person for person in candidates if person.get("displayName") == projected.get("name")]
        if len(matches) != 1:
            continue
        person = matches[0]
        for alias in [person["id"], person["displayName"], *person.get("aliases", []), projected["ref"]]:
            if alias in {"我", "本人"}:
                continue
            owners.setdefault(alias, set()).add(person["id"])
    for alias, values in owners.items():
        if len(values) == 1:
            refs[alias] = next(iter(values))
    return refs


async def evaluate(dataset, *, live=False, caller=None):
    from gmagent.group_formation.participants import ParticipantFormationService, ParticipantDraft, DEFAULT_GM_MODEL
    from gmagent.group_formation.participant_operations import (
        build_operation_context, operation_instructions, operation_output_schema,
        parse_operation_result, compile_operations)
    from gmagent.group_formation.participant_generation_profiles import requester_context
    from gmagent.group_formation.service import GroupFormationService
    from gmagent.integration_store import IntegrationStore
    from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule
    if live and caller is None:
        from gmagent.runtime_policy import global_mock_requested
        from gmagent.structured_llm import run_structured_skill
        if global_mock_requested():
            raise ValueError("live_requires_real_parser_configuration")
        caller = run_structured_skill
    source_paths = [*sorted((ROOT / "gmagent/group_formation").glob("*.py")),
                    ROOT / "gmagent/scenarios/group_formation_module.py", Path(__file__),
                    ROOT / "scripts/participant_card_confirmation_contract_gf38.py"]
    source_hashes = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths}
    rows = []
    excluded = []
    environment = {"GM_GROUP_PROVISIONING_MODE": "mock", "GM_AGENT_ENVIRONMENT": "test"}
    with patch.dict(os.environ, environment):
        for scene in dataset["scenarios"]:
            if live and scene["id"] in COMPILER_ONLY_SCENARIOS:
                excluded.append({"scenarioId": scene["id"], "reason": COMPILER_ONLY_SCENARIOS[scene["id"]]})
                continue
            base, seeds, resolver = fixture_context({**scene, "text": scene["turns"][0]["text"]})
            base = replace(base, origin_group_key="synthetic-gf38-" + scene["id"])
            seeds = [d.model_copy(update={"origin_group_key": base.origin_group_key}) for d in seeds]
            registrations, created, revisions, rows_for_scene = [], set(), {}, []
            with tempfile.TemporaryDirectory(prefix="gf38-card-confirmation-") as directory:
                store = IntegrationStore(Path(directory) / "isolated.sqlite3")
                def register(draft):
                    registrations.append(_registration_projection(draft.model_dump(mode="json", by_alias=True)))
                    created.add(draft.id)
                    return "synthetic-created-" + draft.id
                service = ParticipantFormationService(store, registrar=register, agent_resolver=RecommendationStub())
                module = GroupFormationScenarioModule(GroupFormationService(None, store=store), None,
                                                      participant_service=service)
                _seed(service, base, seeds)
                target_id = seeds[0].id if seeds else None
                for index, turn in enumerate(scene["turns"], 1):
                    started = time.perf_counter()
                    before = service.repository.load(base, target_id)
                    context = replace(base, text=turn["text"], message_id=f"{scene['id']}-{index}",
                        requester_id=turn.get("requesterId", base.requester_id),
                        origin_group_key=turn.get("originGroupKey", base.origin_group_key))
                    revisions[index] = before.revision if before else None
                    observation = {"rawProposal": None, "proposalPreserved": None,
                                   "responseText": "", "error": None}
                    calls_before = len(registrations)
                    returned, original, raw, edit = None, None, None, None
                    try:
                        if turn["entry"] == "card":
                            revision = revisions[turn["cardRevisionFromTurn"]] if "cardRevisionFromTurn" in turn else revisions[index]
                            returned = service.confirm_from_card(context, draft_id=target_id,
                                expected_revision=revision, operation_id=turn.get("operationId", f"click-{scene['id']}-{index}"))
                        else:
                            raw = deepcopy(turn["proposal"])
                            payload = requester_context(build_operation_context(context, [before] if before else [], resolver),
                                os.getenv("GM_PARTICIPANT_REQUESTER_CONTEXT", "baseline"))
                            observation["visibleIdentities"] = visible_identities(payload, resolver, context)
                            if live:
                                instructions = operation_instructions(payload,
                                    lifecycle_profile=os.getenv("GM_PARTICIPANT_LIFECYCLE_GUIDANCE", "baseline"),
                                    decision_profile=os.getenv("GM_PARTICIPANT_GENERATION_PROFILE", "baseline"))
                                def parse_capture(text):
                                    observation["rawOutput"] = text
                                    return parse_operation_result(text)
                                parsed, meta = await asyncio.wait_for(caller(payload, instructions=instructions,
                                    output_name="participant_operations", output_schema=operation_output_schema(),
                                    parse_output=parse_capture, max_output_tokens=1024, timeout_seconds=3,
                                    model=os.getenv("GM_GROUP_FORMATION_LLM_MODEL", DEFAULT_GM_MODEL),
                                    retry_limit=0, retry_structured_output=False,
                                    tool_description="Parse participant operations only; never execute invitations."), timeout=3.25)
                                if meta.get("usedMock") or meta.get("provider") == "mock":
                                    raise ValueError("unexpected_mock")
                                observation.update(extract_usage(meta))
                                observation["provider"] = meta.get("provider")
                                observation["model"] = meta.get("model")
                                observation["instructionsSha256"] = hashlib.sha256(instructions.encode()).hexdigest()
                                observation["inputPayload"] = payload
                                observation["inputSha256"] = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                                raw = parsed.model_dump(mode="json", by_alias=True)
                            original = deepcopy(raw)
                            observation["rawProposal"] = deepcopy(raw)
                            edit, mode = compile_operations(raw, context, [before] if before else [], resolver)
                            observation["compiledEdit"] = edit.model_dump(mode="json", by_alias=True)
                            if turn.get("viaModule"):
                                async def prepared_interpret(*args, **kwargs):
                                    return edit, mode
                                with patch.object(service, "interpret", prepared_interpret):
                                    response = await module.try_handle_async(context)
                                if response:
                                    observation["responseText"] = response.content
                                    draft_payload = response.compatibility_payload.get("groupDraft")
                                    returned = ParticipantDraft.model_validate(draft_payload) if draft_payload else None
                                else:
                                    observation["error"] = "module_not_claimed"
                            else:
                                returned = service.apply(context, edit, mode, draft_id=target_id,
                                    expected_revision=before.revision if before else None)
                            observation["proposalPreserved"] = raw == original
                        if returned:
                            observation["responseDraft"] = returned.model_dump(mode="json", by_alias=True)
                            observation["responseText"] = observation["responseText"] or service.content(returned)
                            target_id = target_id or returned.id
                    except Exception as exc:
                        observation["error"] = type(exc).__name__
                        observation["errorCode"] = str(exc) if isinstance(exc, (ValueError, KeyError)) else None
                        if raw is not None:
                            observation["proposalPreserved"] = raw == original
                    stored = service.repository.load(base, target_id)
                    observation["registrations"] = deepcopy(registrations[calls_before:])
                    observation["state"] = _state(stored, draft_count=len(service.repository.list_drafts(base)),
                                                   created_groups=len(created))
                    observation["beforeState"] = _state(before)
                    observation["latencyMs"] = round((time.perf_counter() - started) * 1000, 3)
                    scored = score_turn(turn, observation)
                    scored["rawSemanticAccuracyEvidence"] = live
                    row = {"id": f"{scene['id']}:{index}", "scenarioId": scene["id"], "turn": index,
                           "entry": turn["entry"], "text": turn["text"], "expectedReaction": turn["expectedReaction"],
                           "executionExpected": turn["executionExpected"], "semanticExpected": turn.get("semanticExpected"),
                           "stateExpected": turn["stateExpected"], "observation": observation, **scored}
                    row["fixtureContractPassed"] = scored["workflowPassed"] and (
                        scored["semanticCorrect"] is None or scored["semanticCorrect"] == turn.get("fixtureSemanticCorrect", True)) if not live else None
                    rows.append(row)
                    rows_for_scene.append(row)
    unchanged = all(hashlib.sha256((ROOT / p).read_bytes()).hexdigest() == digest for p, digest in source_hashes.items())
    return {"schemaVersion": "participant-card-confirmation-evaluation/1", "mode": "live_parser" if live else "offline_fixture",
        "evaluatedAt": datetime.now(timezone.utc).isoformat(), "datasetVersion": dataset["datasetVersion"],
        "summary": summarize(rows, live=live), "turns": rows, "sourceHashes": source_hashes, "sourceUnchangedAtEnd": unchanged,
        "fixtureContractPassed": all(r["fixtureContractPassed"] for r in rows) if not live else None,
        "excludedCompilerOnlyScenarios": excluded,
        "limitations": ["Synthetic roster and Mock registration only; no actual IM or UI click transport acceptance.",
            "Direct parser generation ignores production shortcuts; viaModule checks dispatch/response with prepared proposal.",
            "Raw semantic exact scoring remains separate from workflow blocking; fixtures are not model accuracy.",
            "Historical corpora, strict scores, baselines and reports are read-only and not revised by this runner."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.env_file and not args.live:
        parser.error("--env-file requires --live")
    if args.env_file:
        from dotenv import load_dotenv
        load_dotenv(args.env_file, override=False)
    if args.output.exists():
        parser.error("refusing to overwrite an existing report")
    data = load_dataset(args.cases)
    digest = hashlib.sha256(args.cases.read_bytes()).hexdigest()
    report = asyncio.run(evaluate(data, live=args.live))
    report["datasetSha256"] = digest
    report["datasetUnchangedAtEnd"] = hashlib.sha256(args.cases.read_bytes()).hexdigest() == digest
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 0 if report["sourceUnchangedAtEnd"] and report["datasetUnchangedAtEnd"] and (
        report["fixtureContractPassed"] if not args.live else all(r["passed"] for r in report["turns"])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
