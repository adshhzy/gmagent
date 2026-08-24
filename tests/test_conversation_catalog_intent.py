import pytest

from gmagent.conversation_catalog_intent import (
    detect_agent_conversation_catalog_intent,
)
from gmagent.orchestration_evaluation_service import _select_context_requirement
from tests.test_orchestration_intent_api import _request


@pytest.mark.parametrize(
    "text",
    [
        "@copywriter 你加了哪些群聊",
        "你加了什么群",
        "你加入了哪几个频道",
        "列出你所在的群聊清单",
        "列一下你所在的群",
        "你都加了啥群",
        "项目助手目前参与了哪些讨论组",
        "which channels have you joined",
    ],
)
def test_detects_agent_conversation_catalog_queries(text: str) -> None:
    result = detect_agent_conversation_catalog_intent(text)
    assert result.kind == "agent_conversation_catalog"
    assert result.confidence >= 0.95


@pytest.mark.parametrize(
    "text",
    [
        "你在电子屏群聊了什么",
        "哪些群聊在讨论电子屏",
        "把我加入电子屏群",
        "群里现在有什么消息",
        "我加了哪些需求",
    ],
)
def test_does_not_capture_other_channel_intents(text: str) -> None:
    assert detect_agent_conversation_catalog_intent(text).kind == "none"


def test_catalog_intent_deterministically_overrides_model_current_scope() -> None:
    request = _request("@copywriter 你加了什么群聊")
    requirement = _select_context_requirement(
        request.event,
        {
            "context_requirement": {
                "retrieval_scope": "current_scope",
                "retrieval_strategy": "current_only",
                "query_class": "current_conversation",
            }
        },
    )
    assert requirement.retrieval_scope == "cross_channel"
    assert requirement.retrieval_strategy == "cross_only"
    assert requirement.source_scope == "channel"
    assert requirement.query_class == "agent_conversation_catalog"
    assert requirement.query_type == "conversation_catalog_lookup"
    assert requirement.expected_evidence == "conversation_membership"
