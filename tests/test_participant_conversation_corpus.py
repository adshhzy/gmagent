"""Public conversational gold integrity, not assertions that the product passes."""
from collections import Counter
import json
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from gmagent.group_formation.participants import ParticipantEdit

ROOT = Path(__file__).resolve().parents[1]
PATHS = [ROOT / "group_formation_eval" / name for name in
         ("conversations_core_v1.json", "conversations_boundaries_v1.json",
          "conversations_regressions_20260911_v1.json")]


def datasets():
    return [json.loads(path.read_text(encoding="utf-8")) for path in PATHS]


def test_corpus_has_distinct_multiturn_scenarios_and_human_readable_oracles():
    payloads = datasets()
    scenarios = [s for payload in payloads for s in payload["scenarios"]]
    assert len(scenarios) >= 48
    assert len({s["id"] for s in scenarios}) == len(scenarios)
    assert all(payload["split"] == "development" for payload in payloads)
    assert all(payload["schemaVersion"] == "participant-conversations-eval/1" for payload in payloads)
    dialogues = [tuple(turn["text"].strip() for turn in s["turns"]) for s in scenarios]
    assert len(set(dialogues)) == len(dialogues)
    assert all(len(s["turns"]) >= 3 for s in scenarios)
    turns = [turn for s in scenarios for turn in s["turns"]]
    assert len(turns) >= 190
    assert all(isinstance(turn["expectedReaction"], str) and len(turn["expectedReaction"]) >= 8 for turn in turns)
    assert all(type(turn["expected"]["mutationAllowed"]) is bool for turn in turns)
    assert sum(not turn["expected"]["mutationAllowed"] for turn in turns) >= 40
    assert sum(bool(turn.get("stateExpected")) for turn in turns) >= 100


@pytest.mark.parametrize("path", PATHS, ids=lambda path: path.stem)
def test_declared_operations_are_typed_and_evidence_is_from_current_utterance(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    aliases = {field.alias or name for name, field in ParticipantEdit.model_fields.items()}
    for scenario in data["scenarios"]:
        for index, turn in enumerate(scenario["turns"], 1):
            label = f"{scenario['id']}:{index}"
            assert not {"draftOverrides", "fixture"}.intersection(turn), label
            assert set(turn["expected"].get("fields", {})) <= aliases, label
            assert turn.get("routeExpected") in {None, "handled", "clarify", "fallback"}, label
            output = turn.get("offlineOutput")
            if output is not None:
                parsed = OperationResult.model_validate(output)
                for operation in parsed.ops:
                    assert operation.evidence in turn["text"], (label, operation.evidence)


def test_corpus_keeps_actual_user_language_and_distinguishes_counts_from_choices():
    scenarios = [s for payload in datasets() for s in payload["scenarios"]]
    texts = [turn["text"] for s in scenarios for turn in s["turns"]]
    for text in ("建一个LLM辅助智能驾驶讨论群", "拉两个合适的Agent", "再增加一个Agent",
                 "给一些三个Agent的方案", "增加一个Agent", "不用拉黄挺了",
                 "把石磊带上", "按方案三建群吧"):
        assert text in texts
    fields = Counter(field for s in scenarios for turn in s["turns"]
                     for field in turn["expected"].get("fields", {}))
    for name in ("targetAgents", "maxAgents", "addReferences", "removeReferences",
                 "agentPolicy", "selectedAgentProposal", "queryKind"):
        assert fields[name] >= 3, (name, fields[name])
