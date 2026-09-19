"""Identity/version fencing before any state mutation; no semantic inference."""
from . import enabled, TERMINAL
from ..agent_task_revision import agent_task_revision


def rejection(item, event):
    if not enabled() or not item:
        return None
    if item.get('execution_id') and item['execution_id'] != event.execution_id:
        return 'execution_identity_mismatch'
    if (item.get('execution_status') or item.get('status')) in TERMINAL and event.status not in TERMINAL:
        return 'terminal_receipt_regression'
    revision = str(event.metadata.get('sourceRevision') or '')
    if revision and revision != agent_task_revision(item):
        return 'stale_agent_task_revision'
    if event.task_id and event.task_id != item.get('source_task_id'):
        return 'execution_source_task_mismatch'
    return None


def may_update_source(item, task):
    return not (enabled() and item and item.get('execution_control') and task
        and int(item.get('source_task_revision') or 0) != int(task.get('revision') or 0))
