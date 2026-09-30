const important = new Set(["status", "owner", "accountable_owner", "execution_owner", "deadline", "dependencies", "risks", "conflicts", "constraints", "scope", "objective", "deliverable", "business_state"]);
export function replayChanges(frame) { return frame.archive?.sourceRecordChanges || []; }
export function replayCheckpoint(frame) {
  if (frame.error) return "原识别失败";
  if (frame.archive?.processingKind === "special_scenario_clarification") return "专用流程待补充";
  const changes = replayChanges(frame);
  if (changes.some(change => change.operation === "created")) return "议题记录形成";
  if (changes.some(change => change.operation === "removed")) return "记录移除";
  const fields = new Set(changes.flatMap(change => change.changedFields || []));
  if (fields.has("status")) return "任务状态变化";
  if (["dependencies", "risks", "conflicts"].some(field => fields.has(field))) return "条件记录变化";
  if (["owner", "accountable_owner", "execution_owner", "deadline"].some(field => fields.has(field))) return "责任或时间调整";
  if ([...fields].some(field => important.has(field))) return "目标或安排更新";
  if ((frame.checks || []).some(check => check.accepted)) return "已接受的标注检查点";
  return "";
}
export function replayStops(frames, { mode = "all", topic = "" } = {}) {
  return frames.flatMap((frame, index) => {
    const diagnostic = frame.error || frame.archive?.processingKind === "special_scenario_clarification";
    if (topic && !diagnostic && !replayChanges(frame).some(change => change.id === topic)) return [];
    return mode === "all" || diagnostic || index === 0 || index === frames.length - 1 || replayCheckpoint(frame) ? [index] : [];
  });
}
export function adjacentReplayStop(stops, step, direction) {
  return direction > 0 ? stops.find(index => index > step) : stops.slice().reverse().find(index => index < step);
}
export function replayTopics(frames) {
  const topics = new Map();
  for (const frame of frames) for (const change of replayChanges(frame)) {
    if (!topics.has(change.id)) topics.set(change.id, change.title || change.id);
  }
  return [...topics].map(([id, title]) => ({ id, title }));
}
