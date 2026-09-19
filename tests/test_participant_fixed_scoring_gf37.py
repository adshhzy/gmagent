from copy import deepcopy
import json

from scripts.evaluate_participant_decision_profiles import prepare_case, score


def member_case():
    ops = [{"op": "members", "target": "human", "mode": "preserve", "value": ["黄挺"]}]
    return dict(id="score-gf37", text="别删黄挺", fixture="human", repeats=1,
        rawExpected=dict(route="related", draft=1, ask=None, ops=ops),
        oracle=dict(route="related", draft=1, ask=None, ops=[dict(ops[0], evidence="别删黄挺")]))


def test_current_id_binding_is_readonly_not_action_repair():
    case = member_case()
    item = prepare_case(case, ["A1"])
    proposal = deepcopy(case["oracle"])
    ref = next(p["ref"] for p in item["payload"]["people"] if p["name"] == "黄挺-研发")
    proposal["ops"][0]["value"] = [ref]
    original = deepcopy(proposal)
    assert score(json.dumps(proposal), item)["passed"]
    assert proposal == original
    proposal["ops"][0]["mode"] = "keep"
    result = score(json.dumps(proposal), item)
    assert not result["passed"] and result["unexpectedDestructiveMembership"]


def test_missing_and_extra_actions_never_become_correct_by_binding():
    case = member_case()
    item = prepare_case(case, ["A1"])
    missing = dict(case["oracle"], ops=[])
    assert not score(json.dumps(missing), item)["passed"]
    wrong = deepcopy(case["oracle"])
    wrong["ops"].append(dict(op="control", target=None, mode="create", value=None, evidence="别删黄挺"))
    result = score(json.dumps(wrong), item)
    assert not result["passed"] and result["unexpectedHighRiskControls"] == ["create"]


def test_scalar_member_and_unbound_identity_are_not_repaired():
    case = member_case()
    item = prepare_case(case, ["A1"])
    for value in ("黄挺", ["p999"], ["查勇"]):
        wrong = deepcopy(case["oracle"])
        wrong["ops"][0]["value"] = value
        assert not score(json.dumps(wrong), item)["passed"]


def test_role_resolution_is_not_silently_credited_as_an_explicit_alias():
    case = member_case()
    item = prepare_case(case, ["A1"])
    wrong = deepcopy(case["oracle"])
    wrong["ops"][0]["value"] = ["研发同事"]
    assert item["resolver"].resolve("研发同事", item["context"])
    assert not score(json.dumps(wrong), item)["passed"]


def test_existing_destructive_gold_does_not_hide_wrong_roles_or_extra_deletion():
    case = member_case()
    case["text"] = "黄挺换成何嘉"
    case["rawExpected"]["ops"][0].update(mode="replace", value=["黄挺", "何嘉"])
    case["oracle"]["ops"][0].update(mode="replace", value=["黄挺", "何嘉"], evidence=case["text"])
    item = prepare_case(case, ["A1"])
    wrong = deepcopy(case["oracle"])
    wrong["ops"][0]["value"].reverse()
    result = score(json.dumps(wrong), item)
    assert not result["passed"] and result["unexpectedDestructiveMembership"]
    wrong = deepcopy(case["oracle"])
    wrong["ops"].append(dict(op="members", target="human", mode="remove", value=["查勇"], evidence=case["text"]))
    result = score(json.dumps(wrong), item)
    assert not result["passed"] and result["unexpectedDestructiveMembership"]
