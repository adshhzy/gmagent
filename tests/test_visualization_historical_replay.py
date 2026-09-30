from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from scripts import prepare_historical_visualization_replay as exporter
from gmagent.visualization.preview import ReadOnlyVisualizationStore


def source_fixture(tmp_path):
    scenario = {"id": "synthetic_hc_fixture", "title": "Synthetic fixture", "realism_profile": {"authorship": "synthetic_composite"},
                "group_members": [{"id": "a", "displayName": "A"}], "messages": [
                    {"id": f"m{n}", "author": "A", "text": f"Message {n}", "timestamp": f"2026-09-11T09:0{n}:00+08:00"}
                    for n in range(1, 5)]}
    database = tmp_path / "source.db"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE group_state(group_key TEXT,metadata_json TEXT,snapshot_json TEXT,model TEXT)")
        db.execute("CREATE TABLE idempotency(message_id TEXT,group_key TEXT,response_json TEXT)")
        for n in range(1, 5):
            snapshot = {"schemaVersion": "1.0", "messages": scenario["messages"][:n], "tasks": [] if n == 1 else [
                {"id": "task-1", "title": "Plan venue", "status": "active", "owner": "A", "evidence_message_ids": ["m2"],
                 "objective": "Confirmed" if n == 4 else "Discuss", "history": []}],
                "llmCalls": [{"message_id": f"m{i}", "provider": "deepseek", "model": "fixture", "callFailed": False} for i in range(1, n + 1)],
                "modelConfig": {"api_key": "never-export-this-secret"}}
            receipt = {"group": {"groupKey": "g"}, "analysis": {"message": scenario["messages"][n - 1], "snapshot": deepcopy(snapshot)},
                       "processingBatch": {"batchSize": 4, "batchIndex": n - 1}}
            db.execute("INSERT INTO idempotency VALUES(?,?,?)", (f"m{n}", "g", json.dumps(receipt)))
        db.execute("INSERT INTO group_state VALUES(?,?,?,?)", ("g", json.dumps({"syntheticComposite": True, "presetId": scenario["id"]}), json.dumps(snapshot), "deepseek:fixture"))
    return database, scenario


def change_receipt(database, transform, message_id="m2"):
    with sqlite3.connect(database) as db:
        raw = db.execute("SELECT response_json FROM idempotency WHERE message_id=?", (message_id,)).fetchone()[0]
        receipt = json.loads(raw)
        transform(receipt)
        db.execute("UPDATE idempotency SET response_json=? WHERE message_id=?", (json.dumps(receipt), message_id))


def test_historical_export_uses_saved_prefixes_and_preserves_source(tmp_path, monkeypatch):
    database, scenario = source_fixture(tmp_path)
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    case, meta, _ = exporter.read_archive(database, "g", scenario)
    assert [len(f["snapshot"]["messages"]) for f in case["frames"]] == [1, 2, 3, 4]
    assert [len(f["archive"]["sourceRecordChanges"]) for f in case["frames"]] == [0, 1, 0, 1]
    assert meta["newModelCalls"] == meta["dispatchedTasks"] == 0
    assert meta["containsBatchContext"] is True
    assert "modelConfig" not in case["frames"][0]["snapshot"]
    monkeypatch.setattr(exporter, "ROOT", tmp_path)
    scenario_path = tmp_path / "scenario.json"
    scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
    output = tmp_path / "outputs/visualization_replay/test"
    report = exporter.prepare(database, "g", scenario_path, output)
    assert report["frames"] == 4
    assert report["frameChecks"][-1]["visibleMessages"] == 4
    store = ReadOnlyVisualizationStore(output / "recording.db")
    assert len(store.list_groups()) == 4
    archive = store.load_group("replay_synthetic_hc_fixture_historical_002")
    assert archive["metadata"]["replay"]["recordingKind"] == "historical_receipts"
    assert archive["metadata"]["replay"]["archive"]["prefixVerified"] is True
    assert "never-export-this-secret" not in (output / "recording.db").read_bytes().decode("utf-8", errors="ignore")
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    with pytest.raises(ValueError, match="NEW directory"):
        exporter.prepare(database, "g", scenario_path, output)


@pytest.mark.parametrize("corruption", ["missing", "duplicate", "future", "text", "group", "mock", "provenance"])
def test_incomplete_or_unverifiable_history_is_rejected(tmp_path, corruption):
    database, scenario = source_fixture(tmp_path)
    if corruption in {"missing", "duplicate"}:
        with sqlite3.connect(database) as db:
            if corruption == "missing":
                db.execute("DELETE FROM idempotency WHERE message_id='m2'")
            else:
                db.execute("INSERT INTO idempotency SELECT * FROM idempotency WHERE message_id='m2'")
    elif corruption == "future":
        change_receipt(database, lambda r: r["analysis"]["snapshot"]["messages"].append(scenario["messages"][2]))
    elif corruption == "text":
        change_receipt(database, lambda r: r["analysis"]["snapshot"]["messages"][0].update(text="changed"))
    elif corruption == "group":
        change_receipt(database, lambda r: r["group"].update(groupKey="other"))
    elif corruption == "mock":
        change_receipt(database, lambda r: r["analysis"]["snapshot"]["llmCalls"][-1].update(provider="mock"))
    else:
        scenario["realism_profile"]["authorship"] = "human"
    with pytest.raises(ValueError):
        exporter.read_archive(database, "g", scenario)


def test_revision_only_changes_do_not_masquerade_as_content_changes():
    old = {"tasks": [{"id": "t", "title": "T", "revision": 1}]}
    assert exporter.task_changes(old, {"tasks": [{"id": "t", "title": "T", "revision": 2}]}) == []


def gateway_clarification(receipt):
    analysis = receipt["analysis"]
    mid = analysis["message"]["id"]
    analysis["snapshot"]["llmCalls"] = [c for c in analysis["snapshot"]["llmCalls"] if c["message_id"] != mid]
    analysis.update(analyzed=True, routing={"route": "special_scenario_status_collection", "reasonCodes": ["scenario_parameters_missing"]},
                    specialScenarioOutcome="needs_clarification",
                    decision={"message_id": mid, "source": "special_scenario_gateway", "action": "ask_clarification", "state_effect": "none"},
                    specialScenario={"originGroupKey": "g", "scenarioType": "report.weekly_project_status", "phase": "trigger_clarification",
                                     "status": "needs_input", "attributes": {"missingFields": ["project"]}})


def test_gateway_clarification_preserves_frame_without_claiming_model_success(tmp_path):
    database, scenario = source_fixture(tmp_path)
    change_receipt(database, gateway_clarification, "m3")
    case, meta, _ = exporter.read_archive(database, "g", scenario)
    frame = case["frames"][2]
    assert frame["archive"]["processingKind"] == "special_scenario_clarification"
    assert frame["archive"]["sourceRecordChanges"] == []
    assert frame["physicalCalls"] is frame["latencyMs"] is None
    assert meta["liveModel"] is True
    assert len(frame["snapshot"]["messages"]) == 3


@pytest.mark.parametrize("corruption", ["no_metadata", "wrong_message", "wrong_group", "changed_task", "mock"])
def test_gateway_exception_cannot_hide_missing_or_mock_processing(tmp_path, corruption):
    database, scenario = source_fixture(tmp_path)
    def corrupt(receipt):
        gateway_clarification(receipt)
        analysis = receipt["analysis"]
        if corruption == "no_metadata":
            analysis.pop("specialScenario")
        elif corruption == "wrong_message":
            analysis["decision"]["message_id"] = "m4"
        elif corruption == "wrong_group":
            analysis["specialScenario"]["originGroupKey"] = "other"
        elif corruption == "changed_task":
            analysis["snapshot"]["tasks"][0]["objective"] = "Unexpected change"
        else:
            analysis["snapshot"]["llmCalls"].append({"message_id": "m3", "provider": "mock"})
    change_receipt(database, corrupt, "m3")
    with pytest.raises(ValueError):
        exporter.read_archive(database, "g", scenario)


def collection_fixture(tmp_path, monkeypatch):
    database, scenario = source_fixture(tmp_path)
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO group_state SELECT 'g2',metadata_json,snapshot_json,'second-model' FROM group_state WHERE group_key='g'")
        for mid, raw in db.execute("SELECT message_id,response_json FROM idempotency WHERE group_key='g'").fetchall():
            receipt = json.loads(raw)
            receipt["group"]["groupKey"] = "g2"
            db.execute("INSERT INTO idempotency VALUES(?,?,?)", (mid, "g2", json.dumps(receipt)))
    monkeypatch.setattr(exporter, "ROOT", tmp_path)
    (tmp_path / "presets").mkdir()
    (tmp_path / "presets/fixture.json").write_text(json.dumps(scenario), encoding="utf-8")
    manifest = {"id": "test", "schemaVersion": "1.0", "cases": [
        {"id": name, "title": name, "groupKey": group, "scenario": "presets/fixture.json"}
        for name, group in (("first", "g"), ("second", "g2"))]}
    path = tmp_path / "collection.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return database, manifest, path, tmp_path / "outputs/visualization_replay/collection"


def test_collection_keeps_case_identity_provenance_and_all_prefixes_separate(tmp_path, monkeypatch):
    database, _, path, output = collection_fixture(tmp_path, monkeypatch)
    before = database.read_bytes()
    report = exporter.prepare_collection(database, path, output)
    assert report["frames"] == 8
    assert len(report["cases"]) == 2
    assert report["newModelCalls"] == report["dispatchedTasks"] == 0
    store = ReadOnlyVisualizationStore(output / "recording.db")
    assert len(store.list_groups()) == 8
    for case_id, group, model in (("first", "g", "deepseek:fixture"), ("second", "g2", "second-model")):
        for turn in range(1, 5):
            saved = store.load_group(f"replay_{case_id}_{turn:03d}")
            replay = saved["metadata"]["replay"]
            assert (replay["caseId"], replay["sourceGroupKey"], replay["model"], replay["turn"]) == (case_id, group, model, turn)
    assert database.read_bytes() == before
    with pytest.raises(ValueError, match="NEW directory"):
        exporter.prepare_collection(database, path, output)


@pytest.mark.parametrize("corruption", ["duplicate_id", "duplicate_group", "bad_hash", "missing_group"])
def test_collection_validates_every_case_before_creating_output(tmp_path, monkeypatch, corruption):
    database, manifest, path, output = collection_fixture(tmp_path, monkeypatch)
    second = manifest["cases"][1]
    if corruption == "duplicate_id":
        second["id"] = "first"
    elif corruption == "duplicate_group":
        second["groupKey"] = "g"
    elif corruption == "bad_hash":
        second["expectedFinalSnapshotSha256"] = "wrong"
    else:
        second["groupKey"] = "missing"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError):
        exporter.prepare_collection(database, path, output)
    assert not output.exists()
