import { buildWorkstreamBrief } from "./workstream-brief.js?v=20260911-4";
import { evidenceOwners } from "./workstream-layout.js?v=20260911-4";

// Presentation-only recommendations. Never infer a status, owner or dependency.
export function buildGroupReading(payload, unreadIds = new Set()) {
  const replay = payload?.replay;
  const changed = new Set(replay?.historicalUpdatedWorkstreamIds || replay?.updatedWorkstreamIds || [...unreadIds]);
  return (payload?.nodes || []).filter(node => node.kind === "workstream").map(node => {
    const brief = buildWorkstreamBrief(node);
    const attention = brief.attention;
    const hasAttention = attention.concrete && !["progress", "closed"].includes(attention.kind);
    const current = brief.current || brief.summary;
    const priority = brief.conflicts.length ? 100 : attention.kind === "gate" ? 90
      : attention.kind === "blocker" && hasAttention ? 85 : changed.has(node.id) ? 70
      : hasAttention ? 60 : brief.next ? 40 : 10;
    return { id: node.id, title: node.label, priority, changed: changed.has(node.id),
      changeLabel: replay?.changeBasis === "saved_task_records" ? "本句记录变化" : replay ? "本句业务变化" : "未读业务变化",
      current, attention: hasAttention ? attention : null, next: brief.next,
      owner: brief.owner, conflict: brief.conflicts[0]?.text || "",
      // Generic attention prose is not a specific business blocker.
      missing: !hasAttention && ["blocker", "unknown", "confirmation"].includes(attention.kind) ? attention.title : "" };
  }).sort((a, b) => b.priority - a.priority || a.id.localeCompare(b.id));
}

export function layerEvidence(payload, mode = "key", focusId = "", selectedId = "") {
  if (!payload) return payload;
  const messages = payload.nodes.filter(node => node.kind === "message");
  const keep = new Set([selectedId, payload.replay?.currentMessageNodeId].filter(Boolean));
  const byRecord = new Map(messages.flatMap(node => [node.id, node.recordRef?.id, node.data?.messageId, node.data?.id]
    .filter(Boolean).map(id => [id, node.id])));
  const remember = ids => { for (const id of ids || []) if (byRecord.has(id)) keep.add(byRecord.get(id)); };
  const owners = evidenceOwners(payload);
  if (mode === "all") messages.forEach(node => keep.add(node.id));
  else if (mode === "focus" && focusId) {
    messages.filter(node => owners.get(node.id)?.includes(focusId)).forEach(node => keep.add(node.id));
  } else {
    if (focusId) messages.filter(node => owners.get(node.id)?.includes(focusId)).forEach(node => keep.add(node.id));
    for (const node of payload.nodes.filter(node => node.kind === "workstream")) {
      const brief = buildWorkstreamBrief(node);
      for (const fact of [brief.current, brief.attention, brief.next, ...brief.gates]) {
        remember(fact?.evidenceIds); remember([fact?.evidenceId]);
      }
      remember([brief.latest?.id]);
      // The first evidence provides task context, not an inferred current fact.
      const related = messages.filter(message => owners.get(message.id)?.includes(node.id));
      if (related[0]) keep.add(related[0].id);
      if (related.at(-1)) keep.add(related.at(-1).id);
    }
    if (!keep.size && messages.length) keep.add(messages.at(-1).id);
  }
  const nodes = payload.nodes.filter(node => node.kind !== "message" || keep.has(node.id));
  const ids = new Set(nodes.map(node => node.id));
  const shown = nodes.filter(node => node.kind === "message").length;
  const edgeVisible = edge => ids.has(edge.source) && ids.has(edge.target);
  return { ...payload, nodes,
    layoutEdges: payload.layoutEdges.filter(edgeVisible), relationEdges: payload.relationEdges.filter(edgeVisible),
    readingLayer: { mode, totalMessages: messages.length, shownMessages: shown, collapsedMessages: messages.length - shown },
    ...(payload.replay ? { replay: { ...payload.replay, availableTranscriptCount: payload.replay.visibleTranscriptCount,
      visibleTranscriptCount: shown, collapsedTranscriptCount: messages.length - shown } } : {}) };
}
