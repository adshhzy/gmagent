"""Presentation-only card scores must not promote clues to business facts."""
from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from gmagent.visualization.evaluation.dataset import load_dataset
from gmagent.visualization.evaluation.metrics import evaluate_checkpoint, check_thresholds
from gmagent.visualization.evaluation.runner import observe_current, evaluate_observations


def fixture():
    message = {"id": "m1", "text": "审批还没回。"}
    gold = {
        "id": "permit", "recordRefs": [{"type": "task", "id": "t1"}], "evidenceIds": ["m1"],
        "progress": "blocked", "owner": None, "deadline": None,
        "blocker": {"active": True, "reasonValues": [message["text"]], "evidenceIds": ["m1"]},
        "attention": {"allowedKinds": ["blocker"], "requiredAny": [message["text"]]},
        "facts": [{"id": "reason", "field": "blocking_reason", "values": [message["text"]], "critical": True, "evidenceIds": ["m1"]}],
        "cardFacts": [{"id": "quoted_context", "surface": "attention", "values": ["关联原话｜审批还没回。"], "attentionLabels": ["关联原话"]}],
    }
    point = {"id": "p1", "snapshot": {"messages": [message]}, "gold": {"workstreams": [gold]}}
    graph = {"nodes": [{"id": "n1", "kind": "workstream", "data": {
        "recordRefs": deepcopy(gold["recordRefs"]), "progressStatus": {"value": "blocked"}, "blockingReason": "", "evidence": [deepcopy(message)]}}]}
    observed = {
        "briefs": [{"nodeId": "n1", "brief": {"summary": {"source": "unavailable"},
                    "attention": {"kind": "blocker", "source": "message", "text": message["text"]}}}],
        "cards": [{"nodeId": "n1", "cardContent": {"summary": "准备活动许可材料", "summaryLabel": "讨论目标",
                   "attention": "关联原话｜审批还没回。", "attentionLabel": "关联原话", "attentionTone": "warning"}}],
    }
    return point, graph, observed


def test_qualified_quote_can_cover_card_fact_without_covering_structured_blocker_reason():
    result = evaluate_checkpoint(*fixture())
    assert result["metrics"]["card_key_fact_coverage"]["value"] == 1
    assert result["metrics"]["card_generic_attention_rate"]["value"] == 0
    assert result["metrics"]["blocker_reason_coverage"]["value"] == 0
    assert result["metrics"]["structured_fact_coverage"]["value"] == 0
    assert result["metrics"]["attention_hit_rate"]["value"] == 1
    assert result["cardContentMeasured"] is True


@pytest.mark.parametrize("source", ["message", "dependency", "risk"])
def test_qualified_context_does_not_count_as_confirmed_reason_even_with_coincident_source_text(source):
    point, graph, observed = fixture()
    graph["nodes"][0]["data"]["blockingReason"] = "审批还没回。"
    observed["briefs"][0]["brief"]["attention"]["source"] = source
    assert evaluate_checkpoint(point, graph, observed)["metrics"]["blocker_reason_coverage"]["value"] == 0


@pytest.mark.parametrize("attention,summary,label,expected", [
    ("已记录受阻，具体原因待确认", "准备活动许可材料", "", 1),
    ("", "审批通过，今天开始布场。", "", 0),
    ("", "还没有足够的内容记录，可以先查看关联原话。", "", 1),
    ("", "", "", 1),
    ("有条件需要核对", "准备活动许可材料", "关联原话", 0),
    ("预算尚有两个具体明细待核对", "准备活动许可材料", "", 0),
])
def test_generic_rate_uses_explicit_templates_not_keyword_judgement(attention, summary, label, expected):
    point, graph, observed = fixture()
    observed["cards"][0]["cardContent"].update(attention=attention, summary=summary, attentionLabel=label)
    metric = evaluate_checkpoint(point, graph, observed)["metrics"]["card_generic_attention_rate"]
    assert metric["numerator"] == expected
    assert metric["denominator"] == 1
    assert metric["direction"] == "lower"


def test_terminal_cards_are_outside_generic_attention_population():
    point, graph, observed = fixture()
    graph["nodes"][0]["data"]["progressStatus"]["value"] = "completed"
    observed["cards"][0]["cardContent"]["attention"] = "已记录受阻，具体原因待确认"
    metric = evaluate_checkpoint(point, graph, observed)["metrics"]["card_generic_attention_rate"]
    assert metric["denominator"] == 0
    assert metric["value"] is None


def test_old_observations_and_unannotated_gold_have_no_fake_perfect_card_coverage():
    point, graph, observed = fixture()
    del observed["cards"]
    result = evaluate_checkpoint(point, graph, observed)
    for name in ("card_generic_attention_rate", "card_key_fact_coverage"):
        assert result["metrics"][name]["value"] is None
    assert result["cardContentMeasured"] is False
    assert check_thresholds(result["metrics"], {"card_key_fact_coverage": {"target": 1}})["status"] == "insufficient_data"
    point, graph, observed = fixture()
    del point["gold"]["workstreams"][0]["cardFacts"]
    result = evaluate_checkpoint(point, graph, observed)
    assert result["metrics"]["card_key_fact_coverage"]["value"] is None
    assert result["metrics"]["card_generic_attention_rate"]["value"] == 0


def test_missing_prediction_remains_in_independent_card_fact_denominator():
    point, _, _ = fixture()
    result = evaluate_checkpoint(point, {"nodes": []}, {"briefs": [], "cards": []})
    assert result["metrics"]["card_key_fact_coverage"]["numerator"] == 0
    assert result["metrics"]["card_key_fact_coverage"]["denominator"] == 1
    assert result["metrics"]["card_generic_attention_rate"]["value"] is None


@pytest.mark.parametrize("text,label", [
    ("关联原话｜审批还没回。", "记录原因"),
    ("关联原话｜审批还没回。然后已经批准了。", "关联原话"),
    ("关联原话｜审批已经回了。", "关联原话"),
])
def test_card_fact_requires_complete_alias_and_correct_qualification(text, label):
    point, graph, observed = fixture()
    observed["cards"][0]["cardContent"].update(attention=text, attentionLabel=label)
    result = evaluate_checkpoint(point, graph, observed)
    assert result["metrics"]["card_key_fact_coverage"]["value"] == 0
    assert any(item["type"] == "card_fact_missing" for item in result["failures"])


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "invalid_content"])
def test_incomplete_or_ambiguous_card_observations_are_rejected(mutation):
    point, graph, observed = fixture()
    if mutation == "missing":
        observed["cards"] = []
    elif mutation == "duplicate":
        observed["cards"] *= 2
    else:
        observed["cards"][0]["cardContent"]["attention"] = None
    with pytest.raises(ValueError):
        evaluate_checkpoint(point, graph, observed)


@pytest.mark.parametrize("mutation", ["surface", "values", "labels", "duplicate"])
def test_malformed_optional_card_gold_is_rejected_at_metric_boundary(mutation):
    point, graph, observed = fixture()
    facts = point["gold"]["workstreams"][0]["cardFacts"]
    if mutation == "surface":
        facts[0]["surface"] = "raw_json"
    elif mutation == "values":
        facts[0]["values"] = []
    elif mutation == "labels":
        facts[0]["summaryLabels"] = ["讨论目标"]
    else:
        facts *= 2
    with pytest.raises(ValueError, match="cardFacts"):
        evaluate_checkpoint(point, graph, observed)


def test_new_counterexample_suite_runs_actual_projector_and_card_helper_without_rewriting_old_gold():
    root = Path(__file__).resolve().parents[1]
    dataset = load_dataset(root / "visualization_eval" / "card_content_cases.json")
    before = deepcopy(dataset)
    observations = observe_current(dataset, code_root=root)
    result = evaluate_observations(dataset, observations)
    assert dataset == before
    assert result["caseCount"] == 4
    assert result["metrics"]["card_key_fact_coverage"]["numerator"] == 4
    assert result["metrics"]["card_key_fact_coverage"]["denominator"] == 4
    assert result["metrics"]["card_generic_attention_rate"]["numerator"] == 1
    assert result["metrics"]["card_generic_attention_rate"]["denominator"] == 4
    assert result["metrics"]["blocker_reason_coverage"]["numerator"] == 0
    assert result["metrics"]["blocker_reason_coverage"]["denominator"] == 2
    cards = [item["observation"]["cards"][0] for item in observations["items"]]
    assert cards[1]["cardContent"]["attention"] == ""
    assert cards[1]["cardContent"]["summary"] == "两台测试手机被借走，暂时补不完结果。"
    assert cards[2]["cardContent"]["attention"] == ""
    assert "审批未通过" not in str(cards[2]["cardContent"])
    assert cards[3]["cardContent"]["attention"] == "已记录受阻，具体原因待确认"
    card_source = "web-src/workstream-card.js"
    assert observations["sourceHashes"][card_source] == hashlib.sha256((root / card_source).read_bytes()).hexdigest()
