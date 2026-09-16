"""Shared offline registration helpers; never configures credentials on import."""
from pathlib import Path
import hashlib
import sys

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from narrow_entry_eval import SOURCE, append, digest, git, read, save, source_manifest
import narrow_focus_eval as focus

PARENT = "75e1489f"
BUNDLE = ROOT / "reports/NARROW_N123_PROTOCOL_20260915_bundle.json"
ARMS = {"LEGACY_I11_GUARDS": "off", "I11_PC1": "i11"}
LAYERS = {"oneshot6": "focus_oneshot11", "post5": "focus_lifecycle5", "proactive8": "focus_proactive8"}


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sealed(value):
    return {**value, "sha256": digest(value)}


def checked(path):
    value = read(path)
    if value.get("sha256") != digest({k: v for k, v in value.items() if k != "sha256"}):
        raise ValueError("registered_json_hash_mismatch")
    return value


def source_hashes():
    files = list(HERE.glob("*.py")) + list((ROOT / "tests").glob("test_i11*.py"))
    files += [ROOT / "scripts" / name for name in (
        "narrow_entry_eval.py", "narrow_focus_eval.py", "audit_i1_completed_run.py",
        "audit_n123_transport.py", "n123_observer_probe.py", "evaluate_protocol_compat.py")]
    files += [ROOT / "experiments/independent_entry_i1" / name for name in (
        "fixtures.py", "bench.py", "assessment.py")]
    files += [SOURCE / "scripts" / name for name in (
        "calibration_run.py", "o1_eval.py", "o1_compare.py", "calibration_compare.py")]
    return {str(path.resolve()): file_hash(path) for path in sorted(set(files))}


def runtime_delta():
    paths = git(ROOT, "diff", "--name-only", PARENT, "--", "gmagent").splitlines()
    commit_paths = git(ROOT, "diff", "--name-only", PARENT, "HEAD", "--").splitlines()
    return {"parent_commit": git(ROOT, "rev-parse", PARENT),
        "changed_files": {path: file_hash(ROOT / path) if (ROOT / path).exists() else None for path in paths},
        "all_committed_changes_from_parent": {
            path: file_hash(ROOT / path) if (ROOT / path).exists() else None for path in commit_paths},
        "diff_sha256": digest(git(ROOT, "diff", "--no-ext-diff", PARENT, "--", "gmagent"))}


def validate_sources(plan):
    if source_manifest(ROOT) != plan["runtime"] or plan["runtime"]["status"]:
        raise ValueError("runtime_not_frozen_clean")
    for source, sha in plan["source_hashes"].items():
        if file_hash(source) != sha:
            raise ValueError("frozen_harness_changed:" + source)
    if runtime_delta() != plan["runtime_delta"]:
        raise ValueError("registered_parent_diff_changed")
