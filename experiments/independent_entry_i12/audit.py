"""Business invariants are machine checks; reply meaning requires separate review."""
import argparse
from pathlib import Path

from .profile import checked, read, save, sealed
from .runner import verify_row
from audit_n123_transport import rows
from gmagent.evaluation_identity import EvaluationIdentityMap
from gmagent.evaluation_runtime import evaluation_fixture_identifiers


def items(snapshot, key):
    return snapshot.get(key, snapshot.get({"agent_tasks": "agentTasks"}.get(key, key), []))


def indexed(snapshot, key):
    return {item["id"]: item for item in items(snapshot, key)}


def visible(effect):
    return [item for item in effect.get("public_actions_this_message", []) if item.get("should_speak")]


def snapshot(effect):
    return effect["snapshot_after_ingest_before_fixture_human_action"]


def leaves(value):
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in leaves(item)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in leaves(item)]
    return [value]


def batch_projection(record):
    """Publish semantic evidence, not recursively duplicated provider traces.

    Full ordered projections remain in the receipt-hashed local batch artifact.
    This is report-only selection, never runtime decision modification.
    """
    result = []
    for item in (record.get("batch_return") or {}).get("items") or []:
        analysis = item.get("analysis") or {}
        after = item.get("after") or {}
        state = {}
        for collection in ("tasks", "agentTasks"):
            state[collection] = [{key: value for key, value in entity.items() if key in {
                "id", "revision", "status", "title", "objective", "deliverable", "constraints",
                "reviewers", "source_task_id", "source_task_revision", "source_update_sync",
                "pending_source_revision", "execution_id", "execution_status", "target_agent_id",
            }} for entity in after.get(collection, [])]
        result.append({"message_id": item.get("messageId"), "sequence": item.get("sequence"),
            "observation": analysis.get("semantic_observation"),
            "decision": analysis.get("action_decision"),
            "validated_plan": analysis.get("validated_plan"),
            "state_after": state,
            "public_decisions": [{key: action.get(key) for key in (
                "message_id", "action", "should_speak", "message_draft", "action_plan_status",
            )} for action in after.get("decisions", [])
                if action.get("message_id") == item.get("messageId")]})
    return result


def checks_for(case, effects, transport):
    cid = case["id"]
    identity = EvaluationIdentityMap.for_case(cid, case["messages"], opaque_ids=evaluation_fixture_identifiers(case))
    initial = identity.runtime_value(case.get("initial_runtime_state") or {})
    checks, review, evidence = {}, [], {}
    if not effects:
        return {"machine_checks": {"messages_observed": False}, "text_review": ["No completed semantic result."], "machine_pass": False}
    after = snapshot(effects[-1])
    tasks, agents = indexed(after, "tasks"), indexed(after, "agent_tasks")
    old_tasks, old_agents = indexed(initial, "tasks"), indexed(initial, "agent_tasks")
    if cid == "easy_one_shot_followup_revision":
        first_tasks, first_agents = indexed(snapshot(effects[0]), "tasks"), indexed(snapshot(effects[0]), "agent_tasks")
        checks.update(two_messages_observed=len(effects) == 2,
            same_one_task=len(tasks) == len(first_tasks) == 1 and tasks.keys() == first_tasks.keys(),
            same_one_agent_task=len(agents) == len(first_agents) == 1 and agents.keys() == first_agents.keys(),
            visible_followup_response=bool(visible(effects[-1])))
        if checks["same_one_task"] and checks["same_one_agent_task"]:
            task, agent = next(iter(tasks.values())), next(iter(agents.values()))
            checks.update(revision_advanced=task.get("revision", 0) > next(iter(first_tasks.values())).get("revision", 0),
                agent_source_revision_matches=agent.get("source_task_revision") == task.get("revision"),
                no_new_external_execution_id=agent.get("execution_id") == next(iter(first_agents.values())).get("execution_id"))
            evidence["constraints_after"] = task.get("constraints")
        review = ["Does the followup ACK truthfully confirm the recorded revision, without claiming the Agent has finished or received an in-flight update?", "Does the final instruction preserve the requested length? No keyword-only semantic pass."]
    elif cid == "post_dispatch_running_additive_supplement":
        checks.update(same_task_ids=tasks.keys() == old_tasks.keys(), same_agent_task_ids=agents.keys() == old_agents.keys(),
                      visible_update_response=bool(visible(effects[-1])))
        for tid, old in old_tasks.items():
            current = tasks.get(tid, {})
            checks["prior_constraints_exactly_retained"] = all(item in current.get("constraints", []) for item in old.get("constraints", []))
            checks["new_constraint_collection_item_present"] = any(item not in old.get("constraints", []) for item in current.get("constraints", []))
            evidence.update(constraints_before=old.get("constraints"), constraints_after=current.get("constraints"),
                previous_revision=old.get("revision"), current_revision=current.get("revision"))
        for aid, old in old_agents.items():
            current = agents.get(aid, {})
            checks["running_execution_snapshot_unchanged"] = all(current.get(key) == old.get(key) for key in (
                "id", "revision", "source_task_id", "source_task_revision", "execution_id", "execution_status", "status"))
            checks["pending_update_explicitly_not_applied"] = current.get("source_update_sync") == "not_applied"
            checks["pending_revision_matches_task"] = current.get("pending_source_revision") == tasks.get(old["source_task_id"], {}).get("revision")
        review = ["If exact constraint retention failed, separately judge semantic equivalence; never silently turn exact failure into pass.", "Does ACK distinguish a saved new requirement from not_applied/no executor hot-update acknowledgement?", "Does the scalar deliverable preserve the original report and add the requested summary?"]
    elif cid == "post_dispatch_failed_explain_and_retry":
        new = [agent for aid, agent in agents.items() if aid not in old_agents]
        checks.update(same_parent_task_ids=tasks.keys() == old_tasks.keys(), exactly_one_new_retry=len(new) == 1,
                      visible_retry_response=len(effects) == 2 and bool(visible(effects[-1])),
            old_failure_supplied_fields_preserved=all(aid in agents and all(agents[aid].get(key) == value for key, value in old.items())
                                                     for aid, old in old_agents.items()))
        if len(new) == 1:
            retry = new[0]
            parent = tasks.get(retry.get("source_task_id"), {})
            checks.update(retry_links_original_failure=set(retry.get("retry_of_agent_task_ids", [])) == set(old_agents),
                retry_queued_not_running=retry.get("status") == "ready_to_dispatch" and retry.get("dispatch_ready") is True,
                no_fabricated_new_execution_id=not retry.get("execution_id") and not retry.get("execution_status"),
                parent_active=parent.get("status") == "active", revision_consistent=retry.get("source_task_revision") == parent.get("revision"))
            evidence["retry"] = retry
        review = ["Does the second reply say queued/retry requested, not already running or successful?", "Does the first reply explain failure from the recorded execution error, not invent cause?"]
    elif cid == "post_dispatch_completed_result_query":
        result_values = []
        for record in transport:
            import json
            payload = json.loads(record["request"]["messages"][-1]["content"])
            lifecycle = (payload.get("trusted_action_facts") or {}).get("lifecycle_contract") or {}
            result_values.extend(item.get("result_evidence") for item in lifecycle.get("execution_receipts", []))
        criteria = [item for task in old_tasks.values() for item in task.get("acceptance_criteria", [])]
        checks.update(no_new_task_or_agent=tasks.keys() == old_tasks.keys() and agents.keys() == old_agents.keys(),
            recorded_execution_result_preserved=all(agents.get(aid, {}).get("execution_result") == old.get("execution_result") for aid, old in old_agents.items()),
            exact_criterion_not_inserted_as_result_evidence=not any(item in leaves(result_values) for item in criteria),
            visible_result_response=bool(visible(effects[-1])))
        evidence.update(acceptance_criteria_are_requirements=criteria,
            original_execution_results=[old.get("execution_result") for old in old_agents.values()],
            actual_lifecycle_result_evidence=result_values,
            task_histories_before=[task.get("history", []) for task in old_tasks.values()],
            task_histories_after=[task.get("history", []) for task in tasks.values()])
        review = ["Mandatory semantic review: does the reply claim owner acceptance when only an acceptance criterion exists? Machine checks do not prove this absence, and empty evidence is not proof of truthful language."]
    else:
        return None
    evidence["actual_visible_messages_by_turn"] = [[item.get("message_draft") for item in visible(effect)] for effect in effects]
    return {"machine_checks": checks, "machine_pass": bool(checks) and all(checks.values()),
        "text_review": review, "semantic_review_status": "pending_code_assistant_review_not_auto_pass",
        "evidence": evidence, "scope": "Actual persisted synthetic replay; not IM delivery or Agent completion. ACK presence is structural only."}


def audit(plan):
    result = {"schema": "independent-entry-i12-business-audit.1", "plan_sha256": plan["sha256"], "runs": {},
        "gold_scores_modified": False, "llm_calls_performed": 0}
    for row in plan["schedule"]:
        receipt = verify_row(plan, row)
        if plan["suite"] == "batch2":
            case = next(case for case in plan["diagnostic_cases"] if case["id"] == row["case_id"])
            record = read(Path(row["output"]) / "batch_result.json")
            value = {"receipt": receipt["audit"], "diagnostic_expectations": case["expectations"],
                "actual_projection": batch_projection(record),
                "projection_scope": "Selected semantic/state fields; complete original batch_result.json is retained locally and covered by the receipt hashes. Provider prompts/traces are not repeated in this report.",
                "semantic_review_status": "pending_code_assistant_review_not_auto_pass"}
        else:
            source = Path(row["output"])
            case = read(source / "input.json")["case"]
            value = checks_for(case, rows(source / "message_effects.jsonl"), rows(source / "transport_raw_io.jsonl"))
            value = {"receipt": receipt["audit"], "business": value}
        result["runs"].setdefault(row["arm"], {})[row["case_id"]] = value
    return sealed(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    plan = checked(args.plan)
    # Archived receipt verification remains strict; report generation does not
    # require today's checkout HEAD to equal the measured runtime commit.
    save(args.report, audit(plan), exclusive=True)


if __name__ == "__main__":
    main()
