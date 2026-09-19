"""Bind accepted stop commands to exact persisted envelopes, not reply labels."""
import hashlib
from . import enabled, TERMINAL


def request_stop(item, *, message_id, plan_id):
    if item.get('status') in TERMINAL:
        return
    if (item.get('execution_control') or {}).get('status') == 'requested':
        return
    identity = f'{plan_id}:{item["id"]}:stop'
    item['execution_control'] = {
        'id': 'cancel_' + hashlib.sha256(identity.encode()).hexdigest()[:24],
        'action': 'stop_execution', 'status': 'requested',
        'agent_task_id': item['id'], 'execution_id': item.get('execution_id'),
        'source_message_id': message_id, 'source_action_plan_id': plan_id,
    }
    item['dispatch_ready'] = False
    item['planning_ready'] = False
    # Keep actual execution status until an authoritative terminal receipt.


def bind_controls(store, message, plan):
    if not enabled() or plan.status in {'REJECT', 'STALE'}:
        return {}
    result = {}
    for proposal in plan.execution_actions:
        if proposal.action != 'stop_execution':
            continue
        verdict = next(v for v in plan.verdicts if v.proposal_kind == 'execution'
            and v.proposal_id == proposal.proposal_id and v.verdict == 'ACCEPT')
        kind, key = verdict.resolved_work_ref.split(':', 1)
        field = 'source_task_id' if kind == 'task' else 'source_track_id'
        targets = [a for a in store.agent_tasks if a.get(field) == key and a.get('status') not in TERMINAL]
        if len(targets) != 1:
            raise ValueError('execution_control_target_changed')
        item = targets[0]
        request_stop(item, message_id=message.id, plan_id=plan.action_plan_id)
        result[verdict.resolved_work_ref] = item['id']
    return result


def bind_replacements(created, controls):
    for item in created:
        refs = [f'task:{item.get("source_task_id")}', f'candidate:{item.get("source_track_id")}']
        waiting = [controls[r] for r in refs if r in controls]
        if waiting:
            item['wait_for_stop_agent_task_ids'] = waiting


def apply_terminal_control(item, event):
    control = item.get('execution_control') or {}
    if control.get('status') == 'requested' and event.status in TERMINAL:
        control['status'] = 'confirmed_terminal'
        control['observed_status'] = event.status
        control['observed_execution_id'] = event.execution_id
