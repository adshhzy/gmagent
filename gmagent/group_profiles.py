from __future__ import annotations

import json
from pathlib import Path

from .integration_schema import GroupProfile


ROOT = Path(__file__).resolve().parent.parent
GROUP_PROFILE_DIR = ROOT / "group_profiles"


def list_group_profiles() -> list[GroupProfile]:
    return [load_group_profile(path.stem) for path in sorted(GROUP_PROFILE_DIR.glob("*.json"))]


def load_group_profile(profile_id: str) -> GroupProfile:
    allowed_characters = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
    if not profile_id or any(character not in allowed_characters for character in profile_id):
        raise KeyError(profile_id)
    path = GROUP_PROFILE_DIR / f"{profile_id}.json"
    if not path.is_file():
        raise KeyError(profile_id)
    profile = GroupProfile.model_validate(json.loads(path.read_text(encoding="utf-8")))
    if profile.id != profile_id:
        raise ValueError(f"profile id {profile.id!r} does not match filename {profile_id!r}")
    return profile
