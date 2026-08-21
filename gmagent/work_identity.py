from __future__ import annotations

"""Deterministic work-identity resolution.

The resolver binds only routing-eligible exact runtime IDs, exact canonical
titles, explicit eligible context links, or an unambiguous continuation of the
sole eligible active candidate. Merely knowing that an ID exists is not proof
that the current message refers to it.
It never extracts task facts, paraphrases titles, merges merely similar work,
or chooses an Agent/action policy.
"""

import re
from dataclasses import asdict, dataclass
from typing import Any

from .schema import ChatMessage, IntentResult, ModelExecutionDecision
from .semantic_policy import (
    extract_explicit_independent_work_label,
    has_explicit_independent_work_marker,
)


_CONTINUATION = re.compile(
    r"这个|该任务|刚才|按前面|按这个|继续|补充|再加|改为|改成|"
    r"截止|延期|提前|取消|就这么办|按这个办"
)


@dataclass(frozen=True)
class WorkIdentityResolution:
    event_index: int
    outcome: str
    original_link_type: str
    original_link_id: str | None
    resolved_link_type: str
    resolved_link_id: str | None
    work_relation: str
    parent_link_type: str | None
    parent_link_id: str | None
    evidence: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class WorkIdentityResolver:
    def reconcile_terminal_candidate_provenance(
        self,
        result: IntentResult,
        *,
        current_message_id: str,
        candidates: list[dict[str, Any]],
        tasks: dict[str, dict[str, Any]] | list[dict[str, Any]],
        independent_work_hint_present: bool = False,
    ) -> list[dict[str, Any]]:
        """Bind a cancellation to the one lineage whose evidence it cites.

        Cancellation cannot legitimately create a fresh independent work item.
        In busy chats the router may scope a broader parent while the model
        still cites the exact proposal message of the narrower item being
        cancelled.  That persisted evidence ID is a closed-world identity key,
        so it is safer than title similarity and works for compound turns.
        """

        if independent_work_hint_present:
            return []
        task_items = (
            list(tasks.values()) if isinstance(tasks, dict) else list(tasks)
        )
        task_by_id = {
            str(item.get("id")): item
            for item in task_items
            if isinstance(item, dict) and item.get("id")
        }
        reconciled: list[dict[str, Any]] = []
        for index, delta in enumerate(result.canonical_task_deltas):
            if index >= len(result.task_events) or not isinstance(delta, dict):
                continue
            if not (
                str(delta.get("event_type") or "") == "cancel"
                and str(delta.get("link_type") or "") == "new_intent"
                and str(delta.get("work_relation") or "") == "independent_work"
                and str(delta.get("formation_signal") or "") == "task_rejected"
            ):
                continue
            cited_prior_ids = _delta_evidence_message_ids(delta)
            cited_prior_ids.discard(str(current_message_id or ""))
            if not cited_prior_ids:
                continue
            matches: list[tuple[str, str, str, set[str]]] = []
            for candidate in candidates:
                if not isinstance(candidate, dict) or not candidate.get("id"):
                    continue
                if str(candidate.get("status") or "pending").casefold() not in {
                    "pending", "ready", "confirmed", "active",
                    "needs_clarification",
                }:
                    continue
                overlap = cited_prior_ids.intersection(
                    _runtime_evidence_message_ids(candidate)
                )
                if not overlap:
                    continue
                candidate_id = str(candidate["id"])
                target_type, target_id = _canonical_candidate_target(
                    candidate_id,
                    candidate,
                    task_by_id,
                )
                matches.append((target_type, target_id, candidate_id, overlap))
            unique_targets = list(dict.fromkeys(
                (item[0], item[1]) for item in matches
            ))
            if len(unique_targets) != 1:
                continue
            target_type, target_id = unique_targets[0]
            delta["link_type"] = target_type
            delta["link_id"] = target_id
            delta["work_relation"] = "same_work"
            event = result.task_events[index]
            event.link_type = target_type
            event.link_id = target_id
            event.work_relation = "same_work"
            reason_code = (
                "existing_candidate_match"
                if target_type == "candidate"
                else "existing_task_match"
            )
            event.reason_codes = list(dict.fromkeys([
                *event.reason_codes,
                reason_code,
                "context_reference",
            ]))
            reconciled.append({
                "event_index": index,
                "outcome": "rebound_cancellation_to_exact_candidate_provenance",
                "original_link_type": "new_intent",
                "original_link_id": None,
                "resolved_link_type": target_type,
                "resolved_link_id": target_id,
                "work_relation": "same_work",
                "parent_link_type": None,
                "parent_link_id": None,
                "evidence": (
                    "cancellation cited prior message evidence owned by one "
                    "persisted Candidate lineage"
                ),
                "evidence_message_ids": sorted(set().union(*[
                    item[3] for item in matches
                    if (item[0], item[1]) == (target_type, target_id)
                ])),
                "candidate_ids": list(dict.fromkeys(
                    item[2] for item in matches
                    if (item[0], item[1]) == (target_type, target_id)
                )),
            })
        return reconciled

    def reconcile_confirmed_candidate_provenance(
        self,
        result: IntentResult,
        *,
        current_message_id: str,
        execution_decision: ModelExecutionDecision | None,
        candidates: list[dict[str, Any]],
        tasks: dict[str, dict[str, Any]] | list[dict[str, Any]],
        independent_work_hint_present: bool = False,
    ) -> list[dict[str, Any]]:
        """Bind a confirmation to one Candidate proven by exact evidence IDs.

        A confirmation often restates and expands a proposal from the previous
        turn.  Providers can correctly cite that proposal's ``message_id`` in
        TaskDelta field evidence while still incorrectly labelling the result
        ``new_intent + independent_work``.  If the cited prior evidence belongs
        to exactly one live Candidate, that persisted provenance is a stronger
        identity proof than the ungrounded relation enum.

        This reconciliation is deliberately narrow: it accepts only confirmed
        formation observations (or the legacy confirmed Agent-execution form),
        requires a prior non-current evidence ID, never reads source text or
        titles, never selects among multiple Candidates, and is disabled when
        the router observed explicit independent-work wording.  Native v3 does
        not let the model author the final execution action, so its conservative
        ``skip`` placeholder cannot veto an otherwise proven lineage.
        """

        decision = execution_decision or result.execution_decision
        deltas = result.canonical_task_deltas
        execution_signal_compatible = bool(
            decision.action == "skip"
            or (
                decision.action == "execute_agent"
                and decision.kind
                in {"one_shot", "durable", "scheduled", "task_update"}
            )
        )
        if (
            independent_work_hint_present
            or not execution_signal_compatible
            or len(deltas) != 1
            or len(result.task_events) != 1
        ):
            return []
        delta = deltas[0]
        if not isinstance(delta, dict) or (
            result.task_events[0].event_type not in {"create", "update"}
            or str(delta.get("link_type") or "") != "new_intent"
            or str(delta.get("work_relation") or "") != "independent_work"
            or str(delta.get("formation_signal") or "") != "task_confirmed"
        ):
            return []

        cited_prior_ids = _delta_evidence_message_ids(delta)
        cited_prior_ids.discard(str(current_message_id or ""))
        if not cited_prior_ids:
            return []

        task_items = (
            list(tasks.values()) if isinstance(tasks, dict) else list(tasks)
        )
        task_by_id = {
            str(item.get("id")): item
            for item in task_items
            if isinstance(item, dict) and item.get("id")
        }
        matched_targets: list[tuple[str, str]] = []
        matched_candidate_ids: list[str] = []
        matched_evidence: set[str] = set()
        for candidate in candidates:
            if not isinstance(candidate, dict) or not candidate.get("id"):
                continue
            status = str(candidate.get("status") or "pending").casefold()
            if status not in {
                "pending",
                "ready",
                "confirmed",
                "active",
                "needs_clarification",
            }:
                continue
            candidate_evidence = _runtime_evidence_message_ids(candidate)
            overlap = cited_prior_ids.intersection(candidate_evidence)
            if not overlap:
                continue
            candidate_id = str(candidate["id"])
            matched_targets.append(
                _canonical_candidate_target(
                    candidate_id,
                    candidate,
                    task_by_id,
                )
            )
            matched_candidate_ids.append(candidate_id)
            matched_evidence.update(overlap)

        unique_targets = list(dict.fromkeys(matched_targets))
        if len(unique_targets) != 1:
            return []
        target_type, target_id = unique_targets[0]

        delta["link_type"] = target_type
        delta["link_id"] = target_id
        delta["work_relation"] = "same_work"
        event = result.task_events[0]
        event.link_type = target_type
        event.link_id = target_id
        event.work_relation = "same_work"
        reason_code = (
            "existing_candidate_match"
            if target_type == "candidate"
            else "existing_task_match"
        )
        event.reason_codes = list(dict.fromkeys([
            *event.reason_codes,
            reason_code,
            "context_reference",
        ]))
        return [{
            "event_index": 0,
            "outcome": "rebound_confirmed_formation_to_exact_candidate_provenance",
            "original_link_type": "new_intent",
            "original_link_id": None,
            "resolved_link_type": target_type,
            "resolved_link_id": target_id,
            "work_relation": "same_work",
            "parent_link_type": None,
            "parent_link_id": None,
            "evidence": (
                "confirmed execution cited prior message evidence owned by "
                "one persisted Candidate lineage"
            ),
            "evidence_message_ids": sorted(matched_evidence),
            "candidate_ids": list(dict.fromkeys(matched_candidate_ids)),
        }]

    def reconcile_exact_goal_formation(
        self,
        result: IntentResult,
        *,
        execution_decision: ModelExecutionDecision | None,
        eligible_goal_refs: set[str] | None,
        independent_work_hint_present: bool = False,
    ) -> list[dict[str, Any]]:
        """Resolve one contradictory formation to its exact typed Goal.

        Some providers emit all of the following in one otherwise complete
        response: a confirmed durable TaskDelta, a direct durable Agent
        execution request, one exact Goal ContextLink, and nevertheless label
        the delta ``new_intent + independent_work``.  The exact Goal reference
        is stronger identity evidence than the ungrounded relation enum when
        the central router found no explicit independent-work signal.

        This reconciliation consumes only typed contracts and the router-owned
        identity envelope.  It never reads or matches the source text, copies
        Goal facts, chooses policy, or guesses between multiple Goals.
        """

        decision = execution_decision or result.execution_decision
        deltas = result.canonical_task_deltas
        if (
            independent_work_hint_present
            or decision.action != "execute_agent"
            or decision.kind not in {"durable", "scheduled", "task_update"}
            or len(deltas) != 1
            or len(result.task_events) != 1
        ):
            return []
        delta = deltas[0]
        if not isinstance(delta, dict):
            return []
        if (
            result.task_events[0].event_type not in {"create", "update"}
            or str(delta.get("link_type") or "") != "new_intent"
            or str(delta.get("work_relation") or "") != "independent_work"
            or str(delta.get("formation_signal") or "") != "task_confirmed"
        ):
            return []
        allowed_goals = eligible_goal_refs or set()
        exact_goal_ids = list(dict.fromkeys(
            str(link.link_id or "").strip()
            for link in result.context_links
            if link.link_type == "goal"
            and str(link.link_id or "").strip()
            and (
                eligible_goal_refs is None
                or str(link.link_id or "").strip() in allowed_goals
            )
        ))
        if len(exact_goal_ids) != 1:
            return []

        goal_id = exact_goal_ids[0]
        delta["link_type"] = "goal"
        delta["link_id"] = goal_id
        delta["work_relation"] = "same_work"
        event = result.task_events[0]
        # TaskEvent is a legacy reducer adapter and cannot write a Goal.  Keep
        # its new-intent shell while carrying the exact identity in canonical
        # TaskDelta; StateMerger/Reducer project the Goal facts and lineage.
        event.link_type = "new_intent"
        event.link_id = None
        event.work_relation = "same_work"
        if "context_reference" not in event.reason_codes:
            event.reason_codes.append("context_reference")
        return [{
            "event_index": 0,
            "outcome": "rebound_confirmed_formation_to_exact_goal",
            "original_link_type": "new_intent",
            "original_link_id": None,
            "resolved_link_type": "goal",
            "resolved_link_id": goal_id,
            "work_relation": "same_work",
            "parent_link_type": None,
            "parent_link_id": None,
            "evidence": (
                "single exact typed Goal context plus confirmed durable "
                "execution and no independent-work hint"
            ),
        }]

    def resolve(
        self,
        result: IntentResult,
        message: ChatMessage,
        *,
        candidates: list[dict[str, Any]],
        tasks: dict[str, dict[str, Any]] | list[dict[str, Any]],
        goals: list[dict[str, Any]] | None = None,
        eligible_existing_refs: set[tuple[str, str]] | None = None,
        eligible_goal_refs: set[str] | None = None,
        independent_existing_refs: set[tuple[str, str]] | None = None,
    ) -> list[WorkIdentityResolution]:
        strict_allowlist = eligible_existing_refs is not None
        allowed_existing = eligible_existing_refs or set()
        strict_goal_allowlist = eligible_goal_refs is not None
        allowed_goals = eligible_goal_refs or set()
        matched_independent_existing = independent_existing_refs or set()
        candidate_by_id = {
            str(item.get("id")): item
            for item in candidates
            if isinstance(item, dict) and item.get("id")
            and str(item.get("status") or "") not in {"rejected", "cancelled"}
        }
        task_items = (
            list(tasks.values()) if isinstance(tasks, dict) else list(tasks)
        )
        task_by_id = {
            str(item.get("id")): item
            for item in task_items
            if isinstance(item, dict) and item.get("id")
        }
        title_targets: dict[str, list[tuple[str, str]]] = {}
        for candidate_id, candidate in candidate_by_id.items():
            if (
                strict_allowlist
                and ("candidate", candidate_id) not in allowed_existing
            ):
                continue
            title = _candidate_title(candidate)
            if title:
                title_targets.setdefault(title, []).append(
                    _canonical_candidate_target(
                        candidate_id,
                        candidate,
                        task_by_id,
                    )
                )
        for task_id, task in task_by_id.items():
            if strict_allowlist and ("task", task_id) not in allowed_existing:
                continue
            title = _canonical_title(task.get("title"))
            if title:
                title_targets.setdefault(title, []).append(("task", task_id))
        title_targets = {
            title: list(dict.fromkeys(targets))
            for title, targets in title_targets.items()
        }

        active_goal_titles: dict[str, list[dict[str, Any]]] = {}
        active_goal_by_id: dict[str, dict[str, Any]] = {}
        for goal in goals or []:
            if not isinstance(goal, dict) or str(goal.get("status") or "") in {
                "completed", "cancelled", "rejected", "superseded",
            }:
                continue
            title = _canonical_title(goal.get("goal"))
            if title:
                active_goal_titles.setdefault(title, []).append(goal)
            goal_id = str(goal.get("id") or "").strip()
            if goal_id:
                active_goal_by_id[goal_id] = goal

        explicit_context = [
            (
                _canonical_candidate_target(
                    str(link.link_id),
                    candidate_by_id[str(link.link_id)],
                    task_by_id,
                )
                if link.link_type == "candidate"
                and str(link.link_id) in candidate_by_id
                else (link.link_type, link.link_id)
            )
            for link in result.context_links
            if (
                (
                    link.link_type == "candidate"
                    and link.link_id in candidate_by_id
                    and (
                        not strict_allowlist
                        or ("candidate", str(link.link_id)) in allowed_existing
                    )
                )
                or (
                    link.link_type == "task"
                    and link.link_id in task_by_id
                    and (
                        not strict_allowlist
                        or ("task", str(link.link_id)) in allowed_existing
                    )
                )
            )
        ]
        explicit_context = list(dict.fromkeys(explicit_context))
        exact_goal_context: list[dict[str, Any]] = []
        for link in result.context_links:
            linked_goal = active_goal_by_id.get(str(link.link_id or ""))
            if (
                linked_goal is not None
                and (
                    not strict_goal_allowlist
                    or str(link.link_id or "") in allowed_goals
                )
                and linked_goal not in exact_goal_context
            ):
                exact_goal_context.append(linked_goal)
                continue
            link_title = _canonical_title(link.task_title)
            matches = active_goal_titles.get(link_title, []) if link_title else []
            if len(matches) == 1 and matches[0] not in exact_goal_context:
                exact_goal_context.append(matches[0])
        goal_lineage_targets: list[tuple[str, str]] = []
        for goal in exact_goal_context:
            for reference in goal.get("task_refs") or []:
                if not isinstance(reference, dict):
                    continue
                reference_type = str(reference.get("type") or "")
                reference_id = str(reference.get("id") or "")
                if (
                    reference_type == "candidate"
                    and reference_id in candidate_by_id
                    and (
                        not strict_allowlist
                        or ("candidate", reference_id) in allowed_existing
                    )
                ):
                    goal_lineage_targets.append(
                        _canonical_candidate_target(
                            reference_id,
                            candidate_by_id[reference_id],
                            task_by_id,
                        )
                    )
                elif (
                    reference_type == "task"
                    and reference_id in task_by_id
                    and (
                        not strict_allowlist
                        or ("task", reference_id) in allowed_existing
                    )
                ):
                    goal_lineage_targets.append((reference_type, reference_id))
        goal_lineage_targets = list(dict.fromkeys(goal_lineage_targets))
        active_candidates = [
            candidate_id
            for candidate_id, item in candidate_by_id.items()
            if str(item.get("status") or "") in {
                "pending", "ready", "confirmed", "active", "needs_clarification",
            }
            and (
                not strict_allowlist
                or ("candidate", candidate_id) in allowed_existing
            )
        ]

        resolutions: list[WorkIdentityResolution] = []
        independent_label = extract_explicit_independent_work_label(message.text)
        independent_marker = has_explicit_independent_work_marker(message.text)
        for index, event in enumerate(result.task_events):
            original_type = event.link_type
            original_id = event.link_id
            original_exact_ref = (
                str(original_type or ""),
                str(original_id or ""),
            )
            title = _canonical_title(event.task_description.title)
            exact_title_targets = title_targets.get(title, []) if title else []
            if event.work_relation == "independent_work":
                if event.link_type != "new_intent":
                    event.operation = "require_confirmation"
                    if "requires_human_confirmation" not in event.reason_codes:
                        event.reason_codes.append("requires_human_confirmation")
                    resolutions.append(_resolution(
                        index,
                        "invalid_independent_work_reference",
                        event,
                        original_type,
                        original_id,
                        "independent_work must start with new_intent",
                    ))
                    continue
                event.link_id = None
                resolutions.append(_resolution(
                    index,
                    "preserved_typed_independent_work",
                    event,
                    original_type,
                    original_id,
                    "model supplied explicit independent_work relation",
                ))
                continue
            if event.work_relation == "child_work":
                parent_type = str(event.parent_link_type or "")
                parent_id = str(event.parent_link_id or "")
                # The deterministic envelope may already have proved that the
                # supposedly "independent" clause is the pending work named by
                # this parent ID.  In that case a provider-created child is a
                # duplicate shell around the same work, not a new identity.
                # Exact envelope identity outranks the model's relation label.
                if (
                    parent_type in {"candidate", "task"}
                    and (parent_type, parent_id)
                    in matched_independent_existing
                ):
                    event.event_type = "update"
                    event.link_type = parent_type
                    event.link_id = parent_id
                    event.work_relation = "same_work"
                    event.parent_link_type = None
                    event.parent_link_id = None
                    reason_code = (
                        "existing_candidate_match"
                        if parent_type == "candidate"
                        else "existing_task_match"
                    )
                    if reason_code not in event.reason_codes:
                        event.reason_codes.append(reason_code)
                    resolutions.append(_resolution(
                        index,
                        "rebound_duplicate_child_to_exact_existing_work",
                        event,
                        original_type,
                        original_id,
                        (
                            "typed child parent is the exact existing work "
                            "proved for the explicit clause"
                        ),
                    ))
                    continue
                parent_exists = bool(
                    (
                        parent_type == "goal"
                        and parent_id in active_goal_by_id
                        and (
                            not strict_goal_allowlist
                            or parent_id in allowed_goals
                        )
                    )
                    or (
                        parent_type == "candidate"
                        and parent_id in candidate_by_id
                        and (
                            not strict_allowlist
                            or ("candidate", parent_id) in allowed_existing
                        )
                    )
                    or (
                        parent_type == "task"
                        and parent_id in task_by_id
                        and (
                            not strict_allowlist
                            or ("task", parent_id) in allowed_existing
                        )
                    )
                )
                event.link_type = "new_intent"
                event.link_id = None
                if not parent_exists:
                    event.operation = "require_confirmation"
                    if "requires_human_confirmation" not in event.reason_codes:
                        event.reason_codes.append("requires_human_confirmation")
                    outcome = "invalid_child_parent_unresolved"
                    evidence = "typed child_work parent does not exist in runtime state"
                else:
                    outcome = "preserved_typed_child_work"
                    evidence = "typed child_work has an exact runtime parent"
                resolutions.append(_resolution(
                    index,
                    outcome,
                    event,
                    original_type,
                    original_id,
                    evidence,
                ))
                continue
            if (
                event.link_type == "new_intent"
                and event.event_type == "create"
                and not _is_placeholder_title(event.task_description.title)
                and len(exact_title_targets) == 0
                and not independent_label
                and not independent_marker
                and not (
                    event.work_relation == "same_work"
                    and len(exact_goal_context) == 1
                )
                and (
                    event.formation_signal != "none"
                    or "explicit_task_request" in set(event.reason_codes)
                )
            ):
                # A typed create with a concrete, non-duplicate title owns its
                # lifecycle identity. A ContextLink only supplies context; it
                # must never turn explicit new work into an update of the sole
                # nearby candidate. This check deliberately precedes all
                # continuation/context fallback logic.
                resolutions.append(_resolution(
                    index,
                    "preserved_typed_new_work",
                    event,
                    original_type,
                    original_id,
                    "typed create plus concrete non-duplicate title",
                ))
                continue

            if (
                event.link_type == "new_intent"
                and event.work_relation == "same_work"
                and len(exact_goal_context) == 1
                and event.formation_signal in {"task_proposed", "task_confirmed"}
                and index < len(result.canonical_task_deltas)
                and isinstance(result.canonical_task_deltas[index], dict)
                and str(
                    result.canonical_task_deltas[index].get("link_type") or ""
                ) == "goal"
                and str(
                    result.canonical_task_deltas[index].get("link_id") or ""
                ) == str(exact_goal_context[0].get("id") or "")
            ):
                # Canonical TaskDelta carries the exact Goal ID; TaskEvent is
                # only a compatibility shell used to materialize the first
                # Candidate/Task for that Goal.  Do not force it back to an
                # unrelated top-level identity merely because the Goal has no
                # Candidate lineage yet.
                if "context_reference" not in event.reason_codes:
                    event.reason_codes.append("context_reference")
                resolutions.append(_resolution(
                    index,
                    "preserved_exact_goal_formation_shell",
                    event,
                    original_type,
                    original_id,
                    "canonical same_work formation has one exact Goal context",
                ))
                continue
            if (
                (
                    independent_label
                    and _matches_explicit_independent_label(
                        independent_label,
                        event.task_description.title,
                    )
                    and original_exact_ref not in matched_independent_existing
                )
                or (
                    independent_marker
                    and event.event_type == "create"
                    and event.link_type == "new_intent"
                    and "explicit_task_request" in set(event.reason_codes)
                )
            ):
                event.link_type = "new_intent"
                event.link_id = None
                resolutions.append(_resolution(
                    index, "preserved_explicit_new_work", event,
                    original_type, original_id,
                    "central semantic policy plus typed create evidence identified explicit independent work",
                ))
                continue
            if (
                (event.link_type == "candidate" and event.link_id in candidate_by_id)
                or (event.link_type == "task" and event.link_id in task_by_id)
            ):
                exact_ref = (str(event.link_type), str(event.link_id))
                if strict_allowlist and exact_ref not in allowed_existing:
                    event.operation = "require_confirmation"
                    event.reason_codes = list(dict.fromkeys([
                        *event.reason_codes,
                        "insufficient_evidence",
                        "requires_human_confirmation",
                    ]))
                    resolutions.append(_resolution(
                        index,
                        "rejected_unlisted_exact_reference",
                        event,
                        original_type,
                        original_id,
                        "runtime ID exists but is not eligible in this message identity envelope",
                    ))
                    continue
                if event.link_type == "candidate":
                    candidate = candidate_by_id[str(event.link_id)]
                    target = _canonical_candidate_target(
                        str(event.link_id),
                        candidate,
                        task_by_id,
                    )
                    if target[0] == "task":
                        event.link_type, event.link_id = target
                        if "existing_task_match" not in event.reason_codes:
                            event.reason_codes.append("existing_task_match")
                        resolutions.append(_resolution(
                            index,
                            "redirected_promoted_candidate_to_task",
                            event,
                            original_type,
                            original_id,
                            "exact candidate ID has deterministic merged_task_id lineage",
                        ))
                        continue
                    if "existing_candidate_match" not in event.reason_codes:
                        event.reason_codes.append("existing_candidate_match")
                elif "existing_task_match" not in event.reason_codes:
                    event.reason_codes.append("existing_task_match")
                resolutions.append(_resolution(
                    index, "preserved_exact_id", event, original_type, original_id,
                    "model supplied an exact runtime ID",
                ))
                continue

            exact_goal = active_goal_by_id.get(str(event.link_id or ""))
            if (
                exact_goal is not None
                and (
                    not strict_goal_allowlist
                    or str(event.link_id or "") in allowed_goals
                )
            ):
                # Some providers copy an exact Goal ID into the TaskDelta
                # candidate/task slot even though Goal is read-only. Preserve
                # the exact lineage, but project it to a new Candidate shell;
                # never persist the Goal ID as a fake Task ID.
                goal_title = str(exact_goal.get("goal") or "").strip()
                event.link_type = "new_intent"
                event.link_id = None
                if goal_title and _is_placeholder_title(
                    event.task_description.title
                ):
                    event.task_description.title = goal_title
                    if "title" not in event.affected_fields:
                        event.affected_fields.append("title")
                if goal_title and _is_placeholder_title(
                    event.task_description.objective
                ):
                    event.task_description.objective = goal_title
                if "context_reference" not in event.reason_codes:
                    event.reason_codes.append("context_reference")
                resolutions.append(_resolution(
                    index,
                    "projected_exact_goal_reference_to_new_intent",
                    event,
                    original_type,
                    original_id,
                    "model link_id exactly matched active Goal ID",
                ))
                continue

            target: tuple[str, str] | None = None
            evidence = ""
            if len(exact_title_targets) == 1:
                target = exact_title_targets[0]
                evidence = "unique exact canonical title"
            elif len(goal_lineage_targets) == 1:
                target = goal_lineage_targets[0]
                evidence = "unique exact Goal lineage"
            elif len(explicit_context) == 1:
                target = explicit_context[0]
                evidence = "unique exact context link"
            elif len(active_candidates) == 1 and _CONTINUATION.search(message.text):
                target = ("candidate", active_candidates[0])
                evidence = "sole active candidate plus explicit continuation marker"

            if target is None:
                if (
                    event.link_type == "new_intent"
                    and len(exact_goal_context) == 1
                    and _is_placeholder_title(event.task_description.title)
                    and (
                        event.formation_signal != "none"
                        or any(
                            item.intent_type == "assign"
                            for item in result.collaboration_intents
                        )
                    )
                ):
                    # Goal state remains read-only context for TaskDelta. An
                    # exact ContextLink title may only seed Candidate identity;
                    # it cannot copy facts, choose policy, or perform a fuzzy
                    # merge.
                    goal_title = str(exact_goal_context[0].get("goal") or "").strip()
                    if goal_title:
                        event.task_description.title = goal_title
                        if _is_placeholder_title(event.task_description.objective):
                            event.task_description.objective = goal_title
                        if "title" not in event.affected_fields:
                            event.affected_fields.append("title")
                        resolutions.append(_resolution(
                            index,
                            "seeded_from_exact_goal_context",
                            event,
                            original_type,
                            original_id,
                            "unique exact ContextLink title matched active Goal",
                        ))
                        continue
                outcome = (
                    "invalid_reference_unresolved"
                    if original_type != "new_intent" and original_id
                    else "new_or_ambiguous"
                )
                if outcome == "invalid_reference_unresolved":
                    event.operation = "require_confirmation"
                    if "requires_human_confirmation" not in event.reason_codes:
                        event.reason_codes.append("requires_human_confirmation")
                resolutions.append(_resolution(
                    index, outcome, event, original_type, original_id,
                    "no lossless identity binding available",
                ))
                continue

            event.link_type, event.link_id = target
            if event.link_type == "candidate" and event.operation == "commit_update":
                event.operation = "require_confirmation"
            if "existing_candidate_match" not in event.reason_codes and target[0] == "candidate":
                event.reason_codes.append("existing_candidate_match")
            if "existing_task_match" not in event.reason_codes and target[0] == "task":
                event.reason_codes.append("existing_task_match")
            resolutions.append(_resolution(
                index, "bound_existing_work", event, original_type, original_id, evidence,
            ))
        return resolutions


def _resolution(
    index: int,
    outcome: str,
    event: Any,
    original_type: str,
    original_id: str | None,
    evidence: str,
) -> WorkIdentityResolution:
    return WorkIdentityResolution(
        event_index=index,
        outcome=outcome,
        original_link_type=original_type,
        original_link_id=original_id,
        resolved_link_type=event.link_type,
        resolved_link_id=event.link_id,
        work_relation=event.work_relation,
        parent_link_type=event.parent_link_type,
        parent_link_id=event.parent_link_id,
        evidence=evidence,
    )


def _candidate_title(candidate: dict[str, Any]) -> str:
    event = candidate.get("event")
    if isinstance(event, dict):
        description = event.get("task_description")
        if isinstance(description, dict):
            title = _canonical_title(description.get("title"))
            if title:
                return title
    return _canonical_title(candidate.get("title"))


def _delta_evidence_message_ids(delta: dict[str, Any]) -> set[str]:
    evidence = {
        str(item)
        for item in delta.get("evidence_message_ids") or []
        if str(item or "").strip()
    }
    for operation in delta.get("field_ops") or []:
        if not isinstance(operation, dict):
            continue
        evidence.update(
            str(item)
            for item in operation.get("evidence_message_ids") or []
            if str(item or "").strip()
        )
    return evidence


def _runtime_evidence_message_ids(record: dict[str, Any]) -> set[str]:
    """Read persisted provenance only; never derive identity from prose."""

    evidence = {
        str(item)
        for item in record.get("evidence_message_ids") or []
        if str(item or "").strip()
    }
    event = record.get("event")
    if isinstance(event, dict):
        evidence.update(
            str(item)
            for item in event.get("evidence_message_ids") or []
            if str(item or "").strip()
        )
    for key in ("source_message_id", "anchor_message_id", "message_id"):
        value = str(record.get(key) or "").strip()
        if value:
            evidence.add(value)
    return evidence


def _canonical_candidate_target(
    candidate_id: str,
    candidate: dict[str, Any],
    task_by_id: dict[str, dict[str, Any]],
) -> tuple[str, str]:
    """Follow an exact, persisted Candidate -> Task promotion lineage."""

    if str(candidate.get("status") or "") == "merged":
        task_id = str(
            candidate.get("merged_task_id")
            or candidate.get("target_task_id")
            or ""
        ).strip()
        if task_id and task_id in task_by_id:
            return "task", task_id
    return "candidate", candidate_id


def _canonical_title(value: Any) -> str:
    text = str(value or "").strip().casefold()
    if not text or text == "未命名任务":
        return ""
    return re.sub(r"[\s\-_—–，。；;:：/（）()【】\[\]]+", "", text)


def _is_placeholder_title(value: Any) -> bool:
    return str(value or "").strip() in {"", "未命名任务", "当前任务", "任务"}


def _matches_explicit_independent_label(label: str, title: Any) -> bool:
    canonical_label = _canonical_title(label)
    canonical_event_title = _canonical_title(title)
    if not canonical_label or not canonical_event_title:
        return False
    return bool(
        canonical_label == canonical_event_title
        or canonical_label in canonical_event_title
        or canonical_event_title in canonical_label
    )


__all__ = ["WorkIdentityResolution", "WorkIdentityResolver"]
