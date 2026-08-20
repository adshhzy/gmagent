from __future__ import annotations

import ast
from pathlib import Path


def test_runtime_sources_parse_with_python_311_grammar() -> None:
    root = Path(__file__).resolve().parents[1]
    sources = [root / "server.py", *sorted((root / "gmagent").rglob("*.py"))]

    for source in sources:
        ast.parse(
            source.read_text(encoding="utf-8"),
            filename=str(source),
            feature_version=(3, 11),
        )
