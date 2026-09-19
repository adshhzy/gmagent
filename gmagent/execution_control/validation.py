"""Reject incomplete control proposals atomically; never invent missing actions."""
from ..action_protocol.contracts import Violation
from . import enabled, TERMINAL


def reject_incomplete(observation, decision, context, verdicts):
    if not enabled():
        return None
    executions = decision.proposals.execution
    stops = [p for p in executions if p.action == 'stop_execution']
    replacements = [p for p in executions if p.action in {
        'dispatch_agent', 'decompose_task', 'dispatch_execution_graph'}]
    failures = []
    by_id = {v.proposal_id: v for v in verdicts if v.proposal_kind == 'execution'}
    for stop in stops:
        verdict = by_id[stop.proposal_id]
        targets = [e for e in context.execution_envelopes
            if verdict.resolved_work_ref in e.get('source_work_refs', [])
            and e.get('status') not in TERMINAL]
        # No latest/first heuristic: the current wire cannot identify one of
        # several active instances. Return the ambiguity to the model.
        if len(targets) != 1:
            failures.append('stop_requires_one_exact_active_execution')
        elif verdict.resolved_agent_refs and targets[0].get('target_agent') not in verdict.resolved_agent_refs:
            failures.append('stop_agent_does_not_match_execution')
    for state in decision.proposals.state:
        accepted = any(v.proposal_kind == 'state' and v.proposal_id == state.proposal_id
            and v.verdict == 'ACCEPT' for v in verdicts)
        if state.action == 'cancel_task' and accepted:
            for index in state.source_delta_indexes:
                delta = observation.task_deltas[index]
                work = f'{delta.link_type}:{delta.link_id}'
                if work in context.active_execution_work_refs and not any(
                    by_id[s.proposal_id].resolved_work_ref == work for s in stops):
                    failures.append('active_task_cancellation_requires_explicit_stop')
    if observation.execution_followup in {'reassign', 'destructive_change'}:
        for p in replacements:
            work = by_id[p.proposal_id].resolved_work_ref
            if work in context.active_execution_work_refs and not any(
                by_id[s.proposal_id].resolved_work_ref == work for s in stops):
                failures.append('replacement_requires_explicit_stop_same_work')
    if stops and any(v.verdict != 'ACCEPT' for v in verdicts):
        failures.append('control_plan_dependency_rejected')
    if not failures:
        return None
    issue = Violation(code='EXECUTION_CONTROL_ATOMIC_REJECTED', path='proposals.execution',
        message='停止/替换方案不完整，整案不提交。请基于原始需求重新完整决策，不得仅口头称已停止。',
        details={'reasons': sorted(set(failures))})
    return [v.model_copy(update={'verdict': 'REJECT', 'violations': (*v.violations, issue)})
        for v in verdicts]
