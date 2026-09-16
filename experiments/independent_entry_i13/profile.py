"""Reuse I12 cohorts and receipts unchanged; version only the measured profile."""
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from experiments.independent_entry_i12 import profile as previous
from experiments.independent_entry_i11.common import (ROOT, checked, digest, file_hash,
    read, save, sealed, source_manifest)

PARENT = "fdda1b96"
ARMS = {"I12_PC1": "i11", "I13_PC1": "i11"}
LIFECYCLE = {"I12_PC1": "i12", "I13_PC1": "i13"}
LIMITS = previous.LIMITS
HERE = Path(__file__).resolve().parent
_SOURCES = previous.registration_sources
OLD_HELDOUT = ROOT / "reports/INDEPENDENT_ENTRY_I12_HELDOUT5_PLAN_20260916_bundle.json"
OLD_BATCH = ROOT / "reports/INDEPENDENT_ENTRY_I12_BATCH2_PLAN_20260916.json"


def sources():
    result = _SOURCES()
    files = list(HERE.glob("*.py")) + list((ROOT / "tests").glob("test_i13_eval*.py"))
    files += [OLD_HELDOUT, OLD_BATCH]
    result.update({str(path.resolve()): file_hash(path) for path in files})
    return result


def seal_profile(payload):
    return sealed({**payload, "schema": "independent-entry-i13-evaluation.1",
        "comparison": "Same-day I12 vs I13; both entry=i11, PC1 enabled. Single first attempt per case/arm.",
        "isolation": "In-memory synthetic replay; no external Agent/IM/dispatcher effects. The lifecycle flag is the only arm setting difference.",
        "cohort_note": "Original I12 cohorts reused exactly. heldout5 was not used for this round's prompt editing, but historical evaluation exposure exists; never claim globally unseen.",
        "historical_comparison": {"previous_I12": str(ROOT / "reports/INDEPENDENT_ENTRY_I12_MAIN19_RESULT_20260916.json"),
            "Aug28_best": "saved same-case intersection only", "Sep12_CAL": "saved same-case intersection only"},
        "semantic_audit": "Review every long-chat outward reply and claimed execution state using actual recorded envelopes. Count turns and review categories separately; no keyword-based semantic correctness score."})


@contextmanager
def profile_scope():
    with patch.multiple(previous, PARENT=PARENT, ARMS=ARMS, LIFECYCLE=LIFECYCLE,
            registration_sources=sources, sealed=seal_profile,
            heldout_bundle=lambda: checked(OLD_HELDOUT),
            batch_cases=lambda: read(OLD_BATCH)["diagnostic_cases"]):
        yield


def prepare(path, output, suite):
    with profile_scope():
        return previous.prepare(path, output, suite)


def validate(path):
    with profile_scope():
        plan = previous.validate(path)
    if plan["schema"] != "independent-entry-i13-evaluation.1":
        raise ValueError("not_registered_i13_profile")
    return plan
