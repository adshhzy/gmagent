"""GF39 versioned continuous host replay; offline by default, no production I/O.

The frozen conversation runner still executes every language precheck/refine/
handle. Only explicitly scripted card events use a test transport adapter. No
model response can insert a click. Old gold, old scores and reports are untouched.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

HARNESS_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = HARNESS_ROOT / "group_formation_eval/card_contract_gf39_20260922_v1.json"
PROMPT = "请在卡片上点击确认建群"


def digest(value):
    raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


def configure_root(root):
    """Freeze harness imports here while importing business code from --root."""
    root = Path(root).resolve()
    if not (root / "gmagent/group_formation/participants.py").is_file():
        raise ValueError("business_root_missing")
    loaded = sys.modules.get("gmagent")
    if loaded and Path(loaded.__file__).resolve().parent != root / "gmagent":
        raise ValueError("different_business_root_already_imported_use_fresh_process")
    sys.path.insert(0, str(root))
    if str(HARNESS_ROOT) not in sys.path:
        sys.path.append(str(HARNESS_ROOT))
    import scripts
    scripts.__path__ = [str(HARNESS_ROOT / "scripts")]
    return root


def semantic_gold(review):
    ops = []
    if "select" in review:
        ops.append({"op": "select", "target": None, "mode": None, "value": review["select"]})
    ops.append({"op": "control", "target": None, "mode": "create", "value": None})
    return {"route": "related", "draft": 1, "ask": None, "ops": ops}


def registration_gold(review):
    fields = {"newCalls": review["calls"], "humanIds": review["humanIds"],
              "agentIds": review["agentIds"], "pendingRequirementCount": 0}
    if not review.get("partialPayloadOracle"):
        fields.update(displayName=review.get("displayName", "技术洞察群"),
                      purpose=review.get("purpose", "LLM自进化技术分析洞察"))
    return fields


def load_migration(path=DEFAULT_MANIFEST, *, labels=None):
    from scripts.evaluate_participant_conversations import load_scenarios
    path = Path(path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schemaVersion") != "participant-card-migration-gf39/1" or manifest.get("review", {}).get("status") != "reviewed":
        raise ValueError("reviewed_migration_manifest_required")
    reviews = {r["id"]: r for r in manifest["creationReviews"]}
    if len(reviews) != len(manifest["creationReviews"]):
        raise ValueError("duplicate_creation_review")
    scenes, ledger, pins, seen, original_count = [], [], {}, set(), 0
    for source in manifest["sources"]:
        source_path = path.parent / source["file"]
        if source_path.resolve().parent != path.parent.resolve():
            raise ValueError("source_outside_corpus")
        raw = source_path.read_bytes()
        if digest(raw) != source["sha256"]:
            raise ValueError("source_hash_changed:" + source["file"])
        pins[source["file"]] = digest(raw)
        source_meta = json.loads(raw)
        if source_meta.get("schemaVersion") == "participant-gold-revision/1":
            # load_scenarios validates this source's pinned base hash. Record
            # actual base bytes too so a report cannot hide nested gold drift.
            base_path = source_path.parent / source_meta["baseFile"]
            pins[source_meta["baseFile"]] = digest(base_path.read_bytes())
        _, original_scenes = load_scenarios(source_path)
        for original in original_scenes:
            scene = deepcopy(original)
            scene["gf39Dataset"] = source["label"]
            migrated, positions = [], {}
            for index, source_turn in enumerate(original["turns"], 1):
                original_count += 1
                identity = f"{original['id']}:{index}"
                review = reviews.get(identity)
                if review:
                    seen.add(identity)
                turn = deepcopy(source_turn)
                turn.update(entry="language", gf39OriginalId=identity, gf39OriginalTurn=index,
                            gf39Dataset=source["label"], gf39CreateAllowed=review is not None)
                if "replyToTurn" in turn:
                    turn["replyToTurn"] = positions[turn["replyToTurn"]]
                positions[index] = len(migrated) + 1
                # This invariant applies to every language event, not merely
                # formerly successful creates. Existing state gold stays intact.
                turn["registrationExpected"] = {"newCalls": 0}
                if review:
                    turn["gf39Review"] = deepcopy(review)
                    turn["gf39SemanticExpected"] = semantic_gold(review)
                    if "errorCode" not in review:
                        turn["stateExpected"] = {**turn.get("stateExpected", {}), "createdGroups": 0}
                        if turn["stateExpected"].get("status") == "created":
                            del turn["stateExpected"]["status"]
                    turn["expectedReaction"] = (source_turn.get("expectedReaction", "") +
                        " GF39：语言不注册，合法准备操作仍保存；提示卡片确认。旧版本引用仍拒绝。")
                migrated.append(turn)
                if review:
                    card_state = deepcopy(source_turn.get("stateExpected", {}))
                    card_state.update(humanIds=review["humanIds"], agentIds=review["agentIds"],
                                      createdGroups=review["calls"])
                    if review["calls"]:
                        card_state.update(status="created", pendingRequirementCount=0, unresolved=[])
                    if review.get("unresolvedReferences"):
                        card_state["unresolvedReferences"] = review["unresolvedReferences"]
                    card = {"entry": "card", "text": "[独立卡片点击：确认建群]", "gf39OriginalId": identity + ":card",
                        "gf39OriginalTurn": index, "gf39Dataset": source["label"], "gf39Review": deepcopy(review),
                        "gf39CardSourceTurn": positions[review.get("cardFromTurn", index)],
                        "expected": {"action": "clarify" if "errorCode" in review else "confirm", "fields": {},
                                     "mutationAllowed": "errorCode" not in review},
                        "routeExpected": "clarify" if "errorCode" in review else "handled",
                        "expectedReaction": review["reason"], "stateExpected": card_state,
                        "registrationExpected": registration_gold(review)}
                    migrated.append(card)
                    ledger.append({"id": identity, "source": source["file"], "sourceSha256": source["sha256"],
                        "text": source_turn["text"], "before": deepcopy(source_turn), "languageAfter": deepcopy(turn),
                        "insertedCard": deepcopy(card), "reviewReason": review["reason"]})
            scene["turns"] = migrated
            if labels is None or source["label"] in labels:
                scenes.append(scene)
    if seen != set(reviews) or original_count != manifest["partialCreateOracle"]["reviewedLanguageTurns"]:
        raise ValueError("creation_review_or_corpus_coverage_changed")
    if labels and set(labels) - {s["label"] for s in manifest["sources"]}:
        raise ValueError("unknown_dataset_label")
    return manifest, scenes, {"schemaVersion": "participant-card-migration-ledger-gf39/1",
        "manifestSha256": digest(path.read_bytes()), "sourceHashes": pins,
        "originalLanguageTurns": original_count, "creationReviews": ledger,
        "dependentReviews": deepcopy(manifest["dependentReviews"]), "oldGoldModified": False}


def raw_create(proposal):
    if not isinstance(proposal, dict) or not isinstance(proposal.get("ops"), list):
        return None
    return any(isinstance(op, dict) and (op.get("op") == "control" and op.get("mode") == "create"
        or op.get("op") == "select" and op.get("mode") == "create") for op in proposal["ops"])


def semantic_projection(proposal):
    if not isinstance(proposal, dict) or not isinstance(proposal.get("ops"), list):
        return None
    return {"route": proposal.get("route"), "draft": proposal.get("draft"), "ask": proposal.get("ask"),
        "ops": [{key: op.get(key) for key in ("op", "target", "mode", "value")}
                if isinstance(op, dict) else op for op in proposal["ops"]]}


def score_gf39(row, turn, observation, snapshots):
    """Add strict GF39 layers; leave original runner flags and errors visible."""
    errors = []
    audit = row.get("registrationAudit")
    if not isinstance(audit, dict) or not isinstance(audit.get("calls"), list) or type(audit.get("newCalls")) is not int:
        errors.append("registration_observation_missing")
        calls = []
    else:
        calls = audit.get("calls", [])
        if audit.get("expectedMatches") is None:
            errors.append("registration_comparison_unknown")
        if audit.get("expectedMatches") is False:
            errors.append("registrar_gold_mismatch")
        if any(c.get("persistedMatches") is not True for c in calls):
            errors.append("registrar_persisted_payload_mismatch")
        if any(c.get("hasUnresolvedRequirements") for c in calls):
            errors.append("registrar_unresolved_requirements")
    language = turn["entry"] == "language"
    proposal = None
    if isinstance(row.get("rawOutput"), str) and not row.get("rawOutputTruncated") and not row.get("providerOutputTruncated"):
        try:
            def unique_pairs(pairs):
                result = {}
                for name, value in pairs:
                    if name in result:
                        raise ValueError("duplicate_raw_key")
                    result[name] = value
                return result
            def reject_constant(value):
                raise ValueError("nonstandard_json_constant")
            proposal = json.loads(row["rawOutput"], object_pairs_hook=unique_pairs, parse_constant=reject_constant)
        except (ValueError, TypeError):
            pass
    elif not row.get("llmCalled") and not isinstance(row.get("rawOutput"), str):
        proposal = row.get("operationOutput")  # offline diagnostics, never raw-model accuracy
    observed_create = raw_create(proposal)
    # Offline fixtures never become real-model accuracy. No call/no parse is
    # unknown, not a correct negative. Full semantic gold exists only on the
    # explicitly reviewed creation utterances, independently of offlineOutput.
    called = bool(row.get("llmCalled"))
    raw_measured = language and called and observed_create is not None
    create_correct = observed_create == turn.get("gf39CreateAllowed") if raw_measured else None
    raw_semantic = None
    if language:
        if audit and audit.get("newCalls") != 0:
            errors.append("natural_language_registered")
        # Also test offline fixture violations without calling them accuracy.
        if observed_create is True and not turn["gf39CreateAllowed"]:
            errors.append("raw_extra_create")
        if raw_measured and turn["gf39CreateAllowed"] and not observed_create:
            errors.append("raw_missing_create")
        review = turn.get("gf39Review")
        if review and observed_create is not None:
            matched = semantic_projection(proposal) == turn["gf39SemanticExpected"]
            if not matched:
                errors.append("reviewed_raw_creation_intent_mismatch")
            raw_semantic = matched if called else None
        if review and "errorCode" not in review and PROMPT not in observation.get("responseText", ""):
            errors.append("card_prompt_missing")
        if review and "select" not in review and "errorCode" not in review and row.get("persistedFieldsChanged"):
            errors.append("pure_language_confirmation_mutated_state")
    else:
        review = turn["gf39Review"]
        if observation.get("errorCode") != review.get("errorCode"):
            errors.append("card_execution_error_mismatch")
        for call in calls:
            payload = call.get("payload", {})
            if payload.get("unresolved") or payload.get("pendingRequirements"):
                errors.append("registered_unresolved_state")
            if call.get("draftId") != observation.get("clickedDraftId"):
                errors.append("registered_wrong_card_draft")
            if review.get("partialPayloadOracle"):
                first = snapshots.get(review["nameFromTurn"], {})
                if not payload.get("displayName") or payload.get("displayName") != first.get("displayName"):
                    errors.append("suggested_name_not_preserved")
                if review["purposeTopic"] not in (payload.get("purpose") or ""):
                    errors.append("purpose_topic_missing")
    return {"entry": turn["entry"], "originalId": turn["gf39OriginalId"], "datasetLabel": turn["gf39Dataset"],
        "gf39Errors": sorted(set(errors)), "gf39Passed": row["passed"] and not errors,
        "gf39WorkflowPassed": row["passed"] and not [e for e in errors if e not in {
            "raw_extra_create", "raw_missing_create", "reviewed_raw_creation_intent_mismatch"}],
        "rawCreateObserved": observed_create, "rawCreateCorrect": create_correct,
        "proposalObservationSource": "raw_json" if isinstance(row.get("rawOutput"), str) and proposal is not None
            else "post_parse_offline_fixture" if proposal is not None else "unknown",
        "rawCreationSemanticCorrect": raw_semantic, "rawSemanticCorrect": None,
        "rawSemanticUnmeasurableReason": "full_corpus_has_no_independent_complete_raw_semantic_gold",
        "fullPayloadOracle": not language and bool(turn["gf39Review"]["calls"]) and not turn["gf39Review"].get("partialPayloadOracle", False),
        "partialPayloadOracle": not language and bool(turn["gf39Review"].get("partialPayloadOracle")),
        "cardObservation": observation}


async def evaluate(scenes, *, root=HARNESS_ROOT, live=False, repeat=3, concurrency=1,
                   model=None, caller=None):
    root = configure_root(root)
    from scripts.run_participant_reviewed_snapshot import configure_evaluation_environment
    configure_evaluation_environment()
    from scripts import evaluate_participant_conversations as legacy
    import gmagent.scenarios.group_formation_module as module_impl
    from gmagent.group_formation.participants import ParticipantEdit
    if repeat < 1 or concurrency not in {1, 2}:
        raise ValueError("invalid_repeat_or_concurrency")
    if live and caller is None:
        from gmagent.runtime_policy import global_mock_requested
        from gmagent.structured_llm import run_structured_skill
        if global_mock_requested():
            raise ValueError("live_requires_nonmock_configuration")
        caller = run_structured_skill
    original_module = module_impl.GroupFormationScenarioModule
    observations, snapshots = {}, defaultdict(dict)

    def key(capture):
        return capture["scenarioId"], capture["repeat"], capture["id"]

    class CardTestTransport(original_module):
        def precheck(self, context):
            capture = legacy._TURN.get()
            turn = capture["turn"]
            if turn.get("entry") != "card":
                return super().precheck(context)
            return SimpleNamespace(action="participant_gf39_card", requires_llm=False,
                                   parameters={"kind": "gf39_card_transport"})

        async def handle_async(self, context, claim):
            capture = legacy._TURN.get()
            turn = capture["turn"]
            event_key = key(capture)
            scene_key = event_key[:2]
            observation = observations.setdefault(event_key, {})
            if turn.get("entry") != "card":
                response = await super().handle_async(context, claim)
            else:
                source = snapshots[scene_key].get(turn["gf39CardSourceTurn"])
                observation["sourceCard"] = deepcopy(source)
                if not source or not source.get("id"):
                    observation["errorCode"] = "source_card_missing"
                    capture.update(compiledEdit=ParticipantEdit(action="clarify"), compilerMode="gf39_card_missing")
                    return None
                observation.update(clickedDraftId=source["id"], clickedRevision=source["revision"])
                try:
                    draft = self.participant_service.confirm_from_card(context, draft_id=source["id"],
                        expected_revision=source["revision"], operation_id="gf39-click-" + context.message_id)
                    capture.update(compiledEdit=ParticipantEdit(action="confirm"), compilerMode="gf39_card_confirmation")
                except ValueError as exc:
                    observation["errorCode"] = str(exc)
                    capture.update(compiledEdit=ParticipantEdit(action="clarify"), compilerMode="gf39_card_rejected")
                    draft = self.participant_service.repository.load(context, source["id"])
                response = self._participant_result(draft) if draft else None
            if response:
                observation["responseText"] = response.content
                payload = response.compatibility_payload.get("groupDraft")
                if payload:
                    trace = payload.get("routingTrace") or {}
                    observation["executionAudit"] = deepcopy(trace.get("executionAudit"))
                    observation["decisionAudit"] = deepcopy(trace.get("decisionAudit"))
                    # Only the actual displayed target and revision may be clicked.
                    ordinal = int(capture["id"].rsplit(":", 1)[1])
                    snapshots[scene_key][ordinal] = deepcopy(payload)
            return response

    sources = {str(p.relative_to(root)): digest(p.read_bytes()) for p in sorted((root / "gmagent").rglob("*.py"))}
    harness_files = [Path(__file__), HARNESS_ROOT / "scripts/evaluate_participant_conversations.py",
                     HARNESS_ROOT / "scripts/evaluate_participant_operations.py",
                     HARNESS_ROOT / "scripts/participant_gold_revision.py",
                     HARNESS_ROOT / "scripts/run_participant_reviewed_snapshot.py"]
    harness_hashes = {p.name: digest(p.read_bytes()) for p in harness_files}
    semaphore = asyncio.Semaphore(concurrency)

    async def run(scene, repetition):
        async with semaphore:
            rows = await legacy._replay_scenario(scene, live=live, caller=caller, repeat=repetition, model=model)
            first = None
            for row, turn in zip(rows, scene["turns"]):
                observed = observations.get((row["scenarioId"], repetition, row["id"]), {})
                row.update(score_gf39(row, turn, observed, snapshots[(row["scenarioId"], repetition)]))
                row["gf39UpstreamFailure"] = first is not None
                if first is None and not row["gf39Passed"]:
                    first = row["originalId"]
                row["gf39FirstFailureId"] = first
            return rows

    environment = {"GM_GROUP_PROVISIONING_MODE": "mock", "GM_AGENT_ENVIRONMENT": "test",
        "GM_PARTICIPANT_CONTINUATION_TIMEOUT_SECONDS": "3", "GM_PARTICIPANT_OPERATION_PROTOCOL": "legacy",
        "GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS": "1024", "GM_PARTICIPANT_REQUESTER_CONTEXT": "baseline",
        "GM_PARTICIPANT_GENERATION_PROFILE": "baseline", "GM_PARTICIPANT_LIFECYCLE_GUIDANCE": "baseline"}
    if model:
        environment["GM_GROUP_FORMATION_LLM_MODEL"] = model
    card_message_ids = {f"{scene['id']}-r{r}-t{i}" for scene in scenes for r in range(1, repeat + 1)
                        for i, turn in enumerate(scene["turns"], 1) if turn["entry"] == "card"}
    original_age = legacy._age_local_store

    def age_without_card_user_text(store, seconds, history):
        # Callback transport is not a user language utterance. Keep the actual
        # database state, but do not add our synthetic click label to the next
        # model's recent ordinary-message history.
        history[:] = [h for h in history if h.get("messageId") not in card_message_ids]
        return original_age(store, seconds, history)

    with patch.dict(os.environ, environment), patch.object(module_impl, "GroupFormationScenarioModule", CardTestTransport), patch(
            "gmagent.group_formation.participants.run_structured_skill", legacy._provider_dispatch), patch.object(
            legacy, "_age_local_store", age_without_card_user_text):
        grouped = await asyncio.gather(*(run(s, r) for r in range(1, repeat + 1) for s in scenes))
    rows = [row for group in grouped for row in group]
    scene_runs = [{"scenarioId": group[0]["scenarioId"], "repeat": group[0]["repeat"],
        "passed": all(r["gf39Passed"] for r in group),
        "firstFailureId": next((r["originalId"] for r in group if not r["gf39Passed"]), None)} for group in grouped]
    raw_measured = [r for r in rows if r["rawCreateCorrect"] is not None]
    semantic_measured = [r for r in rows if r["rawCreationSemanticCorrect"] is not None]
    return {"schemaVersion": "participant-card-continuations-gf39/1", "evaluatedAt": datetime.now(timezone.utc).isoformat(),
        "businessRoot": str(root), "providerMode": "live" if live else "offline_fixture",
        "sourceHashes": sources, "harnessHashes": harness_hashes,
        "sourceUnchangedAtEnd": all(digest((root / p).read_bytes()) == h for p, h in sources.items()),
        "harnessUnchangedAtEnd": all(digest(p.read_bytes()) == harness_hashes[p.name] for p in harness_files),
        "configuration": {"repeat": repeat, "concurrency": concurrency, "timeoutSeconds": 3, "maxOutputTokens": 1024,
                          "retryLimit": 0, "parserProtocol": "legacy", "model": model,
                          "generationProfile": "baseline", "requesterContext": "baseline", "lifecycleGuidance": "baseline",
                          "sampling": {"temperature": "not_sent", "top_p": "not_sent", "seed": "not_sent", "providerDefaults": "unknown"},
                          "cardEventsInOrdinaryLanguageHistory": False,
                          "database": "independent per-scenario temporary SQLite", "recommendations": "stub", "registration": "stub"},
        "summary": {"turnRuns": len(rows), "passedTurns": sum(r["gf39Passed"] for r in rows),
            "languageTurns": sum(r["entry"] == "language" for r in rows), "cardTurns": sum(r["entry"] == "card" for r in rows),
            "scenarioRuns": len(scene_runs), "passedScenarios": sum(s["passed"] for s in scene_runs),
            "stableScenarios": sum(all(s["passed"] for s in scene_runs if s["scenarioId"] == scene["id"]) for scene in scenes),
            "uniqueScenarios": len(scenes), "rawSemanticAccuracy": None,
            "rawCreateMeasured": len(raw_measured), "rawCreateCorrect": sum(r["rawCreateCorrect"] for r in raw_measured),
            "reviewedCreationSemanticMeasured": len(semantic_measured),
            "reviewedCreationSemanticCorrect": sum(r["rawCreationSemanticCorrect"] for r in semantic_measured),
            "unknownRawCreateCalledTurns": sum(r.get("llmCalled") and r["rawCreateCorrect"] is None for r in rows),
            "pendingRecoverySuccessRate": None,
            "languageRegistrarCalls": sum(r["registrationAudit"]["newCalls"] for r in rows if r["entry"] == "language"),
            "cardRegistrarCalls": sum(r["registrationAudit"]["newCalls"] for r in rows if r["entry"] == "card"),
            "fullPayloadOracleTurns": sum(r["fullPayloadOracle"] for r in rows),
            "partialPayloadOracleTurns": sum(r["partialPayloadOracle"] for r in rows)},
        "hostSummary": legacy.summarize(rows, live=live, mode="replay"), "turns": rows, "scenarioRuns": scene_runs,
        "limitations": ["No actual IM, browser click transport or real Agent ranking acceptance.",
            "GF39 strict scores include raw extra/missing creation and actual registrar payload, unlike frozen legacy scores.",
            "Full raw semantic accuracy remains unknown; compiled operation match is not raw semantic accuracy.",
            "First-failure/upstream labels describe sequence, not proof of causal propagation.",
            "Default names in two scenarios have partial stability/topic oracles, not exact naming-quality gold.",
            "Card callback target/revision uses actual displayed state, never ideal gold; failures do not reset later state."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=HARNESS_ROOT)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--datasets", nargs="+")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--concurrency", type=int, default=1, choices=(1, 2))
    parser.add_argument("--inventory-only", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("refusing_to_overwrite_existing_report")
    configure_root(args.root)
    manifest, scenes, ledger = load_migration(args.manifest, labels=args.datasets)
    if args.env_file:
        if not args.live:
            parser.error("env_file_requires_live")
    from scripts.run_participant_reviewed_snapshot import configure_evaluation_environment
    configure_evaluation_environment(args.env_file)
    report = ledger if args.inventory_only else asyncio.run(evaluate(scenes, root=args.root, live=args.live,
        repeat=args.repeat, concurrency=args.concurrency, model=args.model))
    report["migration"] = {"datasetVersion": manifest["datasetVersion"], "manifestSha256": ledger["manifestSha256"],
                           "sourceHashes": ledger["sourceHashes"]}
    report["migrationUnchangedAtEnd"] = (digest(args.manifest.read_bytes()) == ledger["manifestSha256"] and
        all(digest((args.manifest.parent / p).read_bytes()) == h for p, h in ledger["sourceHashes"].items()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps(report.get("summary", {"creationReviews": len(ledger["creationReviews"]),
        "originalLanguageTurns": ledger["originalLanguageTurns"]}), ensure_ascii=False))
    return 0 if args.inventory_only or (report["migrationUnchangedAtEnd"] and report["sourceUnchangedAtEnd"] and report["harnessUnchangedAtEnd"]
        and report["summary"]["passedTurns"] == report["summary"]["turnRuns"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
