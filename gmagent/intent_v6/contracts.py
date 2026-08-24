"""V6.4 test/snapshot compatibility exports; no production implementation."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..domain_contracts import *  # noqa: F403
from ..domain_contracts import UnifiedMessageObservationV6
from ..intent_v65.contracts import *  # noqa: F403
from ..intent_v65.contracts import V65_INTENT_OUTPUT_SCHEMA


class UnifiedIntentBatchV6(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["6.0"] = "6.0"
    message_results: list[UnifiedMessageObservationV6]
    invalid_message_results: list[dict[str, Any]] = Field(
        default_factory=list, exclude=True,
    )


# Historical consumers can inspect the old name, but V6.5 production never
# sends this schema to a Provider.
V6_INTENT_OUTPUT_SCHEMA = V65_INTENT_OUTPUT_SCHEMA
