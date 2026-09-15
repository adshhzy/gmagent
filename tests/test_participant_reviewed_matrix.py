"""Comparison scheduling and Git export identity do not relax product golds."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from scripts.run_participant_reviewed_matrix import PRIMARY, VERSIONS, make_plan, verify_export, write_new


@pytest.fixture
def corpus_root(tmp_path):
    data = tmp_path / "group_formation_eval"
    data.mkdir()
    names = [*PRIMARY.values(),
        "conversations_assignment_policy_20260912_20260915_reviewed_v1.json",
        "conversations_boundaries_20260915_reviewed_v1.json",
        "conversations_consistency_20260915_reviewed_v1.json",
        "conversations_format_recovery_20260912_20260915_reviewed_v1.json",
        "conversations_holdout_20260915_reviewed_v1.json",
        "conversations_proposal_execution_20260914_20260915_reviewed_v1.json",
        "conversations_regressions_20260911_20260915_reviewed_v1.json",
        "conversations_semantic_guard_20260913_20260915_reviewed_v1.json",
        "participant_operations_cases_20260915_reviewed_v1.json",
        "participant_operations_holdout_20260915_reviewed_v1.json",
        "participant_simulator_repairs_20260915_reviewed_v1.json"]
    for name in names:
        (data / name).write_text("{}", encoding="utf-8")
    # Frozen sources, old revisions and unrelated reports are not scheduled.
    (data / "conversations_core_v1.json").write_text("{}", encoding="utf-8")
    (data / "other_20260914_reviewed_v1.json").write_text("{}", encoding="utf-8")
    return tmp_path


def output_name(job):
    return f"audit_{job['suite']}_r{job['repetition']}_{job['label']}_{job['protocol']}.json"


def test_plan_has_52_jobs_with_correct_repeat_coverage_and_unique_outputs(corpus_root):
    plan = make_plan(corpus_root)
    assert len(plan) == 52
    assert Counter(job["phase"] for job in plan) == {
        "primary": 18, "extended": 33, "default_protocol": 1}
    assert len({output_name(job) for job in plan}) == 52
    for label in VERSIONS:
        for suite in PRIMARY:
            selected = [job for job in plan if job["phase"] == "primary"
                        and job["label"] == label and job["suite"] == suite]
            assert [job["repetition"] for job in selected] == [1, 2, 3]
            assert {job["protocol"] for job in selected} == {"typed_repair"}
    extended = [job for job in plan if job["phase"] == "extended"]
    assert len({job["file"] for job in extended}) == 11
    for filename in {job["file"] for job in extended}:
        selected = [job for job in extended if job["file"] == filename]
        assert Counter(job["label"] for job in selected) == Counter(VERSIONS.keys())
        assert {job["repetition"] for job in selected} == {1}
    assert plan[-1] == dict(suite="core", file=PRIMARY["core"], repetition=1,
                           label="current", protocol="legacy", phase="default_protocol")


def test_primary_version_order_rotates_identically_for_each_suite(corpus_root):
    plan = make_plan(corpus_root)
    labels = list(VERSIONS)
    for repetition in (1, 2, 3):
        expected = labels[repetition - 1:] + labels[:repetition - 1]
        for suite in PRIMARY:
            assert [job["label"] for job in plan if job["phase"] == "primary"
                    and job["suite"] == suite and job["repetition"] == repetition] == expected


def test_extended_order_rotates_and_operations_always_use_legacy(corpus_root):
    extra = [job for job in make_plan(corpus_root) if job["phase"] == "extended"]
    labels = list(VERSIONS)
    for index in range(11):
        jobs = extra[index * 3:(index + 1) * 3]
        assert [job["label"] for job in jobs] == labels[index % 3:] + labels[:index % 3]
        protocol = "legacy" if jobs[0]["file"].startswith("participant_") else "typed_repair"
        assert {job["protocol"] for job in jobs} == {protocol}
    assert sum(job["protocol"] == "legacy" for job in extra) == 9


def test_plan_is_repeatable_and_does_not_modify_corpus(corpus_root):
    before = {p.name: p.read_bytes() for p in (corpus_root / "group_formation_eval").iterdir()}
    assert make_plan(corpus_root) == make_plan(corpus_root)
    assert before == {p.name: p.read_bytes() for p in (corpus_root / "group_formation_eval").iterdir()}


def git_blob(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


@pytest.fixture
def export_layout(tmp_path, monkeypatch):
    root = tmp_path / "delivery"
    snapshot = root / ".tmp" / "historical"
    files = {"gmagent/__init__.py": b"# package\n",
             "gmagent/group_formation/participants.py": b"VALUE = 1\n\n",
             "gmagent/group_formation/resource.json": b'{"public":"synthetic"}\n'}
    modes = {key: "100644" for key in files}
    commit = "e" * 40
    calls = []
    for relative, raw in files.items():
        path = snapshot / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)

    def check_output(command, **kwargs):
        calls.append((command, kwargs))
        assert kwargs["cwd"] == root
        if command == ["git", "rev-parse", "peak^{commit}"]:
            assert kwargs["text"] is True
            return commit + "\n"
        assert command == ["git", "ls-tree", "-r", "-z", commit, "--", "gmagent"]
        return b"".join(f"{modes[relative]} blob {git_blob(raw)}\t{relative}".encode("utf-8") + b"\0"
                        for relative, raw in files.items())

    monkeypatch.setattr(subprocess, "check_output", check_output)
    return root, snapshot, files, modes, commit, calls


def test_export_accepts_exact_git_blobs_and_records_actual_byte_hashes(export_layout):
    root, snapshot, files, _, commit, calls = export_layout
    before = {relative: (snapshot / relative).read_bytes() for relative in files}
    result = verify_export(root, snapshot, "peak")
    assert result["commit"] == commit
    assert result["businessFilesVerified"] == 3
    assert result["lineEndingOnlyFiles"] == []
    assert result["sourceHashes"] == {relative: hashlib.sha256(raw).hexdigest() for relative, raw in files.items()}
    assert len(calls) == 2
    assert before == {relative: (snapshot / relative).read_bytes() for relative in files}


def test_export_accepts_only_explicit_crlf_to_lf_representation_difference(export_layout):
    root, snapshot, files, _, _, _ = export_layout
    relative = "gmagent/group_formation/participants.py"
    crlf = files[relative].replace(b"\n", b"\r\n")
    (snapshot / relative).write_bytes(crlf)
    result = verify_export(root, snapshot, "peak")
    assert result["lineEndingOnlyFiles"] == [relative]
    assert result["sourceHashes"][relative] == hashlib.sha256(crlf).hexdigest()
    assert (snapshot / relative).read_bytes() == crlf


@pytest.mark.parametrize("changed", [b"VALUE = 2\n\n", b"VALUE = 1 \n\n", b"VALUE = 1\n", b"VALUE = 1\r\r\n\n"])
def test_export_rejects_substantive_whitespace_or_content_changes(export_layout, changed):
    root, snapshot, _, _, _, _ = export_layout
    (snapshot / "gmagent/group_formation/participants.py").write_bytes(changed)
    with pytest.raises(ValueError, match="does not match"):
        verify_export(root, snapshot, "peak")


@pytest.mark.parametrize("relative", ["gmagent/extra.py", "gmagent/group_formation/extra.json"])
def test_export_rejects_extra_business_files(export_layout, relative):
    root, snapshot, _, _, _, _ = export_layout
    (snapshot / relative).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="missing or extra"):
        verify_export(root, snapshot, "peak")


def test_export_rejects_missing_business_file(export_layout):
    root, snapshot, _, _, _, _ = export_layout
    (snapshot / "gmagent/group_formation/resource.json").unlink()
    with pytest.raises(FileNotFoundError):
        verify_export(root, snapshot, "peak")


def test_export_ignores_generated_python_bytecode_not_source(export_layout):
    root, snapshot, _, _, _, _ = export_layout
    cache = snapshot / "gmagent/__pycache__"
    cache.mkdir()
    (cache / "__init__.cpython-311.pyc").write_bytes(b"synthetic cache")
    assert verify_export(root, snapshot, "peak")["businessFilesVerified"] == 3


@pytest.mark.parametrize("mode", ["120000", "160000"])
def test_export_rejects_symlink_or_gitlink_entries(export_layout, mode):
    root, snapshot, _, modes, _, _ = export_layout
    modes["gmagent/__init__.py"] = mode
    with pytest.raises(ValueError, match="unsupported"):
        verify_export(root, snapshot, "peak")


def test_manifest_writer_refuses_to_replace_existing_evidence(tmp_path):
    path = tmp_path / "matrix_plan.json"
    write_new(path, {"history": True})
    with pytest.raises(FileExistsError):
        write_new(path, {"history": False})
    assert json.loads(path.read_text()) == {"history": True}
