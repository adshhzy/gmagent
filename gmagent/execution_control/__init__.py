"""Opt-in typed execution control, separate from natural-language policy."""
import os

EVENT = 'gm.agent-task.cancel-requested'
TERMINAL = frozenset({'cancelled', 'canceled', 'completed', 'failed', 'rejected', 'superseded'})


def enabled():
    return os.getenv('GM_AGENT_EXECUTION_CONTROL_VERSION', 'legacy') == 'i14r9'
