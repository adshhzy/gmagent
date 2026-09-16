"""The snapshot adapter changes reporting only, not historical business code."""
import json
from pathlib import Path
import sys

import pytest

from scripts.run_participant_reviewed_snapshot import (
    DIAGNOSTIC_FILE, DIAGNOSTIC_MODULE, HARNESS_FILES,
    business_hashes, inject_diagnostics, select_operation_cases, validate_paths, write_new_report,
)


@pytest.fixture
def layout(tmp_path):
    harness = tmp_path / "delivery"
    snapshot = harness / ".tmp" / "history"
    for root in (harness, snapshot):
        for relative in (*HARNESS_FILES, "gmagent/__init__.py"):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# synthetic fixture\n", encoding="utf-8")
    diagnostic = harness / DIAGNOSTIC_FILE
    diagnostic.parent.mkdir(parents=True, exist_ok=True)
    diagnostic.write_text("def summarize_decisions(rows, scenarios):\n    return {'unknown': len(rows)}\n", encoding="utf-8")
    cases = harness / "group_formation_eval/reviewed.json"
    cases.parent.mkdir()
    cases.write_text("{}", encoding="utf-8")
    return snapshot, harness, cases, harness / "reports/new.json"


def test_validates_exact_harness_without_writing_business(layout):
    snapshot, harness, cases, output = layout
    before = business_hashes(snapshot)
    result = validate_paths(snapshot, harness, cases, output)
    assert result[:4] == layout
    assert set(result[4]) == {*HARNESS_FILES, DIAGNOSTIC_FILE}
    assert business_hashes(snapshot) == before
    assert not output.exists()


@pytest.mark.parametrize("target", ["snapshot", "cases", "output"])
def test_rejects_paths_outside_delivery_scope(layout, tmp_path, target):
    args = list(layout)
    args[{"snapshot": 0, "cases": 2, "output": 3}[target]] = tmp_path / "elsewhere.json"
    with pytest.raises(ValueError):
        validate_paths(*args)


def test_rejects_modified_copied_scoring_harness(layout):
    (layout[0] / HARNESS_FILES[0]).write_text("# changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="exact shared harness"):
        validate_paths(*layout)


def test_never_overwrites_historical_report_even_after_path_check(layout):
    validate_paths(*layout)
    write_new_report(layout[3], {"original": True})
    with pytest.raises(FileExistsError):
        write_new_report(layout[3], {"original": False})
    with pytest.raises(ValueError, match="overwrite"):
        validate_paths(*layout)
    assert json.loads(layout[3].read_text()) == {"original": True}


def test_shared_diagnostics_injection_does_not_create_legacy_business_file(layout, monkeypatch):
    snapshot, harness, _, _ = layout
    before = business_hashes(snapshot)
    monkeypatch.delitem(sys.modules, DIAGNOSTIC_MODULE, raising=False)
    module = inject_diagnostics(harness)
    monkeypatch.setitem(sys.modules, DIAGNOSTIC_MODULE, module)
    assert module.summarize_decisions([{}], []) == {"unknown": 1}
    assert not (snapshot / DIAGNOSTIC_FILE).exists()
    assert business_hashes(snapshot) == before


def test_parser_has_no_real_recommender_or_im_switch():
    from scripts.run_participant_reviewed_snapshot import main
    with pytest.raises(SystemExit) as error:
        main(["--real-recommender"])
    assert error.value.code == 2


def test_live_operations_exclude_and_account_compiler_only_cases_without_mutating_input():
    cases = [{"id": "language"}, {"id": "bad_injected_output", "compilerOnly": True}]
    assert select_operation_cases(cases, live=True) == ([cases[0]], ["bad_injected_output"])
    assert select_operation_cases(cases, live=False) == (cases, [])
    assert len(cases) == 2


def test_no_language_sample_is_not_vacuously_passed():
    with pytest.raises(ValueError, match="no selected"):
        select_operation_cases([{"id": "bad", "compilerOnly": True}], live=True)
