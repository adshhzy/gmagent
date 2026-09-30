from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Principal(Contract):
    tenant_id: str
    user_id: str
    groups: list[str]
    scope_version: str = "1"
    actor_id: str | None = None


class Message(Contract):
    id: str
    revision: str
    author: str
    author_id: str | None = None
    text: str = Field(max_length=24000)
    timestamp: str = ""
    reply_to: str | None = None
    deleted: bool = False


class Fact(Contract):
    id: str
    text: str
    source_ids: list[str]


class Snapshot(Contract):
    group_id: str
    scope: str
    acl_version: str
    cursor: str
    gm_version: str = "unavailable"
    covered_through: str | None = None
    messages: list[Message] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_messages(self):
        if len({m.id for m in self.messages}) != len(self.messages):
            raise ValueError("duplicate message IDs")
        available = {m.id for m in self.messages if not m.deleted}
        if any(not f.source_ids or not set(f.source_ids) <= available for f in self.facts):
            raise ValueError("facts must have accessible sources")
        return self


class SessionCreate(Contract):
    group_id: str = Field(min_length=1, max_length=512)
    composer_id: str = Field(min_length=1, max_length=160)


Requirement = Annotated[str, Field(min_length=1, max_length=500)]


class WorkspaceSave(Contract):
    workspace_revision: int = Field(ge=0)
    editor_text: str = Field(default="", max_length=12000)
    instruction: str = Field(default="", max_length=2000)
    mode: Literal["polish", "compose"] = "compose"
    research: bool = False
    target_ids: list[str] = Field(default_factory=list, max_length=12)
    requirements: list[Requirement] = Field(default_factory=list, max_length=24)

    @model_validator(mode="after")
    def valid_workspace(self):
        if len(set(self.target_ids)) != len(self.target_ids):
            raise ValueError("duplicate targets")
        if any(not item.strip() for item in self.requirements):
            raise ValueError("requirements cannot be blank")
        return self


class VersionSelection(Contract):
    workspace_revision: int = Field(ge=0)
    run_id: str = Field(min_length=1, max_length=160)
    variant_id: str | None = Field(default=None, max_length=80)
    composer_revision: int = Field(ge=0)


class RunRequest(Contract):
    request_id: str = Field(min_length=1, max_length=160)
    base_revision: int = Field(ge=0)
    mode: Literal["polish", "compose"]
    draft: str = Field(default="", max_length=12000)
    instruction: str = Field(default="", max_length=2000)
    target_ids: list[str] = Field(default_factory=list, max_length=12)
    composer_revision: int = Field(ge=0)
    research: bool = False
    refresh_research: bool = False
    base_run_id: str | None = Field(default=None, max_length=160)
    base_variant_id: str | None = Field(default=None, max_length=80)
    # None preserves the legacy accumulating-instructions contract. A supplied
    # list is the user's full current list, including [] to clear that list.
    requirements: list[Requirement] | None = Field(default=None, max_length=24)

    @model_validator(mode="after")
    def valid_draft(self):
        if self.requirements is not None and any(not item.strip() for item in self.requirements):
            raise ValueError("requirements cannot be blank")
        if self.base_variant_id and not self.base_run_id:
            raise ValueError("base_variant_id requires base_run_id")
        if self.refresh_research and not self.research:
            raise ValueError("refresh_research requires research")
        if self.mode == "polish" and not self.draft.strip():
            raise ValueError("润色需要原稿")
        if len(set(self.target_ids)) != len(self.target_ids):
            raise ValueError("duplicate targets")
        return self


class Evidence(Contract):
    message_id: str
    revision: str
    quote: str = Field(min_length=1, max_length=2000)


class WebEvidence(Contract):
    source_id: str
    quote: str = Field(min_length=1, max_length=2000)
    claim: str = Field(min_length=1, max_length=3000)


class SearchPlan(Contract):
    action: Literal["search", "reuse", "skip", "clarify"]
    queries: list[str] = Field(default_factory=list, max_length=2)
    freshness: Literal["any", "day", "week", "month", "year"] = "any"
    reason: str = Field(min_length=1, max_length=500)
    question: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def consistent(self):
        if self.action == "search" and (not self.queries or any(not q.strip() or len(q) > 200 for q in self.queries)):
            raise ValueError("search requires 1-2 queries of at most 200 characters")
        if self.action != "search" and self.queries:
            raise ValueError("only search may contain queries")
        if (self.action == "clarify") != bool(self.question.strip()):
            raise ValueError("only clarify requires a question")
        return self


class ReplyVariant(Contract):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    label: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=12000)
    difference: str = Field(default="", max_length=500)
    evidence: list[Evidence] = Field(default_factory=list, max_length=30)
    web_evidence: list[WebEvidence] = Field(default_factory=list, max_length=12)


class Proposal(Contract):
    status: Literal["draft", "needs_input", "needs_context"]
    text: str = Field(default="", max_length=12000)
    reply_to: list[str] = Field(default_factory=list, max_length=12)
    evidence: list[Evidence] = Field(default_factory=list, max_length=30)
    question: str = Field(default="", max_length=1000)
    needed_ids: list[str] = Field(default_factory=list, max_length=12)
    web_evidence: list[WebEvidence] = Field(default_factory=list, max_length=12)
    variants: list[ReplyVariant] = Field(default_factory=list, max_length=3)
    editor_note: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def consistent_status(self):
        if len({v.id for v in self.variants}) != len(self.variants) or any(v.id == "primary" for v in self.variants):
            raise ValueError("variant IDs must be unique and not primary")
        if self.status != "draft" and self.variants:
            raise ValueError("only drafts may have variants")
        if self.status == "draft" and (not self.text.strip() or self.question or self.needed_ids):
            raise ValueError("draft requires text and no question or lookup")
        if self.status == "needs_input" and (not self.question.strip() or self.text or self.needed_ids):
            raise ValueError("needs_input requires a question, not a draft")
        if self.status == "needs_context" and (not self.needed_ids or self.text):
            raise ValueError("needs_context requires IDs, not a draft")
        return self


class Audit(Contract):
    passed: bool
    violations: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def consistent(self):
        if self.passed == bool(self.violations):
            raise ValueError("audit flag and violations disagree")
        return self


class Preflight(Contract):
    composer_revision: int = Field(ge=0)
    variant_id: str | None = Field(default=None, max_length=80)
    binding_token: str | None = Field(default=None, min_length=1, max_length=160)


class Feedback(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    kind: Literal["inserted", "undone", "sent"]
    message_id: str | None = None
