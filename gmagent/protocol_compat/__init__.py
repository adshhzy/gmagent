"""Versioned representation compatibility; never a semantic decision maker."""
from .adapter import normalize_protocol_output
from .journal import CompatibilityJournal, protocol_compat_enabled

__all__ = ["normalize_protocol_output", "CompatibilityJournal", "protocol_compat_enabled"]
