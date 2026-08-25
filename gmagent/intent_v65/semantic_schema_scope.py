from __future__ import annotations

"""Constrain semantic identity fields to runtime-owned work identifiers."""

from copy import deepcopy
from typing import Any

from .contracts import V65_INTENT_OUTPUT_SCHEMA
from .semantic_identity_schema import runtime_work_ids, typed_id_constraint
from .semantic_operation_schema import constrain_scalar_cardinality


def scoped_semantic_schema(payload: dict[str, Any]) -> dict[str, Any]:
    """Make invented or empty existing-work references unrepresentable.

    The scope is derived only from the structured work index.  It does not
    interpret message text or choose whether a TaskDelta should exist.
    """

    schema = deepcopy(V65_INTENT_OUTPUT_SCHEMA)
    observation = schema["properties"]["message_results"]["items"]
    delta = observation["properties"]["task_deltas"]["items"]
    constrain_scalar_cardinality(delta["properties"]["field_ops"])
    context_links = observation["properties"]["context_links"]
    work_ids = runtime_work_ids(payload)
    existing_ids = [
        *work_ids["candidate"],
        *work_ids["task"],
    ]

    delta_properties = delta["properties"]
    if not existing_ids:
        delta_properties["link_type"]["enum"] = ["new_intent"]
        delta_properties["link_id"]["enum"] = [None]
        delta_properties["event_type"]["enum"] = ["create"]
        delta_properties["work_relation"]["enum"] = ["independent_work"]
    else:
        delta_properties["link_type"]["enum"] = [
            "new_intent",
            *(["candidate"] if work_ids["candidate"] else []),
            *(["task"] if work_ids["task"] else []),
        ]
        delta_properties["link_id"]["enum"] = [None, *existing_ids]
        delta["allOf"] = [
            typed_id_constraint("new_intent", [None], create=True),
            *(
                [typed_id_constraint("candidate", work_ids["candidate"])]
                if work_ids["candidate"] else []
            ),
            *(
                [typed_id_constraint("task", work_ids["task"])]
                if work_ids["task"] else []
            ),
        ]

    all_context_ids = [
        *work_ids["goal"],
        *work_ids["candidate"],
        *work_ids["task"],
    ]
    if not all_context_ids:
        context_links["maxItems"] = 0
    else:
        context_item = context_links["items"]
        available_types = [
            work_type for work_type in ("goal", "candidate", "task")
            if work_ids[work_type]
        ]
        context_item["properties"]["link_type"]["enum"] = available_types
        context_item["properties"]["link_id"]["enum"] = all_context_ids
        context_item["allOf"] = [
            typed_id_constraint(work_type, work_ids[work_type])
            for work_type in available_types
        ]
    return schema
__all__ = ["scoped_semantic_schema"]
