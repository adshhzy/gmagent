from gmagent.memory_source_resolver import resolve_memory_sources
from gmagent.orchestration_contract import OrchestrationIntentEvaluationRequest
from gmagent.orchestration_evaluation_service import (
    _decide_execution_policy,
    _is_sole_agent_channel_information_query,
    _resolve_generic_agent_vocative,
    _select_context_requirement,
)


def _event(text: str):
    return OrchestrationIntentEvaluationRequest(
        event={
            "eventId": "event-source-1",
            "conversation": {"id": "channel-current", "name": "current"},
            "messageId": "post-source-1",
            "sender": {"id": "alice", "displayName": "Alice", "actorType": "human"},
            "content": {"text": text, "mentions": []},
        },
        members=[],
        routing_hints={"noMentionSchedulingEnabled": True},
    ).event


def test_named_channel_with_group_word_is_not_truncated() -> None:
    result = resolve_memory_sources(
        "\u4ece\u8de8\u7fa4\u6e90\u7fa4-123\u7fa4\u804a\u91cc\u67e5\u4e00\u4e0b\u6280\u672f\u9009\u578b"
    )

    assert result.source_scope == "channel"
    assert result.channel_names == ("\u8de8\u7fa4\u6e90\u7fa4-123",)


def test_quoted_natural_channel_reference_is_resolved() -> None:
    result = resolve_memory_sources(
        "\u7ed9\u6211\u5728\u201c\u7535\u5b50\u5c4f\u201d\u8fd9\u4e2a\u7fa4\u91cc\u7528\u6237\u63d0\u5230\u7684\u4e0a\u7ebf\u89c4\u8303"
    )

    assert result.source_scope == "channel"
    assert result.channel_names == ("\u7535\u5b50\u5c4f",)


def test_terminal_demonstrative_is_not_part_of_channel_name() -> None:
    for text in (
        "\u4f60\u5728\u7535\u5b50\u5c4f\u90a3\u4e2a\u7fa4\u91cc\u804a\u4e86\u4ec0\u4e48",
        "\u67e5\u4e00\u4e0b\u7535\u5b50\u5c4f\u8fd9\u4e2a\u7fa4\u804a\u91cc\u7684\u6280\u672f\u9009\u578b",
        "\u4ece\u7535\u5b50\u5c4f\u8fd9\u8fb9\u7fa4\u91cc\u627e\u4e0a\u7ebf\u89c4\u8303",
    ):
        result = resolve_memory_sources(text)
        assert result.channel_names == ("\u7535\u5b50\u5c4f",)


def test_legitimate_channel_name_is_not_over_stripped() -> None:
    result = resolve_memory_sources("\u4ece\u8fd9\u4e2a\u4e16\u754c\u7fa4\u91cc\u67e5\u627e\u8bb0\u5f55")
    assert result.channel_names == ("\u8fd9\u4e2a\u4e16\u754c",)


def test_named_channel_and_requester_direct_message_form_a_union() -> None:
    text = (
        "\u6c47\u603b\u5728\u8de8\u7fa4\u6e90\u7fa4-123\u7fa4\u804a\u548c"
        "\u6211\u5728\u79c1\u804a\u91cc\u544a\u8bc9\u4f60\u7684\u8fdb\u5c55"
    )
    result = resolve_memory_sources(text)
    requirement = _select_context_requirement(_event(text), {})

    assert result.source_scope == "channel_and_direct"
    assert result.channel_names == ("\u8de8\u7fa4\u6e90\u7fa4-123",)
    assert requirement.retrieval_strategy == "cross_only"
    assert requirement.source_scope == "channel_and_direct"
    assert requirement.source_channel_names == ["\u8de8\u7fa4\u6e90\u7fa4-123"]


def test_explicit_all_groups_excluding_direct_is_group_only() -> None:
    result = resolve_memory_sources(
        "\u6c47\u603b\u4f60\u6240\u5728\u7684\u6240\u6709\u7fa4\u804a\uff0c\u4e0d\u8981\u79c1\u804a\u91cc\u7684\u5185\u5bb9"
    )

    assert result.source_scope == "channel"
    assert result.channel_names == ()


def test_product_request_containing_direct_chat_is_not_a_memory_source() -> None:
    result = resolve_memory_sources(
        "\u5f00\u53d1\u4e00\u4e2a\u79c1\u804a\u529f\u80fd\uff0c\u5e76\u8865\u5145\u5355\u5143\u6d4b\u8bd5"
    )

    assert result.source_scope == "auto"
    assert not result.explicit_direct_source


def test_product_request_containing_cross_channel_is_not_a_memory_source() -> None:
    result = resolve_memory_sources(
        "\u5b9e\u73b0\u8de8\u7fa4\u68c0\u7d22\u80fd\u529b\uff0c\u5e76\u8865\u5145\u63a5\u53e3\u6d4b\u8bd5"
    )

    assert result.source_scope == "auto"
    assert not result.explicit_channel_source


def test_source_words_do_not_override_a_skip_execution_decision() -> None:
    request = OrchestrationIntentEvaluationRequest(
        event=_event(
            "\u79c1\u804a\u91cc\u548c\u7535\u5b50\u5c4f\u7fa4\u804a\u91cc\u90fd\u6709\u6d88\u606f"
        ),
        members=[],
        routing_hints={"noMentionSchedulingEnabled": True},
    )
    decision, execution_kind = _decide_execution_policy(
        request=request,
        intent={},
        safety=None,
        model_execution_decision={
            "action": "skip",
            "kind": "none",
            "reason_codes": ["model_skip"],
            "confidence": 0.99,
        },
        prefilter=None,
        routing=None,
    )

    assert decision.execution_action == "skip"
    assert execution_kind == "none"


def _sole_agent_request(text: str, *, agent_count: int = 1):
    members = [
        {
            "id": f"bot-{index}",
            "displayName": f"Agent {index}",
            "actorType": "agent",
            "metadata": {"enabled": True},
        }
        for index in range(agent_count)
    ]
    return OrchestrationIntentEvaluationRequest(
        event={
            "eventId": "event-route-1",
            "conversation": {"id": "channel-current", "name": "current"},
            "messageId": "post-route-1",
            "sender": {"id": "alice", "displayName": "Alice", "actorType": "human"},
            "content": {"text": text, "mentions": []},
        },
        members=members,
        routing_hints={"noMentionSchedulingEnabled": True},
    )


def test_generic_agent_vocative_selects_only_eligible_agent() -> None:
    resolved = _resolve_generic_agent_vocative(
        _sole_agent_request("Agent, \u6765\u544a\u8bc9\u6211\u4e00\u4e0b")
    )
    assert resolved.matched is True
    assert resolved.agent_ids == ("bot-0",)
    assert resolved.routing_source == "generic_agent_vocative"


def test_generic_agent_vocative_does_not_guess_in_multi_agent_channel() -> None:
    resolved = _resolve_generic_agent_vocative(
        _sole_agent_request("Agent, \u6765\u544a\u8bc9\u6211\u4e00\u4e0b", agent_count=2)
    )
    assert resolved.matched is False


def test_current_channel_information_query_has_narrow_sole_agent_lane() -> None:
    request = _sole_agent_request("\u8fd9\u4e2a\u7fa4\u662f\u5e72\u561b\u7684？")
    intent = {
        "message_acts": [{
            "semantic_kind": "informational_query",
            "requested_effect": "read_only",
        }]
    }
    assert _is_sole_agent_channel_information_query(request, intent) is True
    assert _is_sole_agent_channel_information_query(
        _sole_agent_request("\u4eca\u5929\u5929\u6c14\u4e0d\u9519"), intent
    ) is False
    assert _is_sole_agent_channel_information_query(
        _sole_agent_request("\u8fd9\u4e2a\u7fa4\u662f\u5e72\u561b\u7684？", agent_count=2), intent
    ) is False
