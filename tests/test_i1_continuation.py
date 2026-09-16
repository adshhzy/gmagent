from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.independent_entry_i1.continuation import DiagnosticCircuit
from narrow_entry_eval import read


@pytest.mark.parametrize("reason", ["runtime_or_model_failure_requires_review", "ingest_exception_ProviderProtocolError"])
def test_semantic_failure_remains_recorded_without_stopping_other_cases(tmp_path, reason):
    circuit = DiagnosticCircuit(tmp_path / "budget.json", tmp_path, run_id="new", bundle_sha256="frozen")
    circuit.stop(reason)
    assert circuit.state["stop_reason"] is None
    assert read(circuit.ledger)["review_events"][0]["reason"] == reason
    assert circuit.state["physical_requests"] == 0


@pytest.mark.parametrize("reason", ["http402", "physical_request_cap", "absolute_post_deadline", "ingest_exception_RuntimeError"])
def test_environment_budget_transport_failures_still_stop(tmp_path, reason):
    circuit = DiagnosticCircuit(tmp_path / "budget.json", tmp_path, run_id="new", bundle_sha256="frozen")
    circuit.stop(reason)
    assert circuit.state["stop_reason"] == reason
    circuit.stop("http500")
    assert circuit.state["stop_reason"] == reason


def test_no_old_ledger_reset(tmp_path):
    ledger = tmp_path / "budget.json"
    circuit = DiagnosticCircuit(ledger, tmp_path, run_id="old", bundle_sha256="frozen")
    circuit.stop("runtime_or_model_failure_requires_review")
    with pytest.raises(ValueError, match="no_old_ledger_reuse"):
        DiagnosticCircuit(ledger, tmp_path, run_id="new", bundle_sha256="frozen")
