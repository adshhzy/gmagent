"""Read-only real recommendation adapter for isolated conversation diagnostics.

No session store, provisioning adapter or host service is constructed. The only
external side effect is the explicitly requested model call. The JSON catalog
is read-only and its hash is retained for reproducibility.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import time

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.llm_interpreter import GroupFormationLLMInterpreter
from gmagent.group_formation.participant_agents import ParticipantAgentResolver
from gmagent.group_formation.service import DEFAULT_DIRECTORY_PATH, GroupFormationService
from scripts.evaluate_participant_operations import extract_usage


class RecordingInterpreter(GroupFormationLLMInterpreter):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.observations = []

    async def interpret_request(self, **kwargs):
        started = time.perf_counter()
        row = {"model": self.model, "provider": None, "returned": False,
               "usedMock": None, "errorType": None}
        try:
            result, meta = await super().interpret_request(**kwargs)
            row.update(returned=True, provider=meta.get("provider"),
                       model=meta.get("model", self.model),
                       usedMock=meta.get("usedMock", meta.get("used_mock")))
            row.update(extract_usage(meta))
            return result, meta
        except BaseException as exc:
            row["errorType"] = type(exc).__name__
            row.update(extract_usage(getattr(exc, "response_meta", {})))
            raise
        finally:
            row["latencyMs"] = round((time.perf_counter() - started) * 1000, 3)
            self.observations.append(row)


class EvaluationLiveAgentResolver(ParticipantAgentResolver):
    def __init__(self, *, model=None):
        path = Path(os.getenv("GM_AGENT_DIRECTORY_PATH", str(DEFAULT_DIRECTORY_PATH))).resolve()
        interpreter = RecordingInterpreter(model=model)
        super().__init__(GroupFormationService(JsonAgentDirectory(path), store=None,
                                              language_interpreter=interpreter))
        self.calls = 0
        self.records = []
        self.catalog_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()

    async def recommend(self, context, purpose, maximum, **kwargs):
        if kwargs.get("force_mock"):
            raise ValueError("real recommendation diagnostics cannot request mock understanding")
        self.calls += 1
        before = len(self.service.language_interpreter.observations)
        started = time.perf_counter()
        result = await super().recommend(context, purpose, maximum, **kwargs)
        self.records.append({
            "messageId": context.message_id,
            "purpose": purpose,
            "maximum": maximum,
            "targetCount": kwargs.get("target_count"),
            "reuseBrief": bool(kwargs.get("reuse_brief")),
            "catalogSha256": self.catalog_sha256,
            "latencyMs": round((time.perf_counter() - started) * 1000, 3),
            "status": result.status if result else "unavailable",
            "proposalCounts": [len(item.agents) for item in result.recommendations] if result else [],
            "modelCalls": self.service.language_interpreter.observations[before:],
            "interpretationTrace": result.brief.interpretation_trace.model_dump(mode="json", by_alias=True)
                                   if result else None,
        })
        return result
