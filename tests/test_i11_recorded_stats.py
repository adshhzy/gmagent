"""New offline report helper tests; outside the frozen paid-run harness."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from scripts import analyze_i11_recorded_stats as stats
from narrow_entry_eval import read, save, digest


def test_archived_plan_does_not_require_current_head(monkeypatch):
    monkeypatch.setattr(stats, "validate", lambda _: pytest.fail("must_not_check_live_HEAD"))
    frozen = stats.archived_plan(ROOT / "reports/INDEPENDENT_ENTRY_I11_PAIRED19_PLAN_20260916.json")
    assert len(frozen["schedule"]) == 38
    assert frozen["runtime"]["head"].startswith("0187ce1c")


def test_archived_plan_rejects_modified_manifest_even_after_outer_rehash(tmp_path):
    frozen = read(ROOT / "reports/INDEPENDENT_ENTRY_I11_PAIRED19_PLAN_20260916.json")
    frozen.pop("sha256")
    frozen["runtime"]["files"]["gmagent/engine.py"] = "wrong"
    frozen["sha256"] = digest(frozen)
    path = tmp_path / "changed.json"
    save(path, frozen)
    with pytest.raises(ValueError, match="runtime_manifest_inconsistent"):
        stats.archived_plan(path)


@pytest.mark.parametrize("tool,feedback,wanted", [
    ("emit_gm_agent_semantic_observation_v692", {"category": "message_schema_validation"}, "observer_per_message_contract_redecision"),
    ("emit_gm_agent_semantic_observation_v692", {"failure_category": "protocol_or_schema_invalid"}, "provider_protocol_schema_repair"),
    ("emit_gm_agent_action_revision_v65", {}, "action_plan_revision"),
    ("emit_gm_agent_action_arbiter_v69", {"new_kind": "unknown"}, "other_explicit_recovery_feedback"),
])
def test_recovery_categories_are_evidence_based(tool, feedback, wanted):
    import json
    record = {"request": {"tool_choice": {"function": {"name": tool}},
        "messages": [{"content": json.dumps({"structured_retry_feedback": feedback})}]}}
    assert stats.request_recovery(record)[0] == wanted
