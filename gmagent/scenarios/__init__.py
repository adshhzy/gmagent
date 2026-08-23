"""Versioned SOP and interactive orchestration for special office scenarios.

The framework intentionally has no dependency on the intent-recognition engine.
SOP runs and interactive child modules keep independent state models behind a
shared registry, gateway and projection contract.
"""

from .contracts import (
    ApprovalDecisionRequest,
    CreateScenarioScheduleRequest,
    ParticipantResultRequest,
    PublishResultRequest,
    ScenarioExecutionEventRequest,
    ScenarioRun,
    StartScenarioRunRequest,
    StartScenarioRunResponse,
    SynthesisResultRequest,
)
from .scheduler import ScenarioScheduler
from .execution import ScenarioExecutionBridge, compile_scenario_execution_plan
from .service import ScenarioService
from .module_runtime import (
    ScenarioClaim,
    ScenarioDispatchResult,
    ScenarioDispatchContext,
    ScenarioInstanceProjection,
    ScenarioModuleDescriptor,
    ScenarioModuleRegistry,
    SpecialScenarioGateway,
)
from .status_collection_module import (
    HTTPScenarioCommandClient,
    ScenarioCommandClient,
    StatusCollectionScenarioModule,
)
from .status_collection_trigger import CompactStatusTriggerInterpreter

__all__ = [
    "ApprovalDecisionRequest",
    "CreateScenarioScheduleRequest",
    "ParticipantResultRequest",
    "PublishResultRequest",
    "ScenarioRun",
    "ScenarioClaim",
    "ScenarioDispatchContext",
    "ScenarioDispatchResult",
    "ScenarioInstanceProjection",
    "ScenarioModuleDescriptor",
    "ScenarioModuleRegistry",
    "ScenarioScheduler",
    "ScenarioExecutionBridge",
    "ScenarioExecutionEventRequest",
    "ScenarioService",
    "SpecialScenarioGateway",
    "HTTPScenarioCommandClient",
    "ScenarioCommandClient",
    "StatusCollectionScenarioModule",
    "CompactStatusTriggerInterpreter",
    "StartScenarioRunRequest",
    "StartScenarioRunResponse",
    "SynthesisResultRequest",
    "compile_scenario_execution_plan",
]
