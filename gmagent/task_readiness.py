from __future__ import annotations

"""Compatibility facade for the declarative readiness package.

Active implementation lives in :mod:`gmagent.readiness`; keeping this thin
module avoids breaking stored integrations and the isolated V5 rollback path.
"""

from .readiness import (
    READINESS_PROFILE_VERSION,
    apply_task_readiness_profile,
    project_result_readiness_profile,
    score_task_readiness,
)

__all__ = [
    "READINESS_PROFILE_VERSION",
    "apply_task_readiness_profile",
    "project_result_readiness_profile",
    "score_task_readiness",
]
