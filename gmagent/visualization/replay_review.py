"""Read-only before/after comparisons of adjacent saved replay snapshots.

These are record differences, not newly inferred business facts or causal claims.
"""
from copy import deepcopy

FIELDS = {"title": "记录标题", "objective": "讨论目标", "deliverable": "交付目标",
          "status": "任务生命周期（非整体业务进度）", "owner": "记录负责人", "deadline": "约定时间",
          "scope": "范围与安排", "dependencies": "依赖记录（需核对当前有效性）",
          "risks": "风险记录（不等于当前阻塞）", "constraints": "约束条件"}


def _frame(record):
    frame = record.get("metadata", {}).get("replay") or {}
    if frame.get("synthetic") is not True or frame.get("liveModel") is not True:
        raise ValueError("recorded_replay_not_found")
    messages = record.get("snapshot", {}).get("messages") or []
    if not messages or messages[-1].get("id") != (frame.get("message") or {}).get("id"):
        raise ValueError("recorded_replay_snapshot_not_at_frame")
    return frame


def _tasks(record):
    tasks = record.get("snapshot", {}).get("tasks") or []
    return {task["id"]: task for task in (tasks.values() if isinstance(tasks, dict) else tasks)}


def _safe_value(value):
    # A small text-only allowlist prevents accidentally publishing raw configs,
    # nested execution payloads or arbitrary model diagnostics as a diff.
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return deepcopy(value)
    return "此字段为结构化记录，请在轨迹详情核对"


def replay_record_review(current, previous=None):
    frame = _frame(current)
    turn = frame.get("turn")
    if not isinstance(turn, int) or turn < 1:
        raise ValueError("invalid_replay_turn")
    if turn != 1:
        if previous is None:
            raise ValueError("previous_replay_frame_missing")
        before_frame = _frame(previous)
        if (before_frame.get("caseId") != frame.get("caseId") or before_frame.get("turn") != turn - 1
                or before_frame.get("sourceGroupKey") != frame.get("sourceGroupKey")):
            raise ValueError("previous_replay_frame_mismatch")
        before_messages = previous["snapshot"]["messages"]
        if before_messages != current["snapshot"]["messages"][:-1]:
            raise ValueError("replay_prefix_changed")
    elif previous is not None:
        raise ValueError("unexpected_previous_frame")
    old, new = _tasks(previous or {}), _tasks(current)
    changes = []
    for key in sorted(old.keys() | new.keys()):
        fields = [{"field": field, "label": label, "before": _safe_value(old.get(key, {}).get(field)),
                   "after": _safe_value(new.get(key, {}).get(field))}
                  for field, label in FIELDS.items() if old.get(key, {}).get(field) != new.get(key, {}).get(field)]
        if fields or key not in old or key not in new:
            changes.append({"id": key, "title": new.get(key, old.get(key)).get("title", key), "fields": fields,
                            "operation": "created" if key not in old else "removed" if key not in new else "updated"})
    return {"caseId": frame["caseId"], "groupKey": current["group_key"], "turn": turn,
            "messageId": frame["message"]["id"], "changes": changes, "basis": "adjacent_saved_task_records",
            "note": "对照相邻已保存任务的阅读字段；不是重新识别，也不能将原话时序当作因果证明。未列字段不代表没有其他内部记录变化。"}
