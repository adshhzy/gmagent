"""Host-side HTTP bridge for participant drafts; no language interpretation.

The caller supplies authenticated IMMessageEvents and durably tracks message IDs,
receipts and generic-fallback dispatch. This client never calls the old v2 route,
retries a business POST, delivers an outbox item or creates an external group.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import time
from typing import Any, Literal
from urllib.parse import quote

import httpx

from ..integration_schema import IMMessageEvent


class FormationProtocolError(ValueError):
    pass


@dataclass(frozen=True)
class FormationOutcome:
    disposition: Literal["pending", "handled", "unhandled", "discarded", "failed"]
    receipt_id: str | None
    response: dict[str, Any]
    request_ms: float

    @property
    def allow_generic_fallback(self) -> bool:
        return self.disposition == "unhandled"

    @property
    def result(self) -> dict[str, Any] | None:
        return self.response.get("result") if "receiptId" in self.response else self.response


def classify_response(body: dict[str, Any], request_ms: float = 0) -> FormationOutcome:
    """Only an explicit, final handled=false permits host generic fallback."""
    receipt_id = body.get("receiptId")
    result = body
    if receipt_id is not None:
        if not isinstance(receipt_id, str) or not receipt_id:
            raise FormationProtocolError("invalid_receipt_id")
        state = body.get("status")
        if state in {"queued", "processing"}:
            return FormationOutcome("pending", receipt_id, body, request_ms)
        if state == "failed":
            return FormationOutcome("failed", receipt_id, body, request_ms)
        if state in {"superseded", "cancelled"}:
            return FormationOutcome("discarded", receipt_id, body, request_ms)
        if state != "completed":
            raise FormationProtocolError("unknown_receipt_status")
        result = body.get("result")
    if not isinstance(result, dict):
        raise FormationProtocolError("missing_final_result")
    if result.get("discarded") is True:
        disposition = "discarded"
    elif result.get("handled") is True:
        disposition = "handled"
    elif result.get("handled") is False:
        disposition = "unhandled"
    else:
        raise FormationProtocolError("missing_handled_boolean")
    return FormationOutcome(disposition, receipt_id, body, request_ms)


class FormationIMClient:
    """Use one host-owned authenticated httpx client, connected to a private BFF.

    HTTP/transport/protocol errors propagate and MUST NOT trigger generic fallback.
    A pending timeout retains its receipt ID; recover with resume/wait, not a new ID.
    """

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def _request(self, method: str, path: str, **kwargs) -> FormationOutcome:
        started = time.perf_counter()
        response = await self.client.request(method, path, **kwargs)
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise FormationProtocolError("response_not_object")
        outcome = classify_response(body, (time.perf_counter() - started) * 1000)
        if response.status_code == 202 and not outcome.receipt_id:
            raise FormationProtocolError("accepted_without_receipt")
        return outcome

    async def submit(self, event: IMMessageEvent, *, wait: bool = False) -> FormationOutcome:
        return await self._request(
            "POST", "/api/v1/special-scenarios/group-formation/events",
            params={"fallbackToCore": "false", "wait": str(wait).lower()},
            json=event.model_dump(mode="json", by_alias=True),
        )

    async def resume(self, receipt_id: str) -> FormationOutcome:
        outcome = await self._request("GET", f"/api/v1/im/events/{quote(receipt_id, safe='')}")
        if outcome.receipt_id != receipt_id:
            raise FormationProtocolError("receipt_id_mismatch")
        return outcome

    async def wait(self, outcome: FormationOutcome, *, timeout: float = 30,
                   poll_interval: float = 0.1) -> FormationOutcome:
        deadline = time.monotonic() + max(0, timeout)
        while outcome.disposition == "pending":
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return outcome
            await asyncio.sleep(min(max(0.01, poll_interval), remaining))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return outcome
            try:
                outcome = await asyncio.wait_for(self.resume(outcome.receipt_id), remaining)
            except TimeoutError:
                return outcome
        return outcome

    async def candidates(self, draft_id: str, *, group_key: str, requester_id: str,
                         kind: Literal["human", "agent"] = "human") -> dict:
        response = await self.client.get(
            f"/api/v1/special-scenarios/group-formation/drafts/{quote(draft_id, safe='')}/candidates",
            params={"groupKey": group_key, "requesterId": requester_id, "kind": kind},
        )
        response.raise_for_status()
        return response.json()

    async def edit(self, draft_id: str, command: dict, *, group_key: str,
                   requester_id: str) -> FormationOutcome:
        # Forward the explicit button command intact. No inferred members/counts.
        return await self._request(
            "POST", f"/api/v1/special-scenarios/group-formation/drafts/{quote(draft_id, safe='')}/actions",
            params={"groupKey": group_key, "requesterId": requester_id}, json=command,
        )
