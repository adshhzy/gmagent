"""Cancel an explicitly bound execution; HTTP acceptance is not termination."""
from urllib.parse import quote
from . import TERMINAL
from ..agent_task_revision import agent_task_revision
from ..dispatch_safety import DispatchSafetyError


async def process(dispatcher, item, consumer):
    group = quote(str(item['group_key']), safe='')
    state = await dispatcher._request('GET', f'{dispatcher.config.gm_api_base}/api/v1/groups/{group}/state')
    task = next((a for a in state.get('agentTasks', state.get('agent_tasks', []))
        if a.get('id') == item['agent_task_id']), None)
    expected = item['payload']['agentTask']['execution_control']
    control = (task or {}).get('execution_control') or {}
    if control.get('id') != expected['id']:
        raise DispatchSafetyError('execution_control_superseded', superseded=True)
    execution_id = str(control.get('execution_id') or task.get('execution_id') or '')
    if not execution_id:
        # An in-flight submit may not yet have published its execution ID.
        # Do not guess that absence means the external execution never began.
        raise DispatchSafetyError('execution_control_waiting_execution_identity')
    if control.get('execution_id') and task.get('execution_id') != control['execution_id']:
        raise DispatchSafetyError('execution_control_identity_changed', superseded=True)
    url = f'{dispatcher.config.execution_api_base}/api/tasks/{quote(execution_id, safe="")}'
    body = await dispatcher._request('GET', url)
    from ..task_dispatcher import _execution_status
    status = _execution_status(body)
    if status not in TERMINAL:
        await dispatcher._request('POST', url + '/cancel')
        body = await dispatcher._request('GET', url)
        status = _execution_status(body)
    if status not in TERMINAL:
        raise DispatchSafetyError('execution_control_waiting_terminal_ack')
    # Source revision is the original envelope, not the control dispatch key.
    await dispatcher._post_task_event({**item, 'source_revision': agent_task_revision(task)},
        execution_id=execution_id, status=status)
    # execution_id has a unique index owned by the original dispatch row.
    dispatcher.dispatch_store.update(str(item['id']), consumer=consumer,
        status='completed', execution_status=status, completed=True, error=None)
