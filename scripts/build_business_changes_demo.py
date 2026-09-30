"""Build a NEW isolated synthetic history demo using production V6 commits.

The messages and provider observations below are hand-authored fixtures, not
real-model recognition. No LLM, network, dispatcher or original DB is used.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.intent_shared.work_projection import work_view
from gmagent.intent_v6.parser import parse_v6_output
from gmagent.runtime.effect_executor import execute_action_plan
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage, IntentResult


GROUP_KEY = "synthetic_business_changes_v1"
MEMBERS = [{"id": "lin", "name": "林晨", "actorType": "human", "roles": ["project_manager"]}]


def _fact(value, mid):
    return {"value": value, "evidence_message_ids": [mid]}


def _change(field, operation, mid, reason, target_id=None):
    return {"field": field, "target_id": target_id, "operation": operation,
            "reason": reason, "evidence_message_ids": [mid]}


def _gate(mid, status="active"):
    return {"id": "uat", "status": status, "scope": "stage", "stage": "最终上线",
            "reason": _fact("税率回写 P0 还没有复验通过。" if status == "active" else "税率回写 P0 复验通过。", mid),
            "release_condition": _fact("外贸区复验通过后再开最终上线评审。", mid),
            "waiting_for": _fact("外贸区验收组", mid), "evidence_message_ids": [mid]}


def build_demo_snapshot():
    store = RuntimeStateStore(group_members=MEMBERS)
    for tid, title in (("budget", "活动报价与票据"), ("cutover", "CRM 上线准备"), ("delivery", "测试机到货安排")):
        store.tasks[tid] = {"id": tid, "type": "task", "title": title, "owner": "林晨", "status": "active",
                            "revision": 0, "evidence_message_ids": [], "created_at": "2026-09-10T09:00:00+08:00"}
    turns = [
        ("budget", "现在这张单子是一万二，我再找供应商确认下折扣，先别按最终价报。",
         lambda m: {"summary": _fact("供应商当前报价 12000 元，折扣尚待确认。", m), "progress": _fact("in_progress", m), "next_step": _fact("联系供应商确认折扣后的报价。", m)}),
        ("cutover", "演练已经过了，容量和回滚也没问题，准备继续。最后上线还是得等外贸区把税率回写这个 P0 复验过了，再开评审。",
         lambda m: {"summary": _fact("演练、容量与回滚通过，准备继续，最终上线等待 UAT。", m), "progress": _fact("in_progress", m), "next_step": _fact("跟进外贸区税率回写 P0 复验。", m), "gates": [_gate(m)]}),
        ("delivery", "供应商说那两台测试机周四能到，我准备周五把测试排上。",
         lambda m: {"summary": _fact("两台测试机预计周四到货。", m), "progress": _fact("in_progress", m), "next_step": _fact("安排周五测试。", m)}),
        ("budget", "问清楚了，刚才一万二那张没算折扣，最后是九千。我已经跟供应商核对完了。",
         lambda m: {"summary": _fact("折扣后最终报价为 9000 元，已向供应商核实。", m), "changes": [_change("summary", "correct", m, "原报价未扣除折扣。"), _change("next_step", "complete", m, "已经完成供应商核价。")]}),
        ("delivery", "先更正一下，周四能到这话不准，供应商把交期撤回了，还没给新时间。周五的测试先取消，别让大家白等。",
         lambda m: {"changes": [_change("summary", "withdraw", m, "供应商撤回原交期，尚无新承诺。"), _change("next_step", "cancel", m, "交期未确认，取消周五测试安排。")]}),
        ("budget", "他们电子发票明天发来，我再补到报销材料里。",
         lambda m: {"next_step": _fact("收到电子发票后补充报销材料。", m), "changes": [_change("next_step", "replace", m, "供应商核价已完成，下一步改为补充票据材料。")]}),
        ("cutover", "外贸区刚复验完，税率回写过了。之前那个条件解除了，下一步改成约最终上线评审。",
         lambda m: {"summary": _fact("税率回写 P0 复验通过，最终上线放行条件已解除。", m), "next_step": _fact("召集最终上线评审。", m), "gates": [_gate(m, "resolved")], "changes": [_change("next_step", "replace", m, "复验完成，下一步转为上线评审。")]}),
        ("cutover", "收到。", None),
        ("budget", "财务说电子票已经自动同步了，不用再手动补材料，刚才那项就取消吧。",
         lambda m: {"summary": _fact("最终报价 9000 元，电子发票已同步财务。", m), "changes": [_change("next_step", "cancel", m, "票据已自动同步，无需手动补充。")]}),
    ]
    for index, (tid, utterance, observation) in enumerate(turns, 1):
        mid = f"business_demo_{index:02d}"
        current = ChatMessage(id=mid, groupId=GROUP_KEY, author="林晨", authorId="lin", text=utterance,
                              timestamp=f"2026-09-10T09:{index:02d}:00+08:00")
        if observation is None:
            store.add_message(current)
            continue
        delta = {"event_type": "update", "operation": "propose_update", "link_type": "task", "link_id": tid,
                 "work_relation": "same_work", "formation_signal": "none", "execution_commitment": "none",
                 "field_ops": [], "evidence_message_ids": [mid], "reason_codes": [], "reason_summary": "",
                 "confidence": 1, "business_state": observation(mid), "intent_key": tid, "execution_triggers": ["none"]}
        raw = json.dumps({"schema_version": "6.0", "message_results": [{
            "message_id": mid, "message_acts": [{"act_type": "inform", "semantic_kind": "task_update", "evidence_message_ids": [mid], "confidence": 1}],
            "task_deltas": [delta], "context_links": [],
        }]}, ensure_ascii=False)
        payload = {"messages": [{"message_id": mid, "current_message": current.model_dump(by_alias=True)}],
                   "work_items": [work_view("task", store.tasks[tid], max_fact_items=14)], "recent_messages": deepcopy(store.messages)}
        parsed = parse_v6_output(raw, payload).message_results[0]
        plan = compile_action_plan(parsed, ValidationContext(message_id=mid, group_id=GROUP_KEY, author="林晨",
                                   group_members=tuple(MEMBERS), work_items=(deepcopy(store.tasks[tid]),)))
        if plan.status != "ACCEPT" or plan.execution_actions:
            raise RuntimeError(f"Synthetic business observation was not accepted without execution: {mid}")
        store.add_message(current)
        execute_action_plan(store, current, parsed, IntentResult(), plan, {"provider": "synthetic_fixture", "model": "none-no-llm"})
        if store.tasks[tid].get("business_state_last_verdict", {}).get("verdict") != "accepted":
            raise RuntimeError(f"Synthetic business commit rejected: {mid}")
    if store.agent_tasks or any(task["revision"] != 0 for task in store.tasks.values()):
        raise RuntimeError("A synthetic business update changed execution state")
    result = store.snapshot()
    result["group"] = {"groupKey": GROUP_KEY, "displayName": "合成示例：报价更正、上线放行与交期撤回", "members": deepcopy(MEMBERS)}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="A NEW .db file directly inside .codex_tmp")
    args = parser.parse_args(argv)
    target = args.output.resolve()
    sandbox = (ROOT / ".codex_tmp").resolve()
    if target.parent != sandbox or target.suffix != ".db" or target.exists():
        parser.error("Output must be a new .db directly in .codex_tmp; existing and application DBs are forbidden")
    snapshot = build_demo_snapshot()
    sandbox.mkdir(exist_ok=True)
    # Exclusive reservation prevents overwriting a file created concurrently.
    with target.open("xb"):
        pass
    with sqlite3.connect(target) as connection:
        connection.execute("""CREATE TABLE group_state(group_key TEXT PRIMARY KEY,tenant_id TEXT,platform TEXT,group_id TEXT,
            display_name TEXT,group_members_json TEXT,metadata_json TEXT,model TEXT,created_at TEXT,updated_at TEXT,snapshot_json TEXT)""")
        connection.execute("INSERT INTO group_state VALUES(?,?,?,?,?,?,?,?,?,?,?)", (GROUP_KEY, "synthetic", "test", GROUP_KEY,
            snapshot["group"]["displayName"], json.dumps(MEMBERS, ensure_ascii=False), '{"simulatorPresetSource":"synthetic"}',
            "none-no-llm", "2026-09-10T09:00:00+08:00", "2026-09-10T09:09:00+08:00", json.dumps(snapshot, ensure_ascii=False)))
    print(json.dumps({"database": str(target), "groupKey": GROUP_KEY, "synthetic": True, "modelCalls": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
