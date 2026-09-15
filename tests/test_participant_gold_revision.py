"""Reviewed oracles stay traceable; wrong model fixtures are never repaired live."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path

import pytest

from scripts.participant_gold_revision import gold_fields, load_gold_dataset, verify_base_bytes
from scripts.evaluate_participant_conversations import load_scenarios
from scripts.evaluate_participant_operations import fixture_context, load_cases
from gmagent.group_formation.participant_operations import compile_operations, parse_operation_result

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "group_formation_eval"
REVISIONS = sorted(DATA.glob("*_20260915_reviewed_v1.json"))


@pytest.mark.parametrize("path", REVISIONS, ids=lambda p: p.stem)
def test_review_keeps_source_text_initial_state_order_and_original_bytes(path):
    review = json.loads(path.read_text(encoding="utf-8"))
    base = path.parent / review["baseFile"]
    original_bytes = base.read_bytes()
    original = json.loads(original_bytes)
    revised = load_gold_dataset(path)
    hashes = verify_base_bytes(original_bytes, review)
    assert revised["datasetVersion"] != original["datasetVersion"]
    assert revised["goldRevision"]["baseSha256"] == hashlib.sha256(original_bytes).hexdigest()
    assert revised["goldRevision"]["expectedBaseSha256"] == review["baseSha256"]
    assert revised["goldRevision"]["expectedBaseLfSha256"] == review.get("baseLfSha256")
    assert revised["goldRevision"]["baseHashMatch"] == hashes["baseHashMatch"]
    collection = "scenarios" if "scenarios" in original else "cases"
    assert [s["id"] for s in original[collection]] == [s["id"] for s in revised[collection]]
    corrected = {(c["id"], c.get("turn")) for c in review.get("fixtureCorrections", [])}
    for old, new in zip(original[collection], revised[collection]):
        if collection == "scenarios":
            assert {k: v for k, v in old.items() if k != "turns"} == {k: v for k, v in new.items() if k != "turns"}
            assert len(old["turns"]) == len(new["turns"])
            pairs = [(i, a, b) for i, (a, b) in enumerate(zip(old["turns"], new["turns"]), 1)]
        else:
            pairs = [(None, old, new)]
        for turn, before, after in pairs:
            excluded = set(gold_fields(before)) | set(gold_fields(after))
            if (old["id"], turn) in corrected:
                excluded.add("offlineOutput")
            assert {k: v for k, v in before.items() if k not in excluded} == {
                k: v for k, v in after.items() if k not in excluded}
    loader = load_scenarios if collection == "scenarios" else load_cases
    payload, selected = loader(path)
    assert payload == revised and selected == revised[collection]
    assert base.read_bytes() == original_bytes


def revision_copy(tmp_path):
    path = next(p for p in REVISIONS if "conversations_core_" in p.name)
    review = json.loads(path.read_text(encoding="utf-8"))
    (tmp_path / review["baseFile"]).write_bytes((path.parent / review["baseFile"]).read_bytes())
    target = tmp_path / "review.json"
    return target, review


@pytest.mark.parametrize("pinned_eol,checkout_eol", [(b"\n", b"\r\n"), (b"\r\n", b"\n")])
def test_review_accepts_only_explicit_lf_equivalent_checkout(tmp_path, pinned_eol, checkout_eol):
    target, review = revision_copy(tmp_path)
    base = tmp_path / review["baseFile"]
    lf = base.read_bytes().replace(b"\r\n", b"\n")
    original = lf.replace(b"\n", pinned_eol)
    current = lf.replace(b"\n", checkout_eol)
    review["baseSha256"] = hashlib.sha256(original).hexdigest()
    review["baseLfSha256"] = hashlib.sha256(lf).hexdigest()
    base.write_bytes(current)
    target.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
    loaded = load_gold_dataset(target)
    assert loaded["goldRevision"]["baseHashMatch"] == "crlf_to_lf"
    assert loaded["goldRevision"]["baseSha256"] == hashlib.sha256(current).hexdigest()
    assert loaded["goldRevision"]["expectedBaseSha256"] == hashlib.sha256(original).hexdigest()
    assert loaded["goldRevision"]["expectedBaseLfSha256"] == hashlib.sha256(lf).hexdigest()
    assert base.read_bytes() == current
    review.pop("baseLfSha256")
    target.write_text(json.dumps(review), encoding="utf-8")
    with pytest.raises(ValueError, match="base hash changed"):
        load_gold_dataset(target)
    review["baseSha256"] = hashlib.sha256(current).hexdigest()
    target.write_text(json.dumps(review), encoding="utf-8")
    assert load_gold_dataset(target)["goldRevision"]["baseHashMatch"] == "raw"


@pytest.mark.parametrize("mutation", [
    lambda data: data + b" ",
    lambda data: b"\xef\xbb\xbf" + data,
    lambda data: data.replace(b"\n", b"\r", 1),
    lambda data: data.replace(b"development", b"production", 1),
])
def test_lf_pin_does_not_hide_non_eol_content_changes(tmp_path, mutation):
    target, review = revision_copy(tmp_path)
    base = tmp_path / review["baseFile"]
    original = base.read_bytes()
    review["baseSha256"] = hashlib.sha256(original).hexdigest()
    review["baseLfSha256"] = hashlib.sha256(original.replace(b"\r\n", b"\n")).hexdigest()
    base.write_bytes(mutation(original))
    target.write_text(json.dumps(review), encoding="utf-8")
    with pytest.raises(ValueError, match="LF hash changed"):
        load_gold_dataset(target)


@pytest.mark.parametrize("lf_pin", [None, "", "invalid", "0" * 64, 12])
def test_supplied_lf_pin_must_validate_even_when_raw_pin_matches(tmp_path, lf_pin):
    target, review = revision_copy(tmp_path)
    original = (tmp_path / review["baseFile"]).read_bytes()
    review["baseSha256"] = hashlib.sha256(original).hexdigest()
    review["baseLfSha256"] = lf_pin
    target.write_text(json.dumps(review), encoding="utf-8")
    with pytest.raises(ValueError):
        load_gold_dataset(target)


def test_lf_pin_does_not_replace_required_original_hash(tmp_path):
    target, review = revision_copy(tmp_path)
    review.pop("baseSha256")
    target.write_text(json.dumps(review), encoding="utf-8")
    with pytest.raises(ValueError, match="original byte hash"):
        load_gold_dataset(target)


def test_batch_review_accepts_eol_checkout_but_keeps_exact_in_run_bytes(tmp_path, monkeypatch):
    import asyncio
    from scripts import evaluate_participant_gold_review as cli
    data = tmp_path / "group_formation_eval"
    data.mkdir()
    _, review = revision_copy(data)
    base = data / review["baseFile"]
    lf = base.read_bytes().replace(b"\r\n", b"\n")
    review["baseSha256"] = hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest()
    review["baseLfSha256"] = hashlib.sha256(lf).hexdigest()
    base.write_bytes(lf)
    overlay = data / "test_20260915_reviewed_v1.json"
    overlay.write_text(json.dumps(review), encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    async def evaluate(path):
        return {"passed": True, "experiment": {"sourceUnchangedAtEnd": True}}, [{"id": "same", "passed": True}]
    monkeypatch.setattr(cli, "evaluate", evaluate)
    report = asyncio.run(cli.run())
    assert report["reviewedAllSuitesPassed"]
    suite = report["suites"][0]
    assert suite["sourceSha256"] != suite["baseSha256"]
    assert suite["sourceSha256"] == suite["baseLfSha256"]
    assert base.read_bytes() == lf


@pytest.mark.parametrize("mutation", [
    lambda r: r.update(baseSha256="invalid"),
    lambda r: r.update(baseFile="../escape.json"),
    lambda r: r.update(baseFile="C:\\escape.json"),
    lambda r: r["review"].update(status="draft"),
    lambda r: r["changes"][0].update(id="nonexistent"),
    lambda r: r["changes"][0].update(turn=True),
    lambda r: r["changes"][0]["before"].update(expectedReaction="stale"),
    lambda r: r["changes"][0]["after"].update(text="make it easier"),
    lambda r: r["changes"][0]["after"].update(draftOverrides={"maxAgents": 8}),
    lambda r: r["changes"].append(deepcopy(r["changes"][0])),
    lambda r: r["fixtureCorrections"][0].update(negativeTest=""),
    lambda r: r["fixtureCorrections"][0].update(before={}),
])
def test_unreviewed_stale_or_out_of_scope_revision_is_rejected(tmp_path, mutation):
    target, review = revision_copy(tmp_path)
    mutation(review)
    target.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError):
        load_gold_dataset(target)


def original_fixtures():
    result = []
    for path in REVISIONS:
        review = json.loads(path.read_text(encoding="utf-8"))
        original = json.loads((path.parent / review["baseFile"]).read_text(encoding="utf-8"))
        for correction in review.get("fixtureCorrections", []):
            collection = "scenarios" if "scenarios" in original else "cases"
            scenario = next(s for s in original[collection] if s["id"] == correction["id"])
            turn = scenario["turns"][correction["turn"] - 1] if collection == "scenarios" else scenario
            result.append(pytest.param(scenario, turn, correction, id=f'{scenario["id"]}:{correction.get("turn", 1)}'))
    return result


@pytest.mark.parametrize("scenario,turn,correction", original_fixtures())
def test_original_corrected_fixture_never_gets_backend_semantic_repair(scenario, turn, correction):
    # Compiler boundary test, not a pretend gold-reset continuous dialogue.
    context, drafts, resolver = fixture_context({**scenario, "text": turn["text"]})
    original = deepcopy(correction["before"])
    snapshot = deepcopy(original)
    parsed = parse_operation_result(json.dumps(original, ensure_ascii=False))
    parsed_snapshot = parsed.model_dump()
    draft_snapshot = [d.model_dump() for d in drafts]
    edit, _ = compile_operations(parsed, replace(context, text=turn["text"]), drafts, resolver)
    assert original == snapshot and parsed.model_dump() == parsed_snapshot
    assert [d.model_dump() for d in drafts] == draft_snapshot
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedRoute"] == parsed.route
    assert audit["proposedOperations"] == parsed_snapshot["ops"]
    if original.get("route") == "unrelated":
        assert edit.action == "ignore" and edit.target_agents is None
    elif original.get("route") == "ambiguous":
        assert edit.action == "clarify" and not edit.add_references
    elif any(op.get("target") == "purpose" for op in original.get("ops", [])):
        value = next(op["value"] for op in original["ops"] if op.get("target") == "purpose")
        assert edit.action == "clarify" or edit.purpose == value
    elif scenario["id"] == "core_06_exact_then_ceiling":
        assert edit.target_agents is None  # raising cap does not invent exact4
    else:
        assert edit.action == "clarify" and not edit.semantic_operations
    if edit.action == "clarify":
        assert audit["effectiveOperations"] == []


def test_frozen_defaults_and_failure_baseline_are_not_silently_rebased():
    from scripts.evaluate_participant_conversations import DEFAULT_CASES
    from scripts.check_group_formation_regressions import BASELINE, verify_corpus
    assert DEFAULT_CASES.name == "conversations_core_v1.json"
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    for suite in baseline["suites"]:
        verify_corpus(DATA / suite["file"], suite["sha256"])
    assert len(REVISIONS) >= 10


def test_review_cli_clean_gate_and_historical_output_protection(tmp_path, monkeypatch, capsys):
    from scripts import evaluate_participant_gold_review as cli
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    async def result():
        return dict(reviewedSuiteCount=1, goldChanges=1, fixtureCorrections=0,
                    allFrozenSourcesUnchanged=True, reviewedAllSuitesPassed=False)
    monkeypatch.setattr(cli, "run", result)
    output = tmp_path / "reports" / "audit.json"
    assert cli.main(["--output", str(output), "--require-clean"]) == 1
    original = output.read_bytes()
    with pytest.raises(SystemExit):
        cli.main(["--output", str(output)])
    assert output.read_bytes() == original
    with pytest.raises(SystemExit):
        cli.main(["--output", str(tmp_path / "group_formation_eval" / "gold.json")])


@pytest.mark.parametrize("changed", ["source", "unknown_source", "revision", "base", "engine"])
def test_clean_review_requires_frozen_inputs_and_observed_stable_execution(changed):
    from scripts.evaluate_participant_gold_review import review_is_clean
    suite = dict(revisionUnchanged=True, frozenSourceUnchanged=True,
                 old=dict(sourceUnchanged=True),
                 reviewed=dict(sourceUnchanged=True, enginePassed=True, failed=[], skipped=[]))
    assert review_is_clean([suite])
    if changed == "source":
        suite["old"]["sourceUnchanged"] = False
    elif changed == "unknown_source":
        suite["reviewed"]["sourceUnchanged"] = None
    elif changed == "revision":
        suite["revisionUnchanged"] = False
    elif changed == "base":
        suite["frozenSourceUnchanged"] = False
    else:
        suite["reviewed"]["enginePassed"] = False
    assert not review_is_clean([suite])
    assert not review_is_clean([])
