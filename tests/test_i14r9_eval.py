"""Offline preregistration and serial campaign safety."""
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import i14r9_eval as tool


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(tool.common, "source_manifest", lambda _: {"head":"frozen", "status":""})
    monkeypatch.setattr(tool.common, "runtime_delta", lambda: {"parent_commit":tool.PARENT})
    monkeypatch.setattr(tool.common, "validate_sources", lambda _:None)
    monkeypatch.setattr(tool, "sources", lambda:{str(Path(tool.__file__).resolve()):tool.file_hash(tool.__file__)})
    path = tmp_path/"plan.json"
    return path, tool.prepare(path, tmp_path/"new-campaign")


def test_exact_128_835_population_and_immutable_inputs(prepared):
    path, p = prepared
    assert tool.validate(path) == p
    assert len(p["entries"]) == 128 and sum(n[1] for n in tool.COUNTS.values()) == 835
    assert len(p["new_ledgers"]) == 4 and p["base_tokens"] == p["base_posts"] == 0
    for entry in p["entries"]:
        effective = tool.effective(p, entry); old = tool.originals()[entry["suite"]]
        for field in ("case_ids", "bundle", "bundle_sha256", "diagnostic_cases", "configuration"):
            if field in old: assert effective[field] == old[field]


@pytest.mark.parametrize("field,value", [("maximum_campaign_tokens",4000000), ("expected_conversations",44),
    ("base_tokens",-100), ("arms",{"I14R9_PC1":"off"}), ("concurrency",2)])
def test_modified_contract_rejected(prepared, field, value):
    path, p = prepared; p[field] = value
    tool.save(path, tool.sealed({k:v for k,v in p.items() if k != "sha256"}))
    with pytest.raises(ValueError, match="contract_changed"): tool.validate(path)


def test_unknown_budget_rejected(prepared):
    path,p = prepared
    tool.save(Path(p["campaign"])/"foreign/budget.json",{})
    with pytest.raises(ValueError, match="unknown_budget"): tool.validate(path)


@pytest.mark.parametrize("code,expected", [(1,128), (20,1)])
def test_negative_models_continue_network_errors_stop(prepared, monkeypatch, code, expected):
    path,p = prepared; calls=[]
    def call(cmd, **kw):
        lock=tool.read(Path(p["campaign"])/"i14_suite.lock")
        assert kw["env"][tool.shared.SCHEDULER_TOKEN_ENV] == lock["token"]
        calls.append(cmd); return code
    monkeypatch.setattr(tool.subprocess,"call",call)
    monkeypatch.setattr(tool.runner,"verify_row",lambda *a:None)
    result=tool.run_all(SimpleNamespace(plan=path,env_file=path,paid_authorized=True))
    assert len(calls)==expected and result==(0 if code==1 else code)
    assert not (Path(p["campaign"])/"i14_suite.lock").exists()


def test_uncertain_case_never_replayed(prepared, monkeypatch):
    path,p=prepared; Path(p["entries"][0]["output"]).mkdir(parents=True)
    def missing(*a): raise ValueError("missing_receipt")
    monkeypatch.setattr(tool.runner,"verify_row",missing)
    monkeypatch.setattr(tool.subprocess,"call",lambda *a,**kw:pytest.fail("no replay"))
    with pytest.raises(ValueError,match="missing_receipt"):
        tool.run_all(SimpleNamespace(plan=path,env_file=path,paid_authorized=True))
