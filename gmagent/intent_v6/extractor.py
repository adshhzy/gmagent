"""Deprecated parser import compatibility."""

from ..intent_v65.parser import parse_v65_output

parse_v6_output = parse_v65_output

__all__ = ["parse_v6_output"]
