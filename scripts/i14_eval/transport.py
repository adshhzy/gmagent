"""Append optional measured HTTP phases without altering requests or budgets."""
import hashlib
from copy import deepcopy

from experiments.independent_entry_i11.budget import DiagnosticCircuit
from experiments.independent_entry_i11.common import append


class TimingCircuit(DiagnosticCircuit):
    async def send(self, original, client, request, **kwargs):
        sequence = self.state["physical_requests"] + 1
        try:
            return await super().send(original, client, request, **kwargs)
        finally:
            if self.state["physical_requests"] >= sequence:
                observed = request.extensions.get("gmagent_transport_timing") or {}
                timing = {key: deepcopy(observed[key]) for key in (
                    "schema", "connection_reuse_enabled", "scoped_client", "connection_scope", "pool_acquire_ms", "phase_ms",
                    "observed_phase_events", "trace_observed", "request_elapsed_ms", "measurement") if key in observed}
                append(self.output / "transport_phases.jsonl", {"sequence": sequence,
                    "request_sha256": hashlib.sha256(request.content).hexdigest(), "timing": timing,
                    "scope": "Observed at send/body completion; final provider metadata may add elapsed time. Missing phases are unknown, not zero."})
