from gmagent.effect_policy import (
    ExecutionEffectEvidence,
    compile_execution_effect_policy,
)


def _evidence(**overrides: object) -> ExecutionEffectEvidence:
    values: dict[str, object] = {
        "requested_action": "create_agent_task",
        "formation_policy": "auto_authorized",
        "actor_authorized": True,
        "task_confirmed": True,
        "task_runnable": True,
        "task_contract_complete": True,
        "mutation_commit_authorized": True,
        "system_planning_requested": True,
        "explicit_execution_contract": False,
        "autonomous_safe_execution": True,
        "requires_human_confirmation": False,
        "has_unresolved_conflicts": False,
        "lifecycle_active": True,
        "active_effect_exists": False,
    }
    values.update(overrides)
    return ExecutionEffectEvidence(**values)  # type: ignore[arg-type]


def test_authorized_execution_effect_is_silent_dispatch() -> None:
    verdict = compile_execution_effect_policy(_evidence())

    assert verdict.action == "allow_dispatch"
    assert verdict.effect_allowed is True
    assert verdict.response_obligation is False


def test_model_safe_code_cannot_grant_unverified_actor_authority() -> None:
    verdict = compile_execution_effect_policy(_evidence(actor_authorized=False))

    assert verdict.action == "require_confirmation"
    assert verdict.effect_allowed is False
    assert "directory_authority_not_verified" in verdict.reason_codes


def test_conflict_rejects_execution_even_with_safe_reason_code() -> None:
    verdict = compile_execution_effect_policy(
        _evidence(has_unresolved_conflicts=True)
    )

    assert verdict.action == "reject"
    assert verdict.effect_allowed is False


def test_existing_effect_is_idempotently_suppressed() -> None:
    verdict = compile_execution_effect_policy(_evidence(active_effect_exists=True))

    assert verdict.action == "suppress_duplicate"
    assert verdict.effect_allowed is False


def test_assisted_group_requires_confirmation() -> None:
    verdict = compile_execution_effect_policy(
        _evidence(formation_policy="assisted")
    )

    assert verdict.action == "require_confirmation"
    assert verdict.effect_allowed is False


def test_verified_explicit_assignment_is_execution_contract() -> None:
    verdict = compile_execution_effect_policy(_evidence(
        system_planning_requested=False,
        autonomous_safe_execution=False,
        explicit_execution_contract=True,
    ))

    assert verdict.action == "allow_dispatch"
    assert verdict.effect_allowed is True


def test_autonomous_dispatch_waits_for_authorized_state_commit() -> None:
    verdict = compile_execution_effect_policy(_evidence(
        mutation_commit_authorized=False,
    ))

    assert verdict.action == "defer_execution"
    assert verdict.effect_allowed is False
    assert "task_mutation_not_commit_authorized" in verdict.reason_codes


def test_autonomous_dispatch_waits_for_complete_execution_contract() -> None:
    verdict = compile_execution_effect_policy(_evidence(
        task_contract_complete=False,
    ))

    assert verdict.action == "defer_execution"
    assert verdict.effect_allowed is False
    assert "autonomous_execution_contract_incomplete" in verdict.reason_codes


def test_explicit_execution_contract_independently_authorizes_commit() -> None:
    verdict = compile_execution_effect_policy(_evidence(
        system_planning_requested=False,
        autonomous_safe_execution=False,
        explicit_execution_contract=True,
        mutation_commit_authorized=False,
    ))

    assert verdict.action == "allow_dispatch"
    assert verdict.effect_allowed is True
