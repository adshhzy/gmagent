"""Application bridge; no modifications to the regular action path."""


def apply_entry(orchestrator, item, *, batch_work_refs, group_members, formation_policy):
    from ..application.action_orchestrator import build_validation_context, build_work_items
    from .runtime import apply_request
    try:
        context = build_validation_context(
            store=orchestrator.store, message=item.message, batch_work_refs=batch_work_refs,
            group_members=group_members, formation_policy=formation_policy,
            work_items=build_work_items(orchestrator.store),
        )
        return apply_request(item.oneshot_request, item, orchestrator.store, context, orchestrator.snapshot)
    except ValueError as exc:
        from .rejection import record_rejection
        return record_rejection(orchestrator, item, str(exc))
    except Exception as exc:
        from .rejection import record_rejection
        return record_rejection(orchestrator, item, f"ONESHOT_RUNTIME_FAILED:{type(exc).__name__}")
