// Read-only navigation over accepted business events. No browser inference,
// time-based guesses or task execution writes belong in this module.
const value = (item) => typeof item === "string" ? item.trim() : "";
const list = (items) => Array.isArray(items) ? items : [];
const validRevision = (revision) => Number.isInteger(revision) && revision >= 0;

export const BUSINESS_OPERATION_LABELS = Object.freeze({
  record: "记录", update: "更新", correct: "更正", replace: "替代", withdraw: "撤回",
  complete: "完成", cancel: "取消", resolve: "解除", reopen: "重新开启",
});
export const BUSINESS_LIFECYCLE_LABELS = Object.freeze({
  active: "待处理", completed: "已完成", cancelled: "已取消", withdrawn: "已撤回", superseded: "已替代", resolved: "已解除",
});
export const BUSINESS_PROGRESS_LABELS = Object.freeze({
  unknown: "进展待明确", not_started: "尚未开始", in_progress: "推进中", running: "推进中",
  blocked: "整体受阻", completed: "已完成", cancelled: "已取消",
});

export function businessHistoryVersions(node) {
  return list(node?.data?.businessState?.history?.versions)
    .filter((version) => value(version.id) && validRevision(version.revision)
      && ["event", "legacy_baseline"].includes(version.kind) && version.state && typeof version.state === "object")
    .slice().sort((a, b) => b.revision - a.revision || a.id.localeCompare(b.id));
}

export function businessChangeIndex(payload) {
  const root = list(payload?.nodes).find((node) => node.kind === "group");
  const raw = root?.data?.businessChangeIndex;
  const supplied = Array.isArray(raw) ? raw : raw?.entries;
  const entries = Array.isArray(supplied) ? supplied : list(payload?.nodes).flatMap((node) =>
    businessHistoryVersions(node).filter((version) => version.kind === "event" && version.material === true)
      .map((version) => ({ workstreamId: node.id, eventId: version.id, revision: version.revision })));
  const seen = new Set();
  return entries.filter((entry) => {
    if (!value(entry?.workstreamId) || !value(entry?.eventId) || !validRevision(entry?.revision)) return false;
    const id = eventKey(entry);
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

const eventKey = (entry) => JSON.stringify([entry.workstreamId, entry.eventId]);
export const businessReadStorageKey = (sourceId, groupKey) => `gmagent.business-seen.v1:${encodeURIComponent(sourceId)}:${encodeURIComponent(groupKey)}`;

export function createBusinessReadTracker(storage) {
  // Memory fallback keeps refreshes stable when the browser denies storage.
  const memory = new Map();
  return {
    inspect(sourceId, groupKey, entries, { markRead = false } = {}) {
      const key = businessReadStorageKey(sourceId, groupKey);
      let previous = memory.get(key);
      let persisted = previous?.persisted !== false;
      try {
        const stored = storage?.getItem(key);
        if (stored) {
          const parsed = JSON.parse(stored);
          if (parsed.version === 1 && Array.isArray(parsed.seen) && parsed.seen.every((id) => typeof id === "string")) {
            // A second tab may explicitly acknowledge changes. Seen sets only
            // grow, so merge without losing an in-memory failed-write ack.
            previous = previous ? { ...previous, seen: [...new Set([...previous.seen, ...parsed.seen])] } : parsed;
          }
        }
        if (!storage) persisted = false;
      } catch { persisted = false; }
      const firstVisit = !previous;
      const seen = new Set(previous?.seen || []);
      const unread = firstVisit ? [] : entries.filter((entry) => !seen.has(eventKey(entry)));
      if (firstVisit || markRead) {
        for (const entry of entries) seen.add(eventKey(entry));
        previous = { version: 1, seen: [...seen] };
        try { if (storage) { storage.setItem(key, JSON.stringify(previous)); persisted = true; } }
        catch { persisted = false; }
      }
      memory.set(key, { ...previous, persisted });
      return { firstVisit, persisted, unread: markRead ? [] : unread,
        workstreamIds: new Set((markRead ? [] : unread).map((entry) => entry.workstreamId)) };
    },
  };
}

export function businessAttentionKinds(node, unreadIds = new Set()) {
  const data = node?.data || {};
  const state = data.businessState;
  const accepted = state?.status === "accepted";
  const readableIds = new Set([...list(data.evidence), data.latestDiscussion].filter((item) => value(item?.text)).map((item) => item.id));
  const supportedWithdrawal = (fact) => fact?.status === "accepted" && fact.lifecycleStatus === "withdrawn"
    && fact.lifecycleEvidenceAvailable === true && Array.isArray(fact.lifecycleEvidenceMessageIds)
    && fact.lifecycleEvidenceMessageIds.length > 0
    && fact.lifecycleEvidenceMessageIds.every((id) => typeof id === "string" && readableIds.has(id));
  const activeUnsupported = (fact) => fact?.status === "accepted"
    && (!fact.lifecycleStatus || fact.lifecycleStatus === "active") && fact.evidenceAvailable === false;
  const businessNeedsConfirmation = accepted && (
    [state.factLifecycle?.summary, state.factLifecycle?.progress].some(supportedWithdrawal)
    || [state.currentSummary, state.progress, state.nextStep,
      state.factLifecycle?.summary, state.factLifecycle?.progress, state.factLifecycle?.nextStep].some(activeUnsupported)
    || list(state.gates).some((gate) => gate?.status === "active" && gate.evidenceAvailable === false)
  );
  const kinds = [];
  if (unreadIds.has(node?.id)) kinds.push("changes");
  if (accepted && list(state.gates).some((gate) => gate?.status === "active" && gate.evidenceAvailable === true)) kinds.push("gates");
  if (list(state?.conflicts).length) kinds.push("conflicts");
  if (["forming", "awaiting_confirmation"].includes(data.recognitionStatus?.value)
      || data.progressStatus?.value === "unknown" || list(state?.conflicts).length || businessNeedsConfirmation) kinds.push("confirmation");
  return kinds;
}

export function filterBusinessPayload(payload, filter, unreadIds = new Set()) {
  if (!payload || !filter || filter === "all") return payload;
  const selected = new Set(list(payload.nodes).filter((node) => node.kind === "workstream"
    && businessAttentionKinds(node, unreadIds).includes(filter)).map((node) => node.id));
  const ids = new Set(selected);
  for (const node of list(payload.nodes)) if (node.kind === "group") ids.add(node.id);
  // Only keep actual evidence/containment connections. Semantic dependency
  // links do not pull non-matching workstreams into a filtered result.
  for (const edge of list(payload.layoutEdges)) {
    if (selected.has(edge.target)) ids.add(edge.source);
    if (selected.has(edge.source)) ids.add(edge.target);
  }
  for (const node of list(payload.nodes)) {
    if (node.kind !== "message") continue;
    const linked = list(payload.relationEdges).some((edge) =>
      (edge.source === node.id && selected.has(edge.target)) || (edge.target === node.id && selected.has(edge.source)));
    if (linked) ids.add(node.id);
  }
  const nodes = list(payload.nodes).filter((node) => ids.has(node.id) && (node.kind !== "workstream" || selected.has(node.id)));
  const actual = new Set(nodes.map((node) => node.id));
  const keepEdge = (edge) => actual.has(edge.source) && actual.has(edge.target);
  return { ...payload, nodes, layoutEdges: list(payload.layoutEdges).filter(keepEdge), relationEdges: list(payload.relationEdges).filter(keepEdge) };
}

export function businessFactText(fact, field = "") {
  if (!fact) return "尚无记录";
  if (fact.evidenceAvailable === false) return "原值依据不可用";
  if (typeof fact === "string") return fact;
  const lifecycle = fact.lifecycleStatus || fact.status;
  if (lifecycle === "withdrawn") return "已撤回";
  const text = value(fact.text) || (field === "progress" ? BUSINESS_PROGRESS_LABELS[fact.value] || value(fact.value) : value(fact.value));
  const gate = [["阶段", fact.stage], ["原因", fact.reason], ["放行条件", fact.releaseCondition], ["等待", fact.waitingFor]]
    .filter(([, content]) => value(content)).map(([label, content]) => `${label}：${value(content)}`).join("；");
  const status = BUSINESS_LIFECYCLE_LABELS[lifecycle];
  const content = text || gate;
  return [content, status && lifecycle !== "active" ? status : ""].filter(Boolean).join(" · ") || status || "尚无记录";
}

export function businessChangeLabel(change) {
  const field = ({ summary: "业务结论", progress: "工作进展", next_step: "下一步", gate: "放行条件" })[change?.field] || "业务记录";
  return `${field} · ${BUSINESS_OPERATION_LABELS[change?.operation] || "变更"}`;
}
