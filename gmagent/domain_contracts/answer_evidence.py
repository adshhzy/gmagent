"""Model-authored answer scope, not certification of the prose's truthfulness."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class ContextAnswerEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["provided_context"]
    message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class UnverifiedAnswerEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["unverified"]


AnswerEvidence = Annotated[
    ContextAnswerEvidence | UnverifiedAnswerEvidence, Field(discriminator="mode"),
]
ANSWER_EVIDENCE_SCHEMA = {"anyOf": [
    ContextAnswerEvidence.model_json_schema(), UnverifiedAnswerEvidence.model_json_schema(),
]}
