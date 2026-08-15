import pytest

from gmagent.orchestration_evaluation_service import (
    _explicit_channel_references,
    _normalize_channel_reference,
)


def _names(text: str) -> list[str]:
    return [item.normalized_text for item in _explicit_channel_references(text)]


def test_extracts_named_channel_from_natural_phrasing() -> None:
    assert _names("@alice 剧本v1群聊里都聊了哪些内容") == ["剧本v1"]
    assert _names("@alice 测试群聊2都聊了哪些内容？") == ["测试群聊2"]
    assert _names("从电子屏交付那个群中找最近进展") == ["电子屏交付"]


def test_outer_decorations_are_recursive_but_internal_symbols_are_preserved() -> None:
    for raw in (
        "“剧本v1”",
        "「~剧本v1~」",
        "**剧本v1**",
        "__剧本v1__",
        "`剧本v1`",
        "（剧本v1）",
    ):
        normalized, confidence = _normalize_channel_reference(raw)
        assert normalized == "剧本v1"
        assert confidence == 1.0

    for name in (
        "C++开发群",
        "A/B测试",
        "研发-平台组",
        "产品_交付",
        "前端&设计",
        "Node.js",
        ".NET开发",
        "版本~灰度",
        "项目（一期）",
        "R&D #2",
    ):
        normalized, _ = _normalize_channel_reference(name)
        assert normalized == name


def test_mismatched_decoration_lowers_confidence() -> None:
    refs = _explicit_channel_references("看看“剧本v1'")
    assert refs[0].normalized_text == "剧本v1"
    assert refs[0].confidence < 1.0


def test_conversation_discovery_does_not_invent_a_channel_name() -> None:
    assert _names("查下哪些群聊在聊电子屏相关的内容") == []


def test_instruction_prefixes_are_not_part_of_the_channel_name() -> None:
    assert _names("@alice 请只根据“剧本v1归档175717”群里的消息回答") == [
        "剧本v1归档175717"
    ]
    assert _names("@alice 请总结测试群2-175717群聊里的内容") == [
        "测试群2-175717"
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("剧本v1群里聊了什么", "剧本v1"),
        ("剧本v1群聊里都有哪些内容", "剧本v1"),
        ("在剧本v1里总结一下", "剧本v1"),
        ("从剧本v1群中找最近进展", "剧本v1"),
        ("看看“剧本v1”", "剧本v1"),
        ("叫剧本v1的群最近在干什么", "剧本v1"),
        ("测试群聊2都聊了什么", "测试群聊2"),
        ("测试群2里有什么内容", "测试群2"),
        ("两个测试群2分别聊了什么", "测试群2"),
        ("所有叫测试群2的群都总结一下", "测试群2"),
        ("名称包含电子屏的群都总结一下", "电子屏"),
        ("电子屏交付那个群最近怎样", "电子屏交付"),
        ("剧本群最近聊了什么", "剧本"),
    ],
)
def test_supported_natural_channel_phrasings(text: str, expected: str) -> None:
    assert expected in _names(text)


@pytest.mark.parametrize(
    "decorated",
    [
        "‘剧本v1’", "'剧本v1'", "“剧本v1”", '"剧本v1"',
        "「剧本v1」", "『剧本v1』", "《剧本v1》", "【剧本v1】",
        "（剧本v1）", "(剧本v1)", "[剧本v1]", "{剧本v1}",
        "~剧本v1~", "～剧本v1～", "~~剧本v1~~", "*剧本v1*",
        "**剧本v1**", "_剧本v1_", "__剧本v1__", "`剧本v1`",
        "「~剧本v1~」",
    ],
)
def test_supported_outer_decorations(decorated: str) -> None:
    assert _names(f"看看{decorated}") == ["剧本v1"]
