// Small pure contracts shared by the page and behavioral regression tests.
export const FRONTEND_VERSION = "20260911-4";
export const PROJECTION_VERSION = "workstreams-1";

export function resolveRequestedGroup(groups, requested) {
  const key = String(requested || "").trim();
  if (key) {
    const found = groups.some((group) => group.groupKey === key);
    return { groupKey: found ? key : "", missing: found ? "" : key };
  }
  return { groupKey: groups[0]?.groupKey || "", missing: "" };
}

export function runtimeProblem(info, pinnedSourceId = "") {
  if (!info?.sourceId || info.sourceId === "unavailable") return "无法确认数据源，已暂停读取脑图";
  if (pinnedSourceId && info.sourceId !== pinnedSourceId) return "数据源已变化，已暂停读取；请确认服务配置后重新打开页面";
  if (info.frontendVersion !== FRONTEND_VERSION || info.projectionVersion !== PROJECTION_VERSION || info.status === "warning") {
    return "前端与投影版本不一致，已暂停读取；请完成同版本发布并刷新页面";
  }
  return "";
}

export class RefreshGate {
  constructor() { this.revision = 0; this.pending = ""; }
  begin(key) {
    if (this.pending === key) return null;
    this.pending = key;
    return { revision: ++this.revision, key };
  }
  current(ticket, key) { return ticket?.revision === this.revision && ticket.key === key; }
  finish(ticket) { if (ticket?.revision === this.revision) this.pending = ""; }
  reset() { this.revision += 1; this.pending = ""; }
}
// A single embedded page owns the canvas throughout recorded playback. Only
// trusted frame identifiers cross the bridge, never URLs, graph data or HTML.
export function installReplayFrameBridge({ host, getSourceId, applyFrame, initialRequestId = "" }) {
  let pending = null, running = false, newestRequest = Number(initialRequestId) || 0;
  host.addEventListener("message", async event => {
    const frame = event.data;
    if (event.origin !== host.location.origin || event.source !== host.parent ||
        frame?.type !== "gm-visualization-frame" || frame.sourceId !== getSourceId() ||
        typeof frame.groupKey !== "string" || !frame.groupKey ||
        typeof frame.messageId !== "string" || !frame.messageId ||
        !Number.isSafeInteger(frame.turn) || frame.turn < 1 ||
        !/^[1-9]\d*$/.test(frame.requestId) || !Number.isSafeInteger(Number(frame.requestId)) ||
        Number(frame.requestId) <= newestRequest) return;
    newestRequest = Number(frame.requestId);
    pending = { groupKey: frame.groupKey, sourceId: frame.sourceId, turn: frame.turn,
      messageId: frame.messageId, requestId: String(frame.requestId) };
    if (running) return;
    running = true;
    try {
      while (pending) {
        const next = pending;
        pending = null;
        try { await applyFrame(next); }
        catch {
          host.parent.postMessage({ type: "gm-visualization-error", sourceId: getSourceId(),
            groupKey: next.groupKey, requestId: next.requestId }, host.location.origin);
        }
      }
    } finally { running = false; }
  });
  host.parent.postMessage({ type: "gm-visualization-bridge-ready", sourceId: getSourceId(), requestId: initialRequestId }, host.location.origin);
}
// The replay host already supplies case selection, context and playback controls.
// Leave standalone maps and other embedded pages unchanged.
export function configureReplayEmbedding(host, body) {
  const embedded = host.parent !== host && new URLSearchParams(host.location.search).get("replayFrame") === "true";
  body.classList.toggle("replay-embedded", embedded);
  return embedded;
}
