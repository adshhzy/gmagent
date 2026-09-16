"""Experimental prompts only. Nothing imports these into the serving runtime."""
from copy import deepcopy

from n123_observer_probe import source_request
from gmagent.oneshot_entry.prompt import ENTRY_INSTRUCTIONS, REFERENCE_CONTRACT, instructions


NARROW_APPENDIX = """
## 单次文本委托的可选输出例外
上文仍是常规观察的完整定义。仅有下面这一种满足全部条件的当前新委托，可不用常规观察对象，改用 Schema 的 new_one_shot 对象：
用户明确要求现在创作、翻译、改写或摘要一个文本产物；未把它交给真人；不是知识问答；输入材料足够；目录中一个 Agent 的真实能力和权限足够完成；与既有工作或成果的追问、修改、取消、续作无关。
是否符合例外取决于当前委托的语义，不取决于句子长短、有没有@或有没有旧工作。普通问题、讨论、计划、人类分工、多项混合工作、多Agent编排、文件或工程交付及外部操作，仍完整使用上文观察协议。
满足例外时只输出 message_index 与 new_one_shot：instruction 完整保留交付要求；agent_ref 与 capability_ids 使用目录中同一 Agent 的精确ID及实际能力；evidence_message_ids 只引用可见证据且包含当前消息。
不满足或不能确定上述全部条件时，忽略这个可选例外，按上文原定义识别全部事实、服务请求、责任及工作变化，不生成任何 new_one_shot 字段，也不在观察阶段判断常规协作该不该介入。不得为了选择输出形状改变当前句原有语义。
""".strip()


def build_variants(case_id, turn):
    source, provenance = source_request("N1", case_id, turn)
    old, _ = source_request("OFF", case_id, turn)
    body = deepcopy(source["request"])
    text = body["messages"][0]["content"]
    start, end = "\n\n<regular_observation>\n", "\n</regular_observation>\n\n"
    if start not in text:
        raise ValueError("input_bypasses_n1_prompt_not_an_ablation_target")
    legacy = text.split(start, 1)[1].split(end, 1)[0]
    assert instructions(legacy) == text
    schema = deepcopy(body["tools"][0]["function"]["parameters"])
    regular, native = schema["properties"]["message_results"]["items"]["anyOf"]
    prompts = {
        "old": legacy,
        "full": text,
        "reference": legacy + "\n\n" + REFERENCE_CONTRACT,
        "entry": ENTRY_INSTRUCTIONS + "\n\n" + legacy,
        # Keeps every policy sentence, removes XML nesting and leading policy.
        # Directional words are corrected, so this is ordering+scoping, not
        # a claim to isolate position with absolutely identical characters.
        "legacy_first": legacy + "\n\n" + ENTRY_INSTRUCTIONS.replace("下方原版", "上方原版").replace("以下原版", "以上原版") + "\n\n" + REFERENCE_CONTRACT,
        "appendix": legacy + "\n\n" + REFERENCE_CONTRACT + "\n\n" + NARROW_APPENDIX,
    }
    variants = {}
    for p in ("old", "full"):
        for s in ("regular", "union"):
            for t in ("old", "new"):
                variants[f"{p}_{s}_{t}"] = _request(body, old["request"], prompts[p], schema, regular, s, t)
    for p in ("reference", "entry", "legacy_first", "appendix"):
        variants[p] = _request(body, old["request"], prompts[p], schema, regular, "union", "new")
    assert variants["full_union_new"] == body
    for request in variants.values():
        assert request["messages"][1:] == body["messages"][1:]
        assert {k: v for k, v in request.items() if k not in ("messages", "tools", "tool_choice")} == {
            k: v for k, v in body.items() if k not in ("messages", "tools", "tool_choice")}
    return variants, provenance


def _request(body, old, prompt, union, regular, shape, declaration):
    result = deepcopy(body)
    result["messages"][0]["content"] = prompt
    result["tools"] = deepcopy((old if declaration == "old" else body)["tools"])
    result["tool_choice"] = deepcopy((old if declaration == "old" else body)["tool_choice"])
    result["tools"][0]["function"]["parameters"] = deepcopy(union)
    if shape == "regular":
        result["tools"][0]["function"]["parameters"]["properties"]["message_results"]["items"] = deepcopy(regular)
    return result
