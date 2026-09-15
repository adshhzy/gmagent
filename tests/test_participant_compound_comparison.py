"""Extra regression corpora must not replace or quietly resize the paired matrix."""
import json
from collections import Counter

import pytest

from scripts import run_participant_quantity_scope_comparison as runner


@pytest.fixture
def root(tmp_path):
    data = tmp_path / "group_formation_eval"
    data.mkdir()
    for name in (*runner.REVIEWED_FILES, runner.SCOPE_FILE, "compound.json", "polite.json"):
        (data / name).write_text(json.dumps({"scenarios": []}), encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("live,expected", [(False, 32), (True, 26)])
def test_extra_corpora_append_without_replacing_previous_jobs(root, live, expected):
    old = runner.make_plan(root, live=live)
    new = runner.make_plan(root, live=live, extra_corpora=["compound.json", "polite.json"])
    assert new[:len(old)] == old
    assert len(new) == expected
    extra = new[len(old):]
    for name in ("compound.json", "polite.json"):
        selected = [job for job in extra if job["file"] == name]
        assert Counter((j["label"], j["protocol"]) for j in selected) == {
            (label, protocol): 1 for label in ("baseline", "current")
            for protocol in (("legacy", "typed_repair") if live else ("legacy",))}
        assert {job["repetition"] for job in selected} == {1}
    assert len({(j["suite"], j["label"], j["protocol"], j["repetition"]) for j in new}) == expected


@pytest.mark.parametrize("names", [
    ["compound.json", "compound.json"], [runner.SCOPE_FILE], [runner.REVIEWED_FILES[0]],
    ["../compound.json"], ["folder/compound.json"], ["folder\\compound.json"],
    ["D:/compound.json"], ["compound.json/../polite.json"], ["a.xml"], ["missing.json"],
])
def test_invalid_extra_paths_and_duplicates_fail_before_any_execution(root, names):
    with pytest.raises(ValueError):
        runner.make_plan(root, extra_corpora=names)
