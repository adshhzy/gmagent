"""Classified model failures end their fixture, not independent later cases."""
from datetime import datetime, timezone

from .common import focus, save

# Capture before the reused runner replaces legacy.BudgetCircuit with a factory.
_HARD_STOP = focus.legacy.BudgetCircuit.stop
MODEL_FAILURES = frozenset({"ProviderProtocolError", "StructuredOutputError"})
REVIEW_REASONS = frozenset({"runtime_or_model_failure_requires_review"}) | {
    "ingest_exception_" + name for name in MODEL_FAILURES}


class DiagnosticCircuit(focus.FocusBudgetCircuit):
    def stop(self, reason):
        if reason in REVIEW_REASONS:
            self.state.setdefault("review_events", []).append({
                "reason": reason, "output": str(self.output),
                "timestamp": datetime.now(timezone.utc).isoformat()})
            save(self.ledger, self.state)
        elif not self.state.get("stop_reason"):
            _HARD_STOP(self, reason)
