"""Offline integrity checks for diagnostic ablations; never call a provider."""
from collections import Counter
from copy import deepcopy
import itertools
from pathlib import Path
import sys

import httpx
import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import prompt_isolation_variants as variants_module  # noqa: E402
import run_prompt_isolation as runner  # noqa: E402


@pytest.fixture(autouse=True)
def prohibit_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline prompt-isolation tests must never send HTTP requests")

    monkeypatch.setattr(httpx.Client, "send", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)


@pytest.fixture
def captured(monkeypatch):
    legacy = "你只观察事实。\n保留原始责任和工作变化的定义。\n规则最后一行。"
    regular = {
        "type": "object", "additionalProperties": False,
        "properties": {"message_index": {"type": "integer"},
                       "requested_service": {"enum": ["none", "information", "work_change"]}},
        "required": ["message_index", "requested_service"],
    }
    native = {
        "type": "object", "additionalProperties": False,
        "properties": {"message_index": {"type": "integer"},
                       "new_one_shot": {"type": "object", "properties": {
                           "agent_ref": {"enum": ["agent_writer"]}}}},
        "required": ["message_index", "new_one_shot"],
    }
    schema = {
        "type": "object", "additionalProperties": False,
        "properties": {"message_results": {"type": "array", "minItems": 1,
                                             "items": {"anyOf": [regular, native]}}},
        "required": ["message_results"],
    }
    n1 = {
        "model": "deepseek-v4-flash", "temperature": 0,
        "thinking": {"type": "disabled"}, "max_tokens": 2048, "stream": False,
        "messages": [
            {"role": "system", "content": variants_module.instructions(legacy)},
            {"role": "user", "content": '{"group_directory":[{"id":"agent_writer"}]}'},
            {"role": "user", "content": '{"state":{"task_id":"t1"},"input":"稍后确认"}'},
        ],
        "tools": [{"type": "function", "function": {
            "name": "observer_n1", "description": "New branch and regular observations.",
            "strict": True, "parameters": schema}}],
        "tool_choice": {"type": "function", "function": {"name": "observer_n1"}},
    }
    old = deepcopy(n1)
    old["messages"][0]["content"] = legacy
    old["tools"][0]["function"].update(name="observer_legacy", description="Original observations.")
    old["tools"][0]["function"]["parameters"]["properties"]["message_results"]["items"] = deepcopy(regular)
    old["tool_choice"]["function"]["name"] = "observer_legacy"
    # Old captured state may differ. It must not leak into any fixed N1 input.
    old["messages"][-1]["content"] = '{"state":{"task_id":"different"}}'
    records = {"N1": {"request": n1}, "OFF": {"request": old}}
    provenance = {"sequence": 17, "message_id": "m3", "file_sha256": "test-fixture"}
    monkeypatch.setattr(variants_module, "source_request", lambda arm, case_id, turn: (records[arm], deepcopy(provenance)))
    return {"legacy": legacy, "regular": regular, "native": native,
            "records": records, "provenance": provenance}


def partition(body):
    """Partition every request field into the three treatments and fixed data."""
    fixed = deepcopy(body)
    prompt = fixed["messages"][0].pop("content")
    tools = fixed.pop("tools")
    schema = tools[0]["function"].pop("parameters")
    declaration = {"tools": tools, "tool_choice": fixed.pop("tool_choice")}
    return {"prompt": prompt, "schema": schema, "tool": declaration, "fixed": fixed}


def test_all_variants_preserve_dynamic_input_and_generation_controls(captured):
    before = deepcopy(captured["records"])
    variants, provenance = variants_module.build_variants("fixture", 3)
    expected = partition(captured["records"]["N1"]["request"])["fixed"]
    assert len(variants) == 12
    assert provenance == captured["provenance"]
    for body in variants.values():
        assert partition(body)["fixed"] == expected
        assert body["model"] == "deepseek-v4-flash"
        assert body["temperature"] == 0
        assert body["thinking"] == {"type": "disabled"}
        assert body["max_tokens"] == 2048
    assert captured["records"] == before, "Variant construction must not mutate captured evidence"


@pytest.mark.parametrize("axis", ["prompt", "schema", "tool"])
def test_each_factorial_edge_changes_exactly_one_factor(captured, axis):
    variants, _ = variants_module.build_variants("fixture", 3)
    labels = list(itertools.product(("old", "full"), ("regular", "union"), ("old", "new")))
    index = ("prompt", "schema", "tool").index(axis)
    checked = 0
    for left, right in itertools.combinations(labels, 2):
        if [i for i in range(3) if left[i] != right[i]] != [index]:
            continue
        a, b = partition(variants["_".join(left)]), partition(variants["_".join(right)])
        assert {key for key in a if a[key] != b[key]} == {axis}
        checked += 1
    assert checked == 4


def test_regular_child_and_native_branch_remain_unchanged(captured):
    variants, _ = variants_module.build_variants("fixture", 3)
    for name, body in variants.items():
        item = body["tools"][0]["function"]["parameters"]["properties"]["message_results"]["items"]
        if "_regular_" in name:
            assert item == captured["regular"]
        else:
            assert item == {"anyOf": [captured["regular"], captured["native"]]}


def test_production_variant_matches_captured_request_exactly(captured):
    variants, _ = variants_module.build_variants("fixture", 3)
    assert variants["full_union_new"] == captured["records"]["N1"]["request"]


@pytest.mark.parametrize("variant", ["legacy_first", "appendix", "reference"])
def test_append_variants_keep_exact_legacy_prefix(captured, variant):
    variants, _ = variants_module.build_variants("fixture", 3)
    content = variants[variant]["messages"][0]["content"]
    assert content.startswith(captured["legacy"] + "\n\n")
    assert content.count(captured["legacy"]) == 1
    for field in ("tools", "tool_choice"):
        assert variants[variant][field] == variants["full_union_new"][field]


def test_variants_have_independent_mutable_trees(captured):
    variants, _ = variants_module.build_variants("fixture", 3)
    unchanged = deepcopy(variants["full_union_new"])
    variants["appendix"]["messages"][-1]["content"] = "mutated"
    variants["appendix"]["tools"][0]["function"]["parameters"]["required"].append("mutated")
    assert variants["full_union_new"] == unchanged
    assert captured["records"]["N1"]["request"] == unchanged


def test_no_agent_bypass_is_rejected_not_treated_as_prompt_experiment(captured):
    captured["records"]["N1"]["request"]["messages"][0]["content"] = captured["legacy"]
    with pytest.raises(ValueError, match="input_bypasses_n1_prompt_not_an_ablation_target"):
        variants_module.build_variants("no_agents", 1)


def test_unrecognized_wrapper_change_is_rejected(captured):
    captured["records"]["N1"]["request"]["messages"][0]["content"] += "unregistered change"
    with pytest.raises(AssertionError):
        variants_module.build_variants("fixture", 3)


@pytest.mark.parametrize("phase,repeats,variants_per_input", [("factorial", 3, 11), ("generalization", 2, 3)])
def test_offline_plan_is_frozen_balanced_and_exclusive(captured, monkeypatch, tmp_path, phase, repeats, variants_per_input):
    monkeypatch.setattr(runner, "source_manifest", lambda root: {"head": "fixture", "code_sha256": "fixed"})
    selection = None
    if phase == "generalization":
        selection = tmp_path / "selection.json"
        runner.save(selection, [{"id": "a", "case_id": "first", "turn": 1},
                                {"id": "b", "case_id": "second", "turn": 2}], exclusive=True)
    path = tmp_path / "plan.json"
    runner.prepare(path, selection)
    plan = runner.read(path)
    assert plan["phase"] == phase
    assert plan["sha256"] == runner.digest({k: v for k, v in plan.items() if k != "sha256"})
    expected_posts = len(plan["experiments"]) * repeats * variants_per_input
    assert plan["maximum_posts"] == len(plan["execution_order"]) == expected_posts
    assert plan["not_a_conversation_score"] is True
    counts = Counter((row["experiment"], row["variant"]) for row in plan["execution_order"])
    assert set(counts.values()) == {repeats}
    for experiment in plan["experiments"]:
        assert len(experiment["variants"]) == variants_per_input
        for body in experiment["variants"].values():
            assert experiment["common_dynamic_payload_sha256"] == runner.digest(body["messages"][1:])
    with pytest.raises(FileExistsError):
        runner.prepare(path, selection)
