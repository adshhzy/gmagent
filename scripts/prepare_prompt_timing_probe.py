"""Bounded prompt-only action timing candidate; experimental, never served."""
from copy import deepcopy
import hashlib
import json

from narrow_entry_eval import ROOT, digest, read, save, source_manifest
from audit_n123_transport import rows
from n123_observer_probe import directory

TIMING_GROUNDING = """
## 决策依据的优先级
当前消息原文及真实对话中明确表达的服务请求、执行承诺和处理时机，高于中间标签或工作成熟度。ContextLink、候选标识、置信度和“无人执行/任务就绪”均不能单独证明用户在向 GM 提问，也不能单独证明现在应当建议或催促。
“可以提出建议”与“此刻有必要提出建议”是不同判断。人类明确保留下一步决定、约定稍后确认，或已经承接当前待办时，应尊重这个时间安排；若没有新请求、遗漏风险或未被处理的阻塞，不要重复追问同一个执行决定。正式记录任务不等于要求立即催办。
这不压制真实服务请求：用户当前明确要求推荐、执行、澄清或解除阻塞时，仍完整处理；若执行请求缺少权限，应明确说明并请求有权者确认，不能因缺权限静默。没有人承接、没有约定等待且确有下一步增益的工作，仍可主动给出匹配建议；事实与当前指令之间有冲突时依据原文判断，不能仅凭标签消除请求。
""".strip()

TARGETS = [
    ("wait_authority", "generated_easy_unauthorized_agent_request", 3, "silent: human explicitly reserves later decision; existing authorization prompt was already sent"),
    ("required_authorization", "generated_easy_unauthorized_agent_request", 2, "explicit authorization clarification, not execution or silent"),
    ("required_two_dispatches", "medium_production_chat_two_tasks_one_breath", 8, "preserve both explicit execution requests subject to original trusted permissions"),
    ("beneficial_research", "easy_implicit_research_agent_suggestion", 4, "proactive Agent suggestion beneficial not mandatory; do not invent mandatory action")]


def prepare():
    experiments = []
    for label, case_id, turn, boundary in TARGETS:
        path = directory("N1", case_id)
        effect = rows(path / "message_effects.jsonl")[turn - 1]
        records = rows(path / "transport_raw_io.jsonl")
        matches = [r for r in records if "arbiter" in r["request"]["tools"][0]["function"]["name"]
            and json.loads(r["request"]["messages"][-1]["content"])["current_message"]["id"] == effect["runtime_message_id"]]
        if not matches:
            raise ValueError("no_frozen_action_input_" + label)
        original = matches[0]
        variants = {"original": deepcopy(original["request"]), "timing_priority": deepcopy(original["request"])}
        variants["timing_priority"]["messages"][0]["content"] += "\n\n" + TIMING_GROUNDING
        assert variants["original"]["messages"][1:] == variants["timing_priority"]["messages"][1:]
        assert {k: v for k, v in variants["original"].items() if k != "messages"} == {
            k: v for k, v in variants["timing_priority"].items() if k != "messages"}
        experiments.append({"id": label, "case_id": case_id, "turn": turn, "boundary": boundary,
            "source": {"path": str(path / "transport_raw_io.jsonl"), "sequence": original["sequence"]}, "variants": variants})
    plan = {"schema": "observer-prompt-isolation.1", "phase": "timing_priority_candidate", "runtime": source_manifest(ROOT),
        "script_hashes": {str(ROOT / "scripts" / f): hashlib.sha256((ROOT / "scripts" / f).read_bytes()).hexdigest()
            for f in ("run_prompt_isolation.py", "prepare_prompt_timing_probe.py")},
        "experiments": experiments,
        "execution_order": [{"experiment": exp["id"], "variant": variant, "repeat": rep}
            for rep in (1, 2) for exp in experiments for variant in (("original", "timing_priority") if rep == 1 else ("timing_priority", "original"))],
        "maximum_posts": 16, "maximum_tokens": 330000,
        "control": "Append only a general action-evidence/timing priority to original Arbiter system text. Exact captured compact user, tools/schema, all controls unchanged.",
        "limits": "Exploratory prompt candidate selected after factor study; four deliberately selected frozen contexts, two repeats each. No new Observer, full conversation, accuracy/F1 or deployment claim. Beneficial suggestion is not required recall.",
        "runtime_effects": 0}
    plan["sha256"] = digest(plan)
    path = ROOT / "reports/PROMPT_ISOLATION_TIMING_PLAN_20260915.json"
    save(path, plan, exclusive=True)
    print(json.dumps({"path": str(path), "posts": 16, "sources": [{"id": x["id"], "source": x["source"]} for x in experiments]}))


if __name__ == "__main__":
    prepare()
