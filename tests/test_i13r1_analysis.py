"""Offline reporting contract; historical baselines must not become new runs."""
from pathlib import Path

import pytest

from experiments.independent_entry_i13r1.analysis import score_command


@pytest.mark.parametrize("suite", ["main19", "heldout5"])
def test_candidate_only_scoring_retains_best_and_both_previous_versions(suite):
    command = score_command({"suite": suite, "bundle": "frozen.json",
        "arms": {"I13R1_PC1": "i11"}, "output": "output"}, Path("new-report.json"))
    assert command[command.index("--reference") + 1] == "I13R1_PC1"
    assert command.count("--run") == 1
    historical = [command[index + 1] for index, arg in enumerate(command) if arg == "--historical"]
    assert any(item.startswith("V696_best_20260828=") for item in historical)
    assert any(item.startswith("V696_CAL20260912=") for item in historical)
    for label in ("saved_I12_20260917", "saved_I13_initial_20260917"):
        assert any(item.startswith(label + "=") and suite in item for item in historical)


@pytest.mark.parametrize("suite", ["batch2", "notice1"])
def test_diagnostics_cannot_be_scored_as_frozen_gold(suite):
    with pytest.raises(ValueError, match="no_frozen_golden_accuracy"):
        score_command({"suite": suite}, Path("unused.json"))
