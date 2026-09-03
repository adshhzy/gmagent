#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"
report_dir="${REPORT_DIR:-$root/.cid/output/reports/ut}"
mkdir -p "$report_dir"
python3.11 -m pip install --disable-pip-version-check -r requirements.txt
PYTHONPATH=. python3.11 -m pytest -q \
  tests/test_orchestration_auth.py tests/test_orchestration_intent_api.py \
  tests/test_orchestration_decomposition_api.py tests/test_orchestration_no_side_effects.py \
  tests/test_model_failover.py tests/test_runtime_policy.py \
  --junitxml="$report_dir/pytest.xml"
