from gmagent.agent_addressing import resolve_agent_addressing
from gmagent.integration_schema import ActorRef

PROJECT = "\u9879\u76ee\u52a9\u624b"
PROJECT_ALIAS = "\u9879\u76ee\u52a9\u7406"
COPY = "\u6587\u6848\u52a9\u624b"


def _members() -> list[ActorRef]:
    return [
        ActorRef(id="project-bot", displayName=PROJECT, actorType="agent", metadata={"enabled": True, "aliases": [PROJECT_ALIAS, "zqq_hermes"], "execution": {"agent_id": "project-agent", "agent_name": PROJECT}}),
        ActorRef(id="copy-bot", displayName=COPY, actorType="agent", metadata={"enabled": True, "execution": {"agent_id": "copy-agent"}}),
    ]


def test_resolves_at_start_with_or_without_punctuation() -> None:
    texts = (PROJECT + "\uff0c\u5e2e\u5fd9\u770b\u770b", "@" + PROJECT + "\u5e2e\u5fd9\u770b\u770b", "\uff08" + PROJECT + "\uff09\u8bf7\u56de\u7b54")
    for text in texts:
        result = resolve_agent_addressing(text, _members())
        assert result.matched, text
        assert result.agent_ids == ("project-agent",)
        assert result.relation == "direct_address"


def test_resolves_in_middle_without_separator() -> None:
    texts = ("\u8fd9\u4e2a\u4e8b\u60c5\u8ba9" + PROJECT + "\u5904\u7406", "\u8fd9\u4e2a\u95ee\u9898" + PROJECT + "\u5e2e\u5fd9\u770b\u770b", "\u9ebb\u70e6" + PROJECT_ALIAS + "\u5206\u6790\u4e00\u4e0b")
    for text in texts:
        result = resolve_agent_addressing(text, _members())
        assert result.matched, text
        assert result.agent_ids == ("project-agent",)
        assert result.relation == "delegation"


def test_resolves_at_end() -> None:
    result = resolve_agent_addressing("\u8fd9\u4ef6\u4e8b\u60c5\u4ea4\u7ed9" + PROJECT, _members())
    assert result.matched
    assert result.agent_ids == ("project-agent",)


def test_ordinary_reference_comparison_and_negation_fail_closed() -> None:
    cases = {
        "\u6211\u4eec\u6b63\u5728\u5f00\u53d1" + PROJECT + "\u7684\u540d\u79f0\u8bc6\u522b\u529f\u80fd": "reference",
        PROJECT + "\u548c" + COPY + "\u6709\u4ec0\u4e48\u533a\u522b": "comparison",
        "\u4e0d\u8981\u8ba9" + PROJECT + "\u56de\u7b54": "negated",
        PROJECT + "\u4e0a\u6b21\u56de\u7b54\u9519\u4e86": "reference",
    }
    for text, relation in cases.items():
        result = resolve_agent_addressing(text, _members())
        assert not result.matched, text
        assert result.relation == relation


def test_same_alias_for_multiple_agents_is_ambiguous() -> None:
    members = _members() + [ActorRef(id="other", displayName=PROJECT, actorType="agent", metadata={"execution": {"agent_id": "other-agent"}})]
    result = resolve_agent_addressing(PROJECT + "\uff0c\u8bf7\u56de\u7b54", members)
    assert not result.matched
    assert result.status == "ambiguous"


def test_missing_execution_id_is_invalid() -> None:
    result = resolve_agent_addressing(PROJECT + "\uff0c\u8bf7\u56de\u7b54", [ActorRef(id="project-bot", displayName=PROJECT, actorType="agent")])
    assert result.status == "invalid"
    assert result.reason == "named_agent_missing_execution_id"
