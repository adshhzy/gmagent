import { createHistoryLoader } from "./business-history-loader.js?v=20260911-4";
import { buildWorkstreamOrbit, buildEvidenceChronology, evidenceOwners, workstreamFocusIds, resolveSelectedNode, topicGroups, PROJECTION_VERSION, WORKSTREAM_CARD_SIZE } from "./workstream-layout.js?v=20260911-4";
import { runtimeProblem } from "./task-center-state.js?v=20260911-4";
import { buildWorkstreamBrief, buildWorkstreamCardContent } from "./workstream-brief.js?v=20260911-4";
import { buildGroupReading, layerEvidence } from "./group-reading.js?v=20260914-1";
import { readingMembers, perspectiveKey, loadPerspective, savePerspective, personalReading, PERSPECTIVE_LABELS, impactReading, impactSectionHtml } from "./reading-perspective.js?v=20260914-2";
import { createMapSplitPane } from "./map-split-pane.js?v=20260911-4";
import { businessHistoryVersions, businessChangeIndex, createBusinessReadTracker, filterBusinessPayload, businessFactText, businessChangeLabel, BUSINESS_LIFECYCLE_LABELS, BUSINESS_PROGRESS_LABELS } from "./business-changes.js?v=20260911-4";

const STATUS_STYLE = {
  not_started: { fill: "#f6f3fb", stroke: "#ddd4e9", text: "#766781", glow: "rgba(129,108,150,.10)", signal: "○" },
  observing: { fill: "#f8f8fc", stroke: "#d8d7e5", text: "#686879", glow: "rgba(115,112,145,.13)", signal: "○" },
  forming: { fill: "#fff8eb", stroke: "#f1cf94", text: "#865c18", glow: "rgba(225,157,45,.16)", signal: "◌" },
  awaiting_confirmation: { fill: "#fff7e7", stroke: "#efc87f", text: "#865c18", glow: "rgba(225,157,45,.18)", signal: "◌" },
  confirmed: { fill: "#eef2ff", stroke: "#c7c9ff", text: "#4d4ab2", glow: "rgba(98,91,255,.16)", signal: "●" },
  planning: { fill: "#f2efff", stroke: "#cec5ff", text: "#5346ba", glow: "rgba(119,94,244,.18)", signal: "●" },
  awaiting_authorization: { fill: "#fff7e7", stroke: "#efc87f", text: "#865c18", glow: "rgba(225,157,45,.18)", signal: "◌" },
  ready_to_dispatch: { fill: "#eaf9fb", stroke: "#a9e1e1", text: "#22777a", glow: "rgba(49,190,185,.17)", signal: "●" },
  queued: { fill: "#f2efff", stroke: "#cec5ff", text: "#5346ba", glow: "rgba(119,94,244,.18)", signal: "●" },
  running: { fill: "#f0edff", stroke: "#c9bfff", text: "#5043b5", glow: "rgba(101,82,224,.2)", signal: "●" },
  blocked: { fill: "#fff0f2", stroke: "#f0b5bd", text: "#a03749", glow: "rgba(225,74,96,.18)", signal: "!" },
  completed: { fill: "#e9faf4", stroke: "#aee8d7", text: "#16745d", glow: "rgba(16,173,132,.18)", signal: "✓" },
  failed: { fill: "#fff0f2", stroke: "#f0b5bd", text: "#a03749", glow: "rgba(225,74,96,.18)", signal: "!" },
  cancelled: { fill: "#f3f3f7", stroke: "#d8d7e0", text: "#777684", glow: "rgba(115,112,145,.1)", signal: "—" },
  superseded: { fill: "#f3f3f7", stroke: "#d8d7e0", text: "#777684", glow: "rgba(115,112,145,.1)", signal: "↗" },
};

const STATUS_LABEL = {
  not_started: "尚未开始",
  observing: "观察中",
  forming: "形成中",
  awaiting_confirmation: "待确认",
  confirmed: "已形成",
  planning: "规划中",
  awaiting_authorization: "待授权",
  ready_to_dispatch: "待派发",
  queued: "已排队",
  running: "执行中",
  blocked: "已阻塞",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  superseded: "已替代",
};

const KIND_LABEL = {
  group: "群聊",
  lane: "状态分区",
  goal: "目标",
  intent: "意图轨迹",
  task: "正式任务",
  agent_task: "AgentTask",
  action_plan: "执行计划",
  message: "消息证据",
  workstream: "聚合工作轨迹",
};

export class StateMapRenderer {
  constructor(container, onSelect, layoutMode = "branches") {
    this.container = container;
    this.onSelect = onSelect;
    this.layoutMode = layoutMode;
    this.payload = null;
    this.graph = null;
    this.topology = "";
    this.renderRevision = 0;
    this.focusRevision = 0;
    this.renderPending = null;
    this.cardScale = null;
    this.cardScaleGraph = null;
    this.nodeIndex = new Map();
    this.focusId = "";
    this.selectedId = "";
    this.contextIds = null;
    this.impactIds = null;
    this.edgeIndex = [];
    this.replayFitRadius = 0;
    this.replayViewportLocked = false;
    const keepReadingPosition = () => { this.replayViewportLocked = true; };
    container.addEventListener?.("wheel", keepReadingPosition, { passive: true });
    container.addEventListener?.("touchmove", keepReadingPosition, { passive: true });
    container.addEventListener?.("pointermove", event => { if (event.buttons) keepReadingPosition(); });
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(container);
  }

  async render(payload) {
    const pending = this.renderPayload(payload);
    this.renderPending = pending;
    try {
      await pending;
    } finally {
      if (this.renderPending === pending) this.renderPending = null;
    }
  }

  async renderPayload(payload) {
    const revision = ++this.renderRevision;
    this.payload = payload;
    this.nodeIndex = new Map((payload.nodes || []).map((node) => [node.id, node]));
    if (!window.GMAgentG6?.Graph) {
      this.renderFallback(payload);
      return;
    }
    const visibleRecords = this.layoutMode === "orbit"
      ? payload.nodes.filter((node) => node.kind !== "lane")
      : payload.nodes;
    const visibleIds = new Set(visibleRecords.map((node) => node.id));
    const orbit = this.layoutMode === "orbit" ? buildWorkstreamOrbit(payload) : null;
    const replayGrew = payload.replay?.changeBasis === "saved_task_records" && orbit && !this.replayViewportLocked
      && orbit.outerRadius > this.replayFitRadius * 1.03;
    const nodes = visibleRecords.map((node) => toG6Node(node, this.layoutMode, orbit?.positions.get(node.id), this.graph?.getZoom?.() || 1, orbit?.chronology.byId.get(node.id)));
    if (orbit) {
      nodes.unshift(orbitGuide("inner", orbit.innerRadius, "内环 · 聚合意图"));
      if (visibleRecords.some((node) => node.kind === "message")) {
        nodes.unshift(orbitGuide("outer", orbit.outerRadius, payload.replay ? "外环 · 已发生对话（虚线节点尚未关联意图）" : "外环 · 原话记录时间"));
      }
    }
    const rawLayoutEdges = this.layoutMode === "orbit"
      ? orbitLayoutEdges(payload, visibleRecords)
      : payload.layoutEdges;
    const layoutEdges = rawLayoutEdges
      .filter((edge) => visibleIds.has(edge.source) && visibleIds.has(edge.target))
      .map((edge) => toG6Edge(edge, true, this.layoutMode));
    const relationEdges = [...payload.relationEdges, ...(orbit?.chronologyEdges || [])]
      .filter((edge) => visibleIds.has(edge.source) && visibleIds.has(edge.target))
      .map((edge) => toG6Edge(edge, false));
    this.edgeIndex = [...layoutEdges, ...relationEdges];
    const topology = [
      ...nodes.map((node) => node.id),
      ...layoutEdges.map((edge) => edge.id),
      ...relationEdges.map((edge) => edge.id),
      `layout:${this.layoutMode}`,
    ].sort().join("|");
    const isFirstRender = !this.graph;
    if (!this.graph) this.createGraph(nodes, layoutEdges);
    const graph = this.graph;
    const isCurrent = () => revision === this.renderRevision && graph === this.graph;

    if (this.topology === topology) {
      graph.updateNodeData(nodes);
      // Timestamp corrections can move evidence without changing edge IDs.
      graph.updateEdgeData?.([...layoutEdges, ...relationEdges]);
      await graph.draw();
      if (!isCurrent()) return;
      if (replayGrew) { await this.fit(); this.replayFitRadius = orbit.outerRadius; }
      await this.applyFocus();
      return;
    }
    this.topology = topology;
    if (this.layoutMode === "orbit") {
      // Orbit positions are already computed. Draw nodes, evidence and arrows
      // together; replay must not wait for a second edge pass or a layout run.
      graph.setData({ nodes, edges: [...layoutEdges, ...relationEdges] });
      if (isFirstRender) await graph.render();
      else await graph.draw();
      if (!isCurrent()) return;
      if (isFirstRender || replayGrew) {
        await this.fit();
        this.replayFitRadius = orbit.outerRadius;
      }
      if (isCurrent()) await this.applyFocus();
      return;
    }
    graph.setData({ nodes, edges: layoutEdges });
    await graph.render();
    if (!isCurrent()) return;
    if (relationEdges.length) {
      graph.addEdgeData(relationEdges);
      await graph.draw();
      if (!isCurrent()) return;
    }
    if (isFirstRender) await this.fit();
    if (!isCurrent()) return;
    await this.applyFocus();
  }

  createGraph(nodes, edges) {
    const { Graph, NodeEvent, GraphEvent } = window.GMAgentG6;
    this.container.replaceChildren();
    this.graph = new Graph({
      container: this.container,
      width: Math.max(320, this.container.clientWidth),
      height: Math.max(320, this.container.clientHeight),
      padding: [88, 28, 48, 28],
      ...(this.payload?.replay ? { animation: false } : {}),
      data: { nodes, edges },
      layout: this.layoutMode === "orbit"
        ? undefined // Positions are deterministic topic sectors, not node-type ranks.
        : {
          type: "mindmap",
          direction: "H",
          getWidth: (datum) => datum.data.width,
          getHeight: (datum) => datum.data.height,
          getHGap: () => 68,
          getVGap: () => 20,
          // G6 wraps graph data in a hierarchy node before asking which side a
          // root child belongs to. Keep the fallback for compatibility with
          // layout adapters that pass the original datum directly.
          getSide: (datum) => datum.data?.data?.side || datum.data?.side || "right",
        },
      behaviors: ["drag-canvas", "zoom-canvas"],
      node: {
        animation: { enter: "fade", update: "translate", exit: "fade" },
        state: {
          selected: {
            stroke: "#675cff",
            lineWidth: 2.4,
            shadowColor: "rgba(103,92,255,.28)",
            shadowBlur: 24,
            shadowOffsetY: 6,
          },
          active: {
            lineWidth: 1.8,
            shadowBlur: 22,
          },
          dimmed: { opacity: 0.16, labelOpacity: 0.2, iconOpacity: 0.2, badgeOpacity: 0.2 },
        },
      },
      edge: {
        animation: { enter: "fade", exit: "fade" },
        state: { dimmed: { opacity: 0.05 }, active: { opacity: 0.95, lineWidth: 2.3 } },
      },
    });
    this.graph.on(NodeEvent.CLICK, (event) => {
      const node = this.nodeIndex.get(String(event.target?.id || ""));
      if (node) { this.replayViewportLocked = true; this.onSelect(node); }
    });
    if (GraphEvent?.AFTER_TRANSFORM) {
      const graph = this.graph;
      graph.on(GraphEvent.AFTER_TRANSFORM, () => {
        requestAnimationFrame(async () => {
          if (this.renderPending) await this.renderPending;
          if (graph === this.graph) await this.syncCardScale();
        });
      });
    }
  }

  renderFallback(payload) {
    const chronology = buildEvidenceChronology(payload);
    this.container.innerHTML = `
      <div class="state-map-fallback">
        ${(payload.nodes || []).filter((node) => !["group", "lane"].includes(node.kind)).map((node) => `
          <button type="button" data-state-node-id="${escapeHtml(node.id)}">
            <span class="fallback-kind">${escapeHtml(KIND_LABEL[node.kind] || node.kind)}</span>
            <strong>${escapeHtml(node.label)}</strong>
            <small>${escapeHtml(node.kind === "message" ? `${chronology.byId.get(node.id)?.orderLabel || "先后待定"} · ${chronology.byId.get(node.id)?.fullTime || "时间未记录"}` : STATUS_LABEL[node.canonicalStatus] || node.sourceStatus)}</small>
          </button>
        `).join("") || "<p>当前范围没有工作状态。</p>"}
      </div>
    `;
    this.container.onclick = (event) => {
      const button = event.target.closest("button[data-state-node-id]");
      const node = button ? this.nodeIndex.get(button.dataset.stateNodeId) : null;
      if (node) this.onSelect(node);
    };
  }

  async fit() {
    if (!this.graph) return;
    try {
      await this.graph.fitView(undefined, false);
      await this.syncCardScale();
    } catch { /* canvas may be temporarily hidden during a view switch */ }
  }

  async focus(workstreamId, selectedId = workstreamId, moveViewport = false, impactIds = null) {
    const revision = ++this.focusRevision;
    const graph = this.graph;
    this.focusId = workstreamId || "";
    this.selectedId = selectedId || "";
    this.impactIds = impactIds ? new Set(impactIds) : null;
    const isCurrent = () => revision === this.focusRevision && graph === this.graph;
    // Layout rebuilding adds relation edges after the initial render. Wait
    // until they exist before applying states, retaining only the latest click.
    if (this.renderPending) await this.renderPending;
    if (!isCurrent()) return false;
    await this.applyFocus();
    if (!isCurrent()) return false;
    if (moveViewport && graph && this.nodeIndex.has(this.selectedId)) {
      await graph.zoomTo(Math.max(0.9, graph.getZoom()), false);
      if (!isCurrent()) return false;
      await this.syncCardScale();
      await graph.focusElement(this.selectedId, false);
    }
    return isCurrent();
  }

  async syncCardScale() {
    const graph = this.graph;
    if (!graph?.getNodeData) return;
    const zoom = graph.getZoom();
    const scale = zoom < 0.62 ? Math.max(0.1, Math.round(zoom * 50) / 50) : 1;
    if (this.cardScaleGraph === graph && this.cardScale === scale) return;
    this.cardScaleGraph = graph;
    this.cardScale = scale;
    const cards = graph.getNodeData().filter((node) => node.type === "workstream-card");
    if (!cards.length) return;
    graph.updateNodeData(cards.map((node) => ({ id: node.id, style: { cardZoom: scale } })));
    await graph.draw();
  }

  async applyFocus() {
    if (!this.payload) return;
    let focused = workstreamFocusIds(this.payload, this.focusId);
    const contextual = this.impactIds || (!this.focusId ? this.contextIds : null);
    if (contextual) {
      focused = new Set([this.payload.rootId]);
      const owners = evidenceOwners(this.payload);
      for (const node of this.payload.nodes) {
        if (node.kind === "workstream" && contextual.has(node.id)) focused.add(node.id);
        if (node.kind === "message" && owners.get(node.id)?.some(id => contextual.has(id))) focused.add(node.id);
      }
      if (this.payload.replay?.currentMessageNodeId) focused.add(this.payload.replay.currentMessageNodeId);
    }
    if (!this.graph) {
      this.container.querySelectorAll("[data-state-node-id]").forEach((button) => {
        button.classList.toggle("is-dimmed", Boolean(focused && !focused.has(button.dataset.stateNodeId)));
        button.setAttribute("aria-pressed", String(button.dataset.stateNodeId === this.selectedId));
      });
      return;
    }
    const states = {};
    for (const node of this.nodeIndex.values()) {
      if (this.layoutMode === "orbit" && node.kind === "lane") continue;
      states[node.id] = node.id === this.selectedId ? ["selected"] : focused && !focused.has(node.id) ? ["dimmed"] : [];
    }
    for (const edge of this.edgeIndex) {
      const relevant = edge.data.kind === "evidence_chronology"
        ? edge.data.workstreamId === this.focusId
        : focused?.has(edge.source) && focused?.has(edge.target);
      states[edge.id] = focused ? [relevant ? "active" : "dimmed"] : [];
    }
    await this.graph.setElementState(states, false);
  }

  async setLayoutMode(layoutMode) {
    if (!["branches", "orbit"].includes(layoutMode) || layoutMode === this.layoutMode) return;
    this.layoutMode = layoutMode;
    this.renderRevision += 1;
    this.focusRevision += 1;
    const payload = this.payload;
    this.topology = "";
    if (this.graph) {
      this.graph.destroy();
      this.graph = null;
    }
    if (payload) {
      await this.render(payload);
      await this.fit();
    }
  }

  resize() {
    if (!this.graph || !this.container.clientWidth || !this.container.clientHeight) return;
    this.graph.resize(this.container.clientWidth, this.container.clientHeight);
  }

  reset() {
    this.replayFitRadius = 0;
    this.replayViewportLocked = false;
    this.renderRevision += 1;
    this.focusRevision += 1;
    this.payload = null;
    this.renderPending = null;
    this.topology = "";
    this.nodeIndex.clear();
    this.edgeIndex = [];
    this.focusId = "";
    this.selectedId = "";
    this.contextIds = null;
    this.impactIds = null;
    if (this.graph) {
      this.graph.destroy();
      this.graph = null;
    }
    this.container.replaceChildren();
  }
}

function toG6Node(node, layoutMode = "branches", position, zoom = 1, chronology) {
  const style = STATUS_STYLE[node.canonicalStatus] || STATUS_STYLE.observing;
  const topicPalette = ["#a497dd", "#80bfb2", "#d6b173", "#cc99ab", "#86add0", "#aab78c"];
  const topicStroke = position?.topicIndex >= 0 ? topicPalette[position.topicIndex % topicPalette.length] : "";
  const root = node.kind === "group";
  const lane = node.kind === "lane";
  const orbitEvidence = layoutMode === "orbit" && node.kind === "message";
  const workstream = node.kind === "workstream";
  const width = workstream ? WORKSTREAM_CARD_SIZE[0] : root ? 258 : lane ? 158 : orbitEvidence ? 46 : node.kind === "message" ? 278 : 280;
  const height = workstream ? WORKSTREAM_CARD_SIZE[1] : root ? 76 : lane ? 38 : orbitEvidence ? 46 : node.subtitle ? 106 : 76;
  const status = STATUS_LABEL[node.canonicalStatus] || node.sourceStatus;
  const changeCount = Number(node.data?.changeCount || 0);
  const owner = String(node.data?.targetAgent || node.data?.owner || "").trim();
  const statusParts = [`${style.signal} ${status}`];
  if (owner) statusParts.push(`@${owner}`);
  if (changeCount) statusParts.push(`${changeCount} 条动态`);
  const statusLine = statusParts.join("  ·  ");
  const progress = String(node.subtitle || "").trim();
  const label = orbitEvidence
    ? `${node.data?.replayCurrent ? "本句 · " : ""}${chronology?.shortTime || "时间未记录"}${node.data?.replayUnlinked ? "\n尚未关联意图" : ""}`
    : root
    ? `✦ ${node.label}`
    : lane
      ? node.label
    : workstream ? node.label : `${node.label}\n${statusLine}${progress ? `\n${progress}` : ""}`;
  const progressValue = node.data?.progressStatus?.value;
  const cardContent = workstream ? buildWorkstreamCardContent(node) : null;
  const progressTone = ["completed", "in_progress", "running"].includes(progressValue) ? "positive"
    : ["blocked", "failed"].includes(progressValue) ? "danger"
    : ["awaiting_confirmation", "waiting"].includes(progressValue) ? "warning" : "neutral";
  return {
    id: node.id,
    type: workstream ? "workstream-card" : orbitEvidence ? "circle" : "rect",
    data: {
      original: node,
      width,
      height,
      side: node.side,
    },
    style: {
      ...(position ? { x: position.x, y: position.y } : {}),
      // G6 merges shape attributes on update. Clearing a dimmed state alone
      // cannot restore attributes absent from the base style.
      opacity: 1,
      labelOpacity: 1,
      ...(orbitEvidence ? {
        iconText: personInitial(node.data?.author || node.subtitle || "原话"),
        iconFontSize: 12,
        iconFontWeight: 600,
        iconFill: "#5b54a9",
        iconOpacity: 1,
        iconPointerEvents: "none",
        badgeOpacity: 1,
        badgePalette: [],
        badges: [{
          text: chronology?.ordinal ? `#${String(chronology.ordinal).padStart(2, "0")}${chronology.tied ? "≈" : ""}` : "?",
          placement: "right-top", offsetX: -2, offsetY: 1,
          fontSize: 9, fontWeight: 700, fill: "#ffffff", padding: [2, 4],
          backgroundFill: "#7868b0", backgroundRadius: 7, pointerEvents: "none",
        }],
        labelOffsetY: 8,
        labelLineHeight: 13,
        labelBackground: true,
        labelBackgroundFill: "#faf9ff",
        labelBackgroundOpacity: 0.92,
        labelBackgroundRadius: 4,
        labelPadding: [2, 3],
        labelPointerEvents: "none",
      } : {}),
      ...(workstream ? {
        label: false,
        cardTitle: node.label,
        cardOwner: node.data?.owner || "负责人待明确",
        cardAvatar: personInitial(node.data?.owner || "待定"),
        cardSummary: cardContent.summary,
        cardSummaryLabel: cardContent.summaryLabel,
        cardAttention: cardContent.attention,
        cardAttentionTone: cardContent.attentionTone,
        cardProgress: node.data?.progressStatus?.label || "进展待明确",
        cardProgressTone: progressTone,
        cardEvidence: node.data?.evidence?.length ?? node.data?.evidenceMessageIds?.length ?? 0,
        cardAccent: topicStroke || "#9485d8",
        cardZoom: zoom,
      } : {}),
      size: [width, height],
      radius: root ? 24 : lane ? 19 : orbitEvidence ? 23 : 20,
      fill: workstream ? "#fefeff" : root ? "#28263d" : lane ? "rgba(255,255,255,0)" : orbitEvidence ? "rgba(249,248,255,.96)" : style.fill,
      stroke: workstream ? "#dedbe9" : root ? "#8178ff" : lane ? "rgba(121,113,180,.18)" : orbitEvidence ? topicStroke || "#aaa3dc"
        : ["blocked", "failed"].includes(node.canonicalStatus) ? style.stroke : topicStroke || style.stroke,
      lineWidth: root ? 1.4 : lane ? 1 : orbitEvidence ? 1.4 : 1.15,
      lineDash: lane ? [3, 5] : node.data?.replayUnlinked ? [3, 3] : undefined,
      labelText: label,
      labelPlacement: orbitEvidence ? "bottom" : "center",
      labelFill: root ? "#ffffff" : lane ? "#77738f" : orbitEvidence ? "#5b54a9" : style.text,
      labelFontSize: root ? 14 : lane ? 11 : orbitEvidence ? (node.data?.replayCurrent ? 12 : 10) : 12,
      labelFontFamily: '"Microsoft YaHei UI", "PingFang SC", system-ui, sans-serif',
      labelFontWeight: root ? 700 : lane ? 600 : 600,
      labelWordWrap: true,
      labelMaxWidth: orbitEvidence ? (node.data?.replayCurrent ? 150 : node.data?.replayUnlinked ? 100 : 86) : width - 34,
      labelMaxLines: orbitEvidence ? 2 : 8,
      cursor: "pointer",
      shadowColor: workstream ? "rgba(48,40,89,.08)" : root ? "rgba(73,63,175,.26)" : lane ? "rgba(0,0,0,0)" : orbitEvidence ? "rgba(94,82,188,.18)" : style.glow,
      shadowBlur: workstream ? 16 : root ? 24 : lane ? 0 : orbitEvidence ? 12 : 18,
      shadowOffsetY: root ? 7 : orbitEvidence ? 3 : 5,
    },
  };
}

function orbitGuide(name, radius, label) {
  return {
    id: `orbit-guide:${name}`, type: "circle", data: { guide: true },
    style: { x: 0, y: 0, size: radius * 2, fill: "transparent", stroke: name === "inner" ? "#a9cfc7" : "#c2bce9",
      lineWidth: 1, lineDash: [5, 9], opacity: 0.55, pointerEvents: "none", zIndex: -2,
      labelText: label, labelPlacement: "top", labelFontSize: 12, labelFill: "#766c9b", labelOffsetY: -10 },
  };
}

function orbitLayoutEdges(payload, nodes) {
  const rootId = payload.rootId || nodes.find((node) => node.kind === "group")?.id;
  if (!rootId) return [];
  return nodes
    .filter((node) => !["group", "message", "lane"].includes(node.kind))
    .map((node) => ({
      id: `orbit-layout:${rootId}:${node.id}`,
      source: rootId,
      target: node.id,
      kind: "contains",
    }));
}

function toG6Edge(edge, layout, layoutMode = "branches") {
  const chronological = edge.kind === "evidence_chronology";
  const relationColor = {
    evolves_to: "#0f9f70",
    executes_as: "#7c4dff",
    depends_on: "#d97706",
    proposed_by: "#8b919b",
    planned_as: "#7c4dff",
    evidence_for: "#a8adb5",
    same_work_stream: "#6c84ec",
  }[edge.kind] || "#918dac";
  return {
    id: edge.id,
    source: edge.source,
    target: edge.target,
    type: layout ? (layoutMode === "orbit" ? "quadratic" : "cubic-horizontal") : "quadratic",
    data: { kind: edge.kind, layout, ...(chronological ? { workstreamId: edge.workstreamId } : {}) },
    style: {
      stroke: chronological ? "#8872b6" : layout ? "#c2bde5" : relationColor,
      lineWidth: chronological ? 1.5 : layout ? 1.7 : 1.8,
      lineDash: chronological ? [] : layout ? undefined : [6, 4],
      opacity: chronological ? 0.55 : 0.72,
      endArrow: !layout,
      ...(chronological ? { controlPoint: edge.controlPoint, endArrowSize: 7, pointerEvents: "none" } : {}),
    },
  };
}

export function createStateMapPanel({ getGroupKey, showToast, onViewChange = () => {}, onGraphStatus = () => {}, getSourceId = () => "", canRefresh = () => true }) {
  const elements = {
    viewTabs: document.querySelector("#viewTabs"),
    filterTabs: document.querySelector("#filterTabs"),
    graphControls: document.querySelector("#graphControls"),
    graphScopeTabs: document.querySelector("#graphScopeTabs"),
    graphLayoutSelect: document.querySelector("#graphLayoutSelect"),
    includeEvidence: document.querySelector("#includeEvidence"),
    fitGraphBtn: document.querySelector("#fitGraphBtn"),
    taskSearch: document.querySelector(".task-search"),
    taskContent: document.querySelector("#taskContent"),
    graphContent: document.querySelector("#graphContent"),
    canvas: document.querySelector("#stateMapCanvas"),
    stage: document.querySelector("#stateMapStage"),
    loading: document.querySelector("#stateMapLoading"),
    detail: document.querySelector("#stateMapDetail"),
    avatars: document.querySelector("#stateMapAvatars"),
    pulseSummary: document.querySelector("#stateMapPulseSummary"),
    syncStatus: document.querySelector("#stateMapSyncStatus"),
    focusSelect: document.querySelector("#workstreamFocusSelect"),
    focusHint: document.querySelector("#workstreamFocusHint"),
    detailToggle: document.querySelector("#toggleMapDetailBtn"),
    splitter: document.querySelector("#stateMapSplitter"),
    attentionSelect: document.querySelector("#businessAttentionSelect"),
    changesBtn: document.querySelector("#businessChangesBtn"),
    markChangesReadBtn: document.querySelector("#markBusinessChangesReadBtn"),
    changesStatus: document.querySelector("#businessChangesStatus"),
    reading: document.querySelector("#groupReading"),
    perspective: document.querySelector("#readingPerspective"),
    member: document.querySelector("#readingMember"),
    personalView: document.querySelector("#personalView"),
    personalHint: document.querySelector("#personalHint"),
    evidenceLevel: document.querySelector("#evidenceLevel"),
    evidenceCount: document.querySelector("#evidenceLayerCount"),
  };
  if (!elements.canvas) return { refresh: async () => {}, reset: () => {} };
  const query = new URLSearchParams(window.location.search);
  const requestedScope = query.get("scope");
  const requestedLayout = query.get("layout");
  const panelState = {
    view: query.get("view") === "map" ? "map" : "list",
    scope: ["active", "attention", "all"].includes(requestedScope)
      ? requestedScope
      : "active",
    includeEvidence: query.get("includeEvidence") === "true",
    layoutMode: requestedLayout === "orbit" ? "orbit" : "branches",
    etag: "",
    payload: null,
    fullPayload: null,
    displayPayload: null,
    evidenceMode: "key",
    perspectiveKey: "",
    perspective: { memberId: "", view: "all", watched: new Set() },
    personal: null,
    attentionFilter: "all",
    historyVersionId: "",
    replayStateToken: "",
    unread: { firstVisit: true, persisted: true, unread: [], workstreamIds: new Set() },
    selectedNodeId: "",
    selectedNode: null,
    focusedWorkstreamId: "",
    checkedAt: "",
    loading: false,
    requestId: 0,
  };
  let changeStorage;
  try { changeStorage = window.localStorage; } catch { /* in-memory session fallback */ }
  const readTracker = createBusinessReadTracker(changeStorage);
  const historyLoader = createHistoryLoader();
  function historyContext(node) {
    return { sourceId: getSourceId(), groupKey: getGroupKey(), stateToken: panelState.fullPayload?.stateToken, workstreamId: node.id };
  }
  async function loadHistory(node) {
    const context = historyContext(node);
    const pending = historyLoader.load(context);
    renderDetail(node);
    await pending;
    if (panelState.selectedNodeId === node.id && historyLoader.key(context) === historyLoader.key(historyContext(node))) {
      renderDetail(panelState.selectedNode);
    }
  }
  const renderer = new StateMapRenderer(elements.canvas, (node) => {
    selectNode(node);
  }, panelState.layoutMode);
  const splitPane = createMapSplitPane({
    container: elements.graphContent,
    separator: elements.splitter,
    // Resize the existing canvas only: dragging must not change selection,
    // refetch the graph, reset zoom, or jump the reading pane to its top.
    onResize: () => renderer.resize(),
  });

  async function selectNode(node) {
    if (node.id !== panelState.selectedNodeId) panelState.historyVersionId = "";
    panelState.selectedNodeId = node.id;
    panelState.selectedNode = node;
    if (node.kind === "workstream") panelState.focusedWorkstreamId = node.id;
    if (node.kind === "message" && node.data?.replayUnlinked) panelState.focusedWorkstreamId = "";
    if (node.kind === "group") panelState.focusedWorkstreamId = "";
    if (node.kind === "message" && !panelState.focusedWorkstreamId) {
      panelState.focusedWorkstreamId = evidenceOwners(panelState.payload).get(node.id)?.[0] || "";
    }
    if (node.kind === "workstream" || node.kind === "message") {
      const overview = elements.reading?.querySelector("details");
      if (overview) overview.open = false;
      setDetailCollapsed(false);
    }
    if (panelState.evidenceMode !== "all" && evidenceNeedsRefresh()) await renderEvidenceLayer();
    if (panelState.selectedNodeId !== node.id) return;
    renderer.focus(panelState.focusedWorkstreamId, node.id, node.kind !== "group").catch(() => {});
    renderFocusControls();
    renderDetail(node);
    if (panelState.payload?.replay && !panelState.loading) reportSynced();
  }

  elements.viewTabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-view]");
    if (!button || button.dataset.view === panelState.view) return;
    panelState.view = button.dataset.view;
    applyView();
    updateViewQuery(panelState.view);
    onViewChange(panelState.view);
    if (panelState.view === "map") refresh();
  });
  elements.graphScopeTabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-graph-scope]");
    if (!button || button.dataset.graphScope === panelState.scope) return;
    panelState.scope = button.dataset.graphScope;
    panelState.attentionFilter = "all";
    if (elements.attentionSelect) elements.attentionSelect.value = "all";
    renderScopeTabs();
    updateGraphQuery(panelState.scope, panelState.includeEvidence, panelState.layoutMode);
    invalidateAndRefresh();
  });
  elements.includeEvidence.addEventListener("change", () => {
    panelState.includeEvidence = elements.includeEvidence.checked;
    elements.stage.dataset.evidence = String(panelState.includeEvidence);
    updateGraphQuery(panelState.scope, panelState.includeEvidence, panelState.layoutMode);
    invalidateAndRefresh();
  });
  elements.includeEvidence.checked = panelState.includeEvidence;
  elements.graphLayoutSelect.value = panelState.layoutMode;
  elements.stage.dataset.layout = panelState.layoutMode;
  elements.stage.dataset.evidence = String(panelState.includeEvidence);
  elements.graphLayoutSelect.addEventListener("change", async () => {
    const nextLayout = elements.graphLayoutSelect.value === "orbit" ? "orbit" : "branches";
    if (nextLayout === panelState.layoutMode) return;
    panelState.layoutMode = nextLayout;
    elements.stage.dataset.layout = nextLayout;
    updateGraphQuery(panelState.scope, panelState.includeEvidence, panelState.layoutMode);
    elements.graphLayoutSelect.disabled = true;
    renderFocusControls();
    try {
      await renderer.setLayoutMode(nextLayout);
    } finally {
      elements.graphLayoutSelect.disabled = false;
    }
  });

  function invalidateAndRefresh() {
    panelState.etag = "";
    // Let the request-id guard discard an older in-flight response while the
    // newly selected representation starts immediately.
    panelState.requestId += 1;
    panelState.loading = false;
    refresh();
  }
  async function clearFocus() {
    panelState.focusedWorkstreamId = "";
    panelState.selectedNodeId = "";
    panelState.selectedNode = null;
    panelState.historyVersionId = "";
    setDetailCollapsed(true);
    renderFocusControls();
    renderEmptyDetail(panelState.payload);
    if (evidenceNeedsRefresh()) await renderEvidenceLayer();
    if (panelState.selectedNodeId || panelState.focusedWorkstreamId) return;
    if (await renderer.focus("", "")) await renderer.fit();
    if (panelState.payload?.replay && !panelState.loading) reportSynced();
  }
  elements.fitGraphBtn.addEventListener("click", clearFocus);
  elements.focusSelect?.addEventListener("change", () => {
    const node = panelState.payload?.nodes.find((item) => item.id === elements.focusSelect.value);
    if (node) selectNode(node);
    else clearFocus();
  });
  elements.evidenceLevel?.addEventListener("change", async () => {
    panelState.evidenceMode = elements.evidenceLevel.value === "all" ? "all" : "key";
    await renderEvidenceLayer();
    await renderer.focus(panelState.focusedWorkstreamId, panelState.selectedNodeId);
    renderFocusControls();
    if (panelState.payload?.replay && !panelState.loading) reportSynced();
  });
  elements.reading?.addEventListener("click", async event => {
    const button = event.target.closest("button[data-reading-workstream]");
    if (!button) return;
    const node = panelState.payload?.nodes.find(item => item.id === button.dataset.readingWorkstream);
    if (node) await selectNode(node);
  });
  function sessionPreferences() { try { return window.sessionStorage; } catch { return null; } }
  function saveReadingPreferences() {
    const saved = savePerspective(sessionPreferences(), panelState.perspectiveKey, panelState.perspective);
    if (!saved) showToast("偏好仅保留在当前页面；浏览器未允许会话存储。");
  }
  async function changePerspective() {
    saveReadingPreferences();
    updatePersonalControls();
    renderCurrentReading();
    await clearFocus();
  }
  elements.member?.addEventListener("change", async () => {
    panelState.perspective.memberId = elements.member.value;
    if (!elements.member.value) panelState.perspective.view = "all";
    else if (panelState.perspective.view === "all") panelState.perspective.view = "related";
    await changePerspective();
  });
  elements.personalView?.addEventListener("change", async () => {
    panelState.perspective.view = Object.hasOwn(PERSPECTIVE_LABELS, elements.personalView.value) ? elements.personalView.value : "all";
    await changePerspective();
  });
  elements.detailToggle?.addEventListener("click", () => {
    setDetailCollapsed(!elements.graphContent.classList.contains("detail-collapsed"));
    if (!panelState.focusedWorkstreamId) renderer.fit();
    else renderer.focus(panelState.focusedWorkstreamId, panelState.selectedNodeId, true).catch(() => {});
  });
  elements.detail.addEventListener("click", (event) => {
    if (event.target.closest("button[data-watch-workstream]") && panelState.selectedNode?.kind === "workstream") {
      const id = panelState.selectedNode.id, watched = panelState.perspective.watched;
      if (watched.has(id)) watched.delete(id); else watched.add(id);
      saveReadingPreferences(); updatePersonalControls(); renderCurrentReading(); renderDetail(panelState.selectedNode);
      return;
    }
    const impactButton = event.target.closest("button[data-impact-focus]");
    if (impactButton && panelState.selectedNode?.kind === "workstream") {
      const node = panelState.selectedNode, impact = impactReading(node, panelState.payload);
      const link = [...impact.upstream, ...impact.downstream].find(item => item.id === impactButton.dataset.impactFocus && item.active && item.visible);
      if (link) renderer.focus(node.id, node.id, false, [node.id, link.relatedId]).catch(() => {});
      return;
    }
    if (event.target.closest("button[data-business-history-load]") && panelState.selectedNode?.kind === "workstream") {
      loadHistory(panelState.selectedNode);
      return;
    }
    const history = event.target.closest("button[data-business-version-open], button[data-business-current]");
    if (history && panelState.selectedNode?.kind === "workstream") {
      panelState.historyVersionId = history.dataset.businessVersionOpen || "";
      elements.detail.scrollTop = 0;
      renderDetail(panelState.selectedNode);
      elements.detail.querySelector("[data-business-version]")?.focus();
      return;
    }
    const workstreamButton = event.target.closest("button[data-change-workstream]");
    if (workstreamButton) {
      const target = panelState.payload?.nodes.find((node) => node.id === workstreamButton.dataset.changeWorkstream);
      if (target) selectNode(target);
      return;
    }
    const button = event.target.closest("button[data-brief-evidence]");
    if (!button) return;
    const drawer = elements.detail.querySelector('[data-brief-fold="evidence"]');
    if (!drawer) return;
    drawer.open = true;
    const quote = [...drawer.querySelectorAll("[data-evidence-id]")].find((item) => item.dataset.evidenceId === button.dataset.briefEvidence);
    if (quote) {
      const older = quote.closest("details");
      if (older) older.open = true;
      quote.classList.add("is-referenced");
    }
    (quote || drawer).scrollIntoView({ block: "nearest", behavior: "smooth" });
  });
  elements.detail.addEventListener("change", (event) => {
    if (!event.target.matches("select[data-business-version]") || panelState.selectedNode?.kind !== "workstream") return;
    panelState.historyVersionId = event.target.value;
    elements.detail.scrollTop = 0;
    renderDetail(panelState.selectedNode);
    elements.detail.querySelector("[data-business-version]")?.focus();
  });
  async function setAttentionFilter(filter) {
    panelState.attentionFilter = ["changes", "gates", "confirmation", "conflicts"].includes(filter) ? filter : "all";
    if (elements.attentionSelect) elements.attentionSelect.value = panelState.attentionFilter;
    panelState.selectedNodeId = "";
    panelState.selectedNode = null;
    panelState.focusedWorkstreamId = "";
    panelState.historyVersionId = "";
    setDetailCollapsed(false);
    if (panelState.attentionFilter !== "all" && panelState.scope !== "all") {
      panelState.scope = "all";
      renderScopeTabs();
      updateGraphQuery(panelState.scope, panelState.includeEvidence, panelState.layoutMode);
      invalidateAndRefresh();
    } else if (panelState.fullPayload) {
      await renderBusinessFilter();
      await renderer.focus("", "");
      await renderer.fit();
      renderEmptyDetail(panelState.payload);
    }
  }
  elements.attentionSelect?.addEventListener("change", () => setAttentionFilter(elements.attentionSelect.value));
  elements.changesBtn?.addEventListener("click", () => setAttentionFilter("changes"));
  elements.markChangesReadBtn?.addEventListener("click", async () => {
    if (!panelState.fullPayload || !canRefresh()) return;
    inspectBusinessChanges(true);
    await renderBusinessFilter();
    const selected = panelState.payload?.nodes.find((node) => node.id === panelState.selectedNodeId);
    if (!selected) {
      panelState.selectedNodeId = "";
      panelState.selectedNode = null;
      panelState.focusedWorkstreamId = "";
      panelState.historyVersionId = "";
      await renderer.focus("", "");
      renderEmptyDetail(panelState.payload);
    }
  });
  function inspectBusinessChanges(markRead = false) {
    panelState.unread = readTracker.inspect(getSourceId() || panelState.fullPayload?.runtime?.sourceId || "unknown", getGroupKey(),
      businessChangeIndex(panelState.fullPayload), { markRead });
    renderBusinessChangeControls();
  }
  function renderBusinessChangeControls() {
    const count = panelState.unread.unread.length;
    const tracks = panelState.unread.workstreamIds.size;
    if (elements.changesBtn) {
      elements.changesBtn.textContent = `变化 ${count}`;
      elements.changesBtn.setAttribute("aria-pressed", String(panelState.attentionFilter === "changes"));
      elements.changesBtn.setAttribute("aria-label", `自上次标为已读后 ${tracks} 条轨迹有 ${count} 次业务变化`);
    }
    if (elements.markChangesReadBtn) elements.markChangesReadBtn.disabled = !count;
    if (elements.changesStatus) elements.changesStatus.textContent = !panelState.fullPayload ? "首次查看将建立变化基线"
      : panelState.unread.firstVisit ? `已建立${panelState.unread.persisted ? "本浏览器" : "本次会话"}变化基线，历史记录不计新变化`
      : `${tracks} 条轨迹有未读变化${panelState.unread.persisted ? " · 自动刷新不清除" : " · 仅本次会话保存"}`;
  }
  async function renderBusinessFilter() {
    panelState.payload = filterBusinessPayload(panelState.fullPayload, panelState.attentionFilter, panelState.unread.workstreamIds);
    updatePersonalControls();
    await renderEvidenceLayer();
    renderCurrentReading();
    renderFocusControls();
    renderBusinessChangeControls();
  }
  function updatePersonalControls() {
    const payload = panelState.payload;
    if (!payload) return;
    const key = perspectiveKey(payload, getSourceId());
    if (panelState.perspectiveKey !== key) {
      panelState.perspectiveKey = key;
      panelState.perspective = loadPerspective(sessionPreferences(), key);
    }
    const members = readingMembers(payload), state = panelState.perspective;
    if (state.memberId && !members.some(member => member.id === state.memberId)) {
      state.memberId = ""; state.view = "all";
    }
    if (elements.member) {
      elements.member.innerHTML = '<option value="">选择成员视角</option>' + members.map(member => `<option value="${escapeHtml(member.id)}">${escapeHtml(member.label)}${members.filter(item => item.label === member.label).length > 1 ? ` · ${escapeHtml(member.id)}` : ""}</option>`).join("");
      elements.member.value = state.memberId;
      elements.member.disabled = !members.length;
    }
    if (elements.personalView) elements.personalView.value = state.view;
    panelState.personal = personalReading(payload, state);
    renderer.contextIds = state.view === "all" ? null : new Set([...panelState.personal.primary, ...panelState.personal.context]);
    if (elements.personalHint) elements.personalHint.textContent = state.view === "all"
      ? "手动选择阅读视角，不代表登录身份或任务授权。关注仅保存在本浏览器会话。"
      : !state.memberId && state.view !== "watched" ? "请先选择成员；不自动猜测你是谁。"
      : `当前范围：${panelState.personal.primary.size} 条匹配工作${panelState.personal.context.size ? `，另保留 ${panelState.personal.context.size} 条直接依赖作为上下文（不归入你的职责）` : ""}。其他议题淡化保留；发言不等于负责。`;
  }
  async function renderEvidenceLayer() {
    if (!panelState.payload) return;
    panelState.displayPayload = layerEvidence(panelState.payload, panelState.evidenceMode,
      panelState.focusedWorkstreamId, panelState.selectedNodeId);
    await renderer.render(panelState.displayPayload);
    renderPresence(panelState.displayPayload);
    const layer = panelState.displayPayload.readingLayer;
    if (elements.evidenceCount) elements.evidenceCount.textContent = panelState.includeEvidence
      ? `外环展示 ${layer.shownMessages}/${layer.totalMessages} 条${layer.collapsedMessages ? ` · 收起 ${layer.collapsedMessages} 条，可选全部原话` : ""}` : "原话脉络已关闭";
  }
  function evidenceNeedsRefresh() {
    if (!panelState.payload) return false;
    const next = layerEvidence(panelState.payload, panelState.evidenceMode, panelState.focusedWorkstreamId, panelState.selectedNodeId);
    return next.nodes.map(node => node.id).join("|") !== panelState.displayPayload?.nodes.map(node => node.id).join("|");
  }
  function renderCurrentReading() {
    if (!elements.reading) return;
    const personalized = panelState.perspective.view !== "all";
    const ranked = buildGroupReading(panelState.payload, panelState.unread.workstreamIds);
    const items = personalized ? ranked.filter(item => panelState.personal?.primary.has(item.id)) : ranked.slice(0, 3);
    const previouslyClosed = elements.reading.dataset.initialized && !elements.reading.querySelector("details")?.open;
    elements.reading.dataset.initialized = "true";
    elements.reading.innerHTML = `<details ${previouslyClosed ? "" : "open"}><summary>当前重点${personalized ? ` · ${escapeHtml(PERSPECTIVE_LABELS[panelState.perspective.view])}` : ""} <small>当前范围 · 阅读建议排序 · 点击查看依据与详情</small></summary><div class="group-reading-grid">${items.map(item => `
      <button type="button" class="group-reading-card" data-reading-workstream="${escapeHtml(item.id)}" aria-label="查看${escapeHtml(item.title)}的当前重点与原话">
        <strong title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</strong>
        ${personalized ? `<span class="reading-association">${escapeHtml((panelState.personal?.reasons.get(item.id) || []).join(" · "))}</span>` : ""}
        <p class="${item.attention || item.conflict ? "reading-attention" : ""}"><small>${escapeHtml(item.conflict ? "需核对的冲突" : item.attention?.label || item.attention?.title || item.current.label)}${item.attention?.source === "risk" ? " · 非当前阻塞判定" : item.attention?.source === "dependency" ? " · 待核对有效性" : ""}</small><span class="reading-excerpt">${escapeHtml(item.conflict || item.attention?.text || item.current.text)}</span></p>
        <span class="reading-open">${item.changed ? `${escapeHtml(item.changeLabel)} · ` : ""}${item.next ? "有已记录下一步 · " : ""}查看详情与依据 ↗</span>
      </button>`).join("") || `<p class="reading-empty">${personalized ? "当前载入范围没有匹配工作；可切回全群或在轨迹详情手动关注，不据此判断你没有待办。" : "尚未形成工作轨迹，先查看当前原话。"}</p>`}</div></details>`;
  }
  function setDetailCollapsed(collapsed) {
    elements.graphContent.classList.toggle("detail-collapsed", collapsed);
    elements.detailToggle?.setAttribute("aria-expanded", String(!collapsed));
    if (elements.detailToggle) elements.detailToggle.textContent = collapsed ? "展开详情" : "收起详情";
    splitPane.sync();
    renderer.resize();
  }
  setDetailCollapsed(true);
  applyView();

  async function setReplayFrame(frame) {
    if (query.get("replayFrame") !== "true" || frame.sourceId !== getSourceId() || frame.groupKey !== getGroupKey()) {
      throw new Error("回放数据源或群组不匹配");
    }
    // Invalidate an outstanding manual refresh before waiting for its drawing
    // to settle. Keep the existing graph, viewport and splitter size.
    panelState.requestId += 1;
    panelState.loading = false;
    if (renderer.renderPending) await renderer.renderPending;
    for (const [key, value] of Object.entries({ replayTurn: frame.turn, replayMessageId: frame.messageId,
      replayRequestId: frame.requestId })) query.set(key, String(value));
    panelState.etag = "";
    panelState.historyVersionId = "";
    panelState.attentionFilter = "all";
    panelState.focusedWorkstreamId = "";
    panelState.selectedNodeId = "";
    panelState.selectedNode = null;
    panelState.replayStateToken = "";
    panelState.view = "map";
    panelState.scope = "all";
    panelState.includeEvidence = true;
    elements.includeEvidence.checked = true;
    if (elements.attentionSelect) elements.attentionSelect.value = "all";
    applyView();
    await refresh({ quiet: true, throwOnError: true });
  }

  async function refresh({ quiet = false, throwOnError = false } = {}) {
    const groupKey = getGroupKey();
    if (panelState.view !== "map" || !groupKey || panelState.loading || !canRefresh()) return;
    panelState.loading = true;
    const requestId = ++panelState.requestId;
    if (!panelState.payload) {
      elements.loading.classList.remove("hidden");
      renderLoading();
    }
    setSyncStatus("checking", panelState.payload ? "正在核对更新" : "正在同步");
    try {
      const params = new URLSearchParams({
        scope: panelState.scope,
        includeEvidence: String(panelState.includeEvidence),
        maxNodes: "180",
        representation: "workstreams",
        historyMode: "deferred",
      });
      const expectedSourceId = getSourceId();
      if (query.get("replayFrame") === "true") params.set("replayFrame", "true");
      if (expectedSourceId) params.set("expectedSourceId", expectedSourceId);
      const headers = { Accept: "application/json" };
      if (panelState.etag) headers["If-None-Match"] = panelState.etag;
      const response = await fetch(
        `/api/v1/groups/${encodeURIComponent(groupKey)}/state-graph?${params}`,
        { headers },
      );
      if (requestId !== panelState.requestId || groupKey !== getGroupKey()) return;
      if (response.status === 304) {
        if (!panelState.payload) throw new Error("收到缓存确认，但本页还没有可显示的快照，请重新刷新");
        reportSynced();
        return;
      }
      if (!response.ok) throw new Error(await responseError(response));
      const payload = await response.json();
      if (requestId !== panelState.requestId || groupKey !== getGroupKey()) return;
      if (payload.schemaVersion !== "1.4" || payload.projectionVersion !== PROJECTION_VERSION) {
        throw new Error(`投影版本不匹配：需要 ${PROJECTION_VERSION} / 1.4，实际 ${payload.projectionVersion || "未声明"} / ${payload.schemaVersion || "未知"}。请确认启动目录与前端版本。`);
      }
      const sourceProblem = runtimeProblem(payload.runtime, expectedSourceId);
      if (sourceProblem) throw new Error(sourceProblem);
      if (query.get("replayFrame") === "true" && (payload.groupKey !== groupKey || !payload.replay
          || String(payload.replay.turn) !== query.get("replayTurn") || payload.replay.messageId !== query.get("replayMessageId"))) {
        throw new Error("回放时点与脑图快照不一致，已暂停播放。请刷新回放页面。");
      }
      panelState.fullPayload = payload;
      inspectBusinessChanges();
      await renderBusinessFilter();
      if (requestId !== panelState.requestId || groupKey !== getGroupKey()) return;
      panelState.etag = response.headers.get("ETag") || "";
      renderPresence(panelState.displayPayload);
      let selected = resolveSelectedNode(panelState.payload, panelState.selectedNodeId, panelState.selectedNode);
      if (payload.replay && panelState.replayStateToken !== payload.stateToken) {
        selected = panelState.payload.nodes.find(node => node.id === payload.replay.currentMessageNodeId) || null;
        panelState.focusedWorkstreamId = "";
        panelState.historyVersionId = "";
        panelState.replayStateToken = payload.stateToken;
      }
      // An overview has no selection; polling must not select an arbitrary
      // first workstream again after the user explicitly cleared the focus.
      panelState.selectedNodeId = selected?.id || "";
      panelState.selectedNode = selected;
      if (!panelState.payload.nodes.some((node) => node.id === panelState.focusedWorkstreamId)) panelState.focusedWorkstreamId = "";
      await renderer.focus(panelState.focusedWorkstreamId, panelState.selectedNodeId);
      renderFocusControls();
      if (selected) renderDetail(selected);
      else renderEmptyDetail(panelState.payload);
      if (requestId !== panelState.requestId || groupKey !== getGroupKey()) return;
      reportSynced();
    } catch (error) {
      if (requestId !== panelState.requestId || groupKey !== getGroupKey()) return;
      elements.loading.innerHTML = `<strong>意图星图暂时离线</strong><small>${escapeHtml(error.message)}</small>`;
      setSyncStatus("stale", panelState.payload ? "旧快照 · 更新失败" : "同步失败", error.message);
      onGraphStatus({ payload: panelState.payload, error, stale: Boolean(panelState.payload), checkedAt: panelState.checkedAt });
      if (!quiet) showToast(`意图星图同步失败：${error.message}`, "error");
      if (throwOnError) throw error;
      return;
    } finally {
      if (requestId === panelState.requestId) {
        panelState.loading = false;
        if (panelState.payload) elements.loading.classList.add("hidden");
      }
    }
  }

  function reportSynced() {
    panelState.checkedAt = new Date().toISOString();
    setSyncStatus("synced", `已核对 ${new Date(panelState.checkedAt).toLocaleTimeString("zh-CN", { hour12: false })}`);
    onGraphStatus({ payload: panelState.payload, error: null, stale: false, checkedAt: panelState.checkedAt });
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type: "gm-visualization-ready", groupKey: panelState.payload?.groupKey,
        sourceId: panelState.payload?.runtime?.sourceId, stateToken: panelState.payload?.stateToken,
        requestId: query.get("replayRequestId"), replay: panelState.displayPayload?.replay,
        renderMode: renderer.graph ? "g6" : "fallback" }, window.location.origin);
    }
  }

  function setSyncStatus(state, label, detail = "") {
    if (!elements.syncStatus) return;
    elements.syncStatus.dataset.state = state;
    elements.syncStatus.textContent = label;
    elements.syncStatus.title = detail;
    elements.stage.dataset.sync = state;
  }

  function markStale(message) {
    panelState.requestId += 1;
    panelState.loading = false;
    setSyncStatus("stale", panelState.payload ? "旧快照 · 校验未通过" : "已暂停同步", message);
    if (!panelState.payload) {
      elements.loading.classList.remove("hidden");
      elements.loading.innerHTML = `<strong>已暂停读取脑图</strong><small>${escapeHtml(message)}</small>`;
    }
  }

  function renderFocusControls() {
    if (!elements.focusSelect) return;
    const groups = topicGroups(panelState.payload?.nodes || []);
    elements.focusSelect.innerHTML = `<option value="">全部议题</option>${groups.map((group) => `<optgroup label="${escapeHtml(group.label)}">${group.nodes.map((node) => `<option value="${escapeHtml(node.id)}">${escapeHtml(node.label)}</option>`).join("")}</optgroup>`).join("")}`;
    elements.focusSelect.value = panelState.focusedWorkstreamId;
    elements.focusSelect.disabled = !groups.length;
    if (elements.focusHint) elements.focusHint.textContent = panelState.layoutMode === "orbit" && panelState.includeEvidence
      ? "外环按记录时间编号 · 同排顺时针递增，跨排看编号 · ? 先后待定"
      : panelState.focusedWorkstreamId
        ? "正在阅读轨迹简报 · 先看目标与关注点，再按需追溯原话"
        : "全景看主题 · 点选卡片，阅读目标、关注点与讨论变化";
    if (elements.focusHint && panelState.attentionFilter !== "all") {
      const label = ({ changes: "有新变化", gates: "等待放行", confirmation: "待确认", conflicts: "记录冲突" })[panelState.attentionFilter];
      elements.focusHint.textContent = `全景范围内关注「${label}」· 当前载入 ${(panelState.payload?.nodes || []).filter((node) => node.kind === "workstream").length} 条匹配轨迹 · 画布始终显示当前状态`;
    }
  }

  function reset() {
    panelState.etag = "";
    panelState.payload = null;
    panelState.fullPayload = null;
    panelState.displayPayload = null;
    panelState.perspectiveKey = "";
    panelState.personal = null;
    panelState.perspective = { memberId: "", view: "all", watched: new Set() };
    if (elements.member) { elements.member.innerHTML = '<option value="">选择成员视角</option>'; elements.member.disabled = true; }
    if (elements.personalView) elements.personalView.value = "all";
    if (elements.personalHint) elements.personalHint.textContent = "等待当前群组的成员与工作记录。";
    if (elements.reading) { elements.reading.innerHTML = ""; delete elements.reading.dataset.initialized; }
    panelState.historyVersionId = "";
    panelState.unread = { firstVisit: true, persisted: true, unread: [], workstreamIds: new Set() };
    panelState.selectedNodeId = "";
    panelState.selectedNode = null;
    panelState.focusedWorkstreamId = "";
    panelState.checkedAt = "";
    panelState.requestId += 1;
    panelState.loading = false;
    renderer.reset();
    setDetailCollapsed(true);
    renderPresence(null);
    renderEmptyDetail(null);
    renderFocusControls();
    renderBusinessChangeControls();
    setSyncStatus("waiting", "等待同步");
  }

  function applyView() {
    const isMap = panelState.view === "map";
    elements.taskContent.classList.toggle("hidden", isMap);
    elements.graphContent.classList.toggle("hidden", !isMap);
    elements.filterTabs.classList.toggle("hidden", isMap);
    elements.taskSearch.classList.toggle("hidden", isMap);
    elements.graphControls.classList.toggle("hidden", !isMap);
    elements.reading?.classList.toggle("hidden", !isMap);
    elements.perspective?.classList.toggle("hidden", !isMap);
    document.body.classList.toggle("map-active", isMap);
    [...elements.viewTabs.querySelectorAll("button[data-view]")].forEach((button) => {
      const active = button.dataset.view === panelState.view;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    });
    renderScopeTabs();
    splitPane.sync();
    if (isMap) requestAnimationFrame(() => renderer.resize());
  }

  function renderLoading() {
    elements.loading.innerHTML = `
      <span class="loading-orbit" aria-hidden="true"><i></i></span>
      <strong>正在汇聚群聊意图</strong>
      <small>梳理人物、任务与状态变化</small>
    `;
  }

  function renderPresence(payload) {
    if (!elements.avatars || !elements.pulseSummary) return;
    if (payload?.replay) {
      const legend = document.querySelector(".legend-evidence");
      if (legend) legend.innerHTML = '<i class="legend-message">原</i>外环 · 截至本句的对话；连线表示已关联证据';
    }
    const workNodes = (payload?.nodes || []).filter((node) => !["group", "lane", "message", "action_plan"].includes(node.kind));
    const owners = [...new Set(workNodes.map((node) => node.data?.targetAgent || node.data?.owner).filter(Boolean))].slice(0, 6);
    const palettes = [
      ["#8074ff", "#514ad5"], ["#31cbae", "#149374"], ["#ef9b5a", "#d06e34"],
      ["#57b9ee", "#397ed0"], ["#c079ef", "#8550d1"], ["#f07193", "#c64d74"],
    ];
    elements.avatars.innerHTML = owners.map((owner, index) => {
      const colors = palettes[index % palettes.length];
      return `<i class="presence-avatar" aria-label="${escapeHtml(owner)}" style="--presence-a:${colors[0]};--presence-b:${colors[1]}">${escapeHtml(personInitial(owner))}</i>`;
    }).join("");
    const visible = workNodes.length;
    const active = workNodes.filter((node) => ["running", "in_progress"].includes(node.data?.progressStatus?.value)).length;
    const unknown = workNodes.filter((node) => !node.data?.progressStatus?.value || node.data.progressStatus.value === "unknown").length;
    const replayChangeSummary = payload?.replay?.changeBasis === "saved_task_records"
      ? payload.replay.historicalRecordChangeCount ? `${payload.replay.historicalRecordChangeCount} 条历史任务记录变化` : "本句未改变历史任务记录"
      : payload?.replay?.updatedWorkstreamIds.length ? `${payload.replay.updatedWorkstreamIds.length} 条意图状态更新` : "本句未形成已接受的状态变化";
    elements.pulseSummary.textContent = payload
      ? payload.replay ? `回放第 ${payload.replay.turn} 句 · 外环 ${payload.replay.visibleTranscriptCount} 条发言 · ${replayChangeSummary}`
      : `${visible} 条轨迹 · ${active} 条明确推进${unknown ? ` · ${unknown} 条进展待明确` : ""}`
      : "等待首次同步";
  }

  function renderScopeTabs() {
    [...elements.graphScopeTabs.querySelectorAll("button[data-graph-scope]")].forEach((button) => {
      button.classList.toggle("active", button.dataset.graphScope === panelState.scope);
    });
  }

  function renderDetail(node) {
    const sameNode = elements.detail.dataset.nodeId === node.id;
    const openFolds = sameNode ? [...elements.detail.querySelectorAll("details[open][data-brief-fold]")].map((item) => item.dataset.briefFold) : [];
    elements.detail.dataset.nodeId = node.id;
    if (!sameNode) elements.detail.scrollTop = 0;
    if (node.kind === "workstream") {
      const history = node.data?.businessState?.history;
      if (history?.available && (history.deferred || history.lazy)) {
        const cached = historyLoader.entry(historyContext(node));
        Object.assign(history, cached, { lazy: true });
        if (!cached.loaded && !cached.loading && !cached.error) {
          loadHistory(node);
          return;
        }
      }
      elements.detail.innerHTML = workstreamDetailHtml(node, { historyVersionId: panelState.historyVersionId, payload: panelState.payload,
        watched: panelState.perspective.watched.has(node.id) });
      for (const fold of elements.detail.querySelectorAll("details[data-brief-fold]")) fold.open = openFolds.includes(fold.dataset.briefFold);
      return;
    }
    const data = node.data || {};
    const isMessage = node.kind === "message";
    const owner = data.author || data.owner || (node.kind === "workstream" ? "待明确" : data.targetAgent || "待明确");
    const title = isMessage ? `原始对话 · ${owner}` : node.label;
    const objective = isMessage
      ? data.text || node.label
      : data.latestUpdate || node.subtitle || data.objective || data.deliverable || "尚无已确认的进展记录";
    const badges = (node.badges || []).map((badge) => `
      <span class="status-badge ${escapeHtml(badge.tone || "")}">${escapeHtml(badge.label)} ${escapeHtml(displayBadgeValue(badge))}</span>
    `).join("");
    elements.detail.innerHTML = `
      <div class="state-detail-hero">
        <span class="state-owner-avatar" aria-label="负责人 ${escapeHtml(owner)}">${escapeHtml(personInitial(owner))}</span>
        <div class="state-detail-copy">
          <div class="detail-kicker">
            <span class="type-badge">${escapeHtml(KIND_LABEL[node.kind] || node.kind)}</span>
            <span class="status-badge ${statusTone(node.canonicalStatus)}">${escapeHtml(data.progressStatus?.label || STATUS_LABEL[node.canonicalStatus] || node.sourceStatus)}</span>
            ${badges}
          </div>
          <h2 class="detail-title">${escapeHtml(title)}</h2>
          <p class="detail-objective">${escapeHtml(objective)}</p>
          ${data.replayUnlinked ? '<p class="detail-note">这条发言已发生，但尚未成为图中意图的关联证据；未据此改写已接受状态。</p>' : ""}
          ${node.kind === "workstream" ? `<p class="detail-note">最新陈述来源：${escapeHtml(sourceLabel(data.latestUpdateSource))}；不等同于进展状态判定。</p>` : ""}
        </div>
      </div>
      ${isMessage ? evidenceChronologyHtml(node, panelState.payload) : ""}
      <div class="detail-grid">
        ${node.kind !== "workstream" ? detailField("当前阶段", STATUS_LABEL[node.canonicalStatus] || node.sourceStatus || "—") : ""}
        ${detailField(isMessage ? "发言人" : "轨迹负责人", owner)}
        ${detailField("计划节点", data.deadline ? formatDeadline(data.deadline) : "待明确")}
        ${node.kind !== "workstream" ? detailField("信息完整度", data.readinessScore == null ? "未评定" : `${data.readinessScore}%`) : ""}
        ${isMessage ? "" : detailField("最近同步", formatTime(data.updatedAt))}
        ${detailField("状态脉冲", `${Number(data.changeCount || node.revision || 0)} 次`)}
        ${node.kind === "action_plan" ? detailField("来源消息", data.sourceMessageId || "—") : ""}
        ${node.kind === "action_plan" ? detailField("有效执行", String(data.commandCount ?? 0)) : ""}
        ${node.kind === "action_plan" ? detailField("规划请求", String(data.planningRequestCount ?? 0)) : ""}
        ${node.kind === "action_plan" ? detailField("已抑制命令", String(data.suppressedCommandCount ?? 0)) : ""}
        ${node.kind === "action_plan" ? detailField("同工作流历史", String(data.planHistoryCount ?? 1)) : ""}
        ${node.kind === "goal" ? detailField("目标变更次数", String(data.changeCount ?? 0)) : ""}
      </div>
      ${node.kind === "workstream" ? stateAxesSection(data) : ""}
      ${arraySection("状态说明 / 待确认", data.statusWarnings, "warnings")}
      ${node.kind === "workstream" ? evidenceSection(data.evidence) : ""}
      ${node.kind === "workstream" ? lifecycleSection(data.lifecycle) : ""}
      ${arraySection("关联目标 / 工作项", data.goalIds)}
      ${arraySection("有效执行与规划", data.effectiveOutputs)}
      ${timelineSection("进展脉络", data.progressSnapshots)}
      ${timelineSection("最近群聊动态", data.goalMutations || data.recentChanges)}
      ${arraySection("命令抑制原因", data.suppressedReasons)}
      ${arraySection("缺失信息", data.missingFields)}
      ${arraySection(node.kind === "workstream" ? "记录中的依赖（未重新判定）" : "当前依赖", data.dependencies)}
      ${arraySection("已解决依赖", data.resolvedDependencies, "resolved")}
      ${arraySection("约束", data.constraints)}
      ${arraySection(node.kind === "workstream" ? "记录中的风险（未重新判定）" : "当前风险", data.risks)}
      ${arraySection("已解决风险", data.resolvedRisks, "resolved")}
      ${data.blockingReason ? `<section class="detail-section"><h3>阻塞原因</h3><div class="error-box">${escapeHtml(data.blockingReason)}</div></section>` : ""}
      <details class="raw-json">
        <summary>数据溯源</summary>
        <pre>${escapeHtml(JSON.stringify(node, null, 2))}</pre>
      </details>
    `;
  }

  function renderEmptyDetail(payload) {
    elements.detail.dataset.nodeId = "";
    const diagnostics = payload?.diagnostics || {};
    const collapsedPlans = diagnostics.collapsedActionPlanCount || 0;
    const workstreamCount = (payload?.nodes || []).filter(
      (node) => !["group", "lane", "message", "action_plan"].includes(node.kind),
    ).length;
    if (payload && panelState.attentionFilter !== "all") {
      const label = ({ changes: "自上次标为已读后的变化", gates: "等待放行", confirmation: "待确认", conflicts: "记录冲突" })[panelState.attentionFilter];
      const nodes = payload.nodes.filter((node) => node.kind === "workstream");
      const notLoaded = panelState.attentionFilter === "changes" ? Math.max(0, panelState.unread.workstreamIds.size - nodes.length) : 0;
      elements.detail.innerHTML = `<section class="business-attention-overview" aria-label="关注轨迹"><div class="brief-eyebrow">关注项 · 全景范围</div><h2>${escapeHtml(label)}</h2>
        <p class="brief-caption">${panelState.attentionFilter === "changes" ? "只列出已接受业务记录的变化；新发言和确认回复本身不计为状态变化。" : "根据已记录的状态、条件和依据可用性筛选；需核对不等于已创建了决策或执行任务。"}画布与此列表均展示当前态。</p>
        ${nodes.length ? `<ul>${nodes.map((node) => `<li><button type="button" data-change-workstream="${escapeHtml(node.id)}"><strong>${escapeHtml(node.label)}</strong><span>${escapeHtml(buildWorkstreamBrief(node).current?.text || buildWorkstreamBrief(node).summary.text)}</span></button></li>`).join("")}</ul>` : `<p class="brief-open-question">当前载入范围内没有匹配的轨迹。旧数据没有已接受变更事件时，也不会补造变化。</p>`}
        ${notLoaded ? `<p class="brief-caption">另有 ${notLoaded} 条有变化轨迹未进入本次图节点预算；不能据当前画布判断它们没有变化。</p>` : ""}</section>`;
      return;
    }
    elements.detail.innerHTML = `
      <div class="detail-empty">
        <span class="empty-orbit">✦</span>
        <strong>${payload ? "选择一条意图轨迹" : "等待群聊态势同步"}</strong>
        <p>${payload
          ? `此刻有 ${workstreamCount} 条工作轨迹；已收纳 ${collapsedPlans} 条底层计划记录，可在详情溯源。这不代表已有任务执行。`
          : "选择群组并打开意图星图后，这里会呈现每条轨迹的来龙去脉。"}</p>
      </div>
    `;
  }

  return { refresh, setReplayFrame, reset, markStale, isMap: () => panelState.view === "map" };
}

export function evidenceChronologyHtml(node, payload) {
  const visible = buildEvidenceChronology(payload || { nodes: [] });
  const entry = visible.byId.get(node.id);
  const time = entry || buildEvidenceChronology({ nodes: [node] }).byId.get(node.id);
  const order = entry?.ordinal
    ? `当前可见证据 · #${String(entry.ordinal).padStart(2, "0")}${entry.tied ? " ≈ 同刻并列，先后未记录" : ""}`
    : entry?.orderLabel || "此原话不在当前外环范围内";
  return `<section class="evidence-time-context" aria-label="原话时间位置">
    <strong>${escapeHtml(order)}</strong>
    <time>${escapeHtml(time?.fullTime || "时间未记录")}</time>
    <p>按原话记录时间显示（本地时区）。编号仅对应当前可见证据，不是全群消息序号；同刻不判先后，箭头不代表因果。</p>
  </section>`;
}

export function workstreamDetailHtml(node, { historyVersionId = "", payload = null, watched = false } = {}) {
  if (historyVersionId) return businessHistoryHtml(node, historyVersionId);
  const data = node.data || {};
  const brief = buildWorkstreamBrief(node);
  const { summary, attention } = brief;
  const reading = brief.current || summary;
  const source = sourceLabel(summary.source);
  const quoteButton = (id, label = "查看原话") => `<button type="button" class="brief-source-link" data-brief-evidence="${escapeHtml(id || "")}">${escapeHtml(label)} ↗</button>`;
  const list = (items) => `<ul class="brief-points">${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`;
  const fold = (key, label, content) => `<details class="brief-fold" data-brief-fold="${key}"><summary>${escapeHtml(label)}</summary>${content}</details>`;
  const latest = brief.latest;
  const evidenceById = new Map((data.evidence || []).map((item) => [item.id, item]));
  if (latest?.id) evidenceById.set(latest.id, latest);
  const factSources = (fact) => {
    const ids = [...new Set(fact?.evidenceIds || (fact?.evidenceId ? [fact.evidenceId] : []))];
    const quotes = ids.filter((id) => evidenceById.has(id)).map((id) => {
      const evidence = evidenceById.get(id);
      return `<span>${escapeHtml(evidence.author || "发言人未记录")} · ${escapeHtml(formatTime(evidence.timestamp))} ${quoteButton(id)}</span>`;
    }).join("<br>");
    return `${fact?.observedAt ? `<div class="brief-caption">记录依据时点 · ${escapeHtml(formatTime(fact.observedAt))}</div>` : ""}
      ${quotes ? `<div class="brief-caption">${quotes}</div>` : ""}`;
  };
  const pointSection = !brief.points.length ? "" : brief.current
    ? fold("points", `讨论背景与历史要点 · ${brief.points.length} 条`, `<p class="brief-caption">以下是已保存的讨论背景，可能已被近期发言更新，不作为当前待办。</p>${list(brief.points)}`)
    : `<section class="brief-section"><h3>讨论要点</h3>${list(brief.points.slice(0, 3))}
      ${brief.points.length > 3 ? fold("points", `另外 ${brief.points.length - 3} 条要点`, list(brief.points.slice(3))) : ""}</section>`;
  const latestSection = latest?.text && latest.text !== reading.text && latest.text !== attention.text ? `<section class="brief-section brief-latest"><h3>最近一次相关发言</h3>
    <blockquote>${escapeHtml(latest.text)}</blockquote><div class="brief-caption">${escapeHtml(latest.author || "发言人未记录")} · ${escapeHtml(formatTime(latest.timestamp))} ${quoteButton(latest.id)}</div></section>` : "";
  const history = brief.changes.filter((item) => item.evidence?.text);
  const historySection = history.length ? fold("changes", `讨论变化与经过 · ${history.length} 条有原话的记录`, `<p class="brief-caption">按已保存的变更顺序摘录；早期说法可能已被后续讨论覆盖，不代表当前仍有效。</p>
    <ol class="brief-history">${history.map((item) => `<li><span class="brief-caption">${escapeHtml(item.evidence.author || "发言人未记录")} · ${escapeHtml(formatTime(item.evidence.timestamp))}</span>
      <p>${escapeHtml(item.evidence.text)}</p>${quoteButton(item.evidence.id)}</li>`).join("")}</ol>`) : "";
  const conditions = brief.risks.length || brief.dependencies.length || brief.constraints.length;
  const attentionSources = factSources(attention);
  const duplicateQuote = attention.source === "message" && attention.text === reading.text;
  const quietAttention = brief.current && ["unknown", "progress"].includes(attention.kind);
  const attentionSection = quietAttention ? `<p class="brief-open-question"><strong>等待什么？</strong>尚无单独记录的当前卡点；不据此判断不存在卡点。</p>` : duplicateQuote
    ? `<p class="brief-caption brief-status-note" aria-label="优先关注">${escapeHtml(attention.note)}</p>`
    : `<section class="brief-attention ${escapeHtml(attention.verification === "unverified" ? "clue" : attention.tone)}" aria-label="优先关注">
      <div class="brief-question">${attention.source === "business_gate" ? "推进要满足什么？" : "重点关注什么？"}</div>
      <div class="brief-attention-label">${escapeHtml(attention.concrete ? attention.title : "先关注这一点")}</div>
      ${attention.concrete ? "" : `<h3>${escapeHtml(attention.title)}</h3>`}
      ${attention.stage ? `<div class="brief-stage">影响阶段 · ${escapeHtml(attention.stage)}</div>` : ""}
      <p${attention.concrete ? ' class="brief-attention-content"' : ""}>${escapeHtml(attention.text)}</p>
      ${attention.waitingFor && attention.waitingFor !== attention.text ? `<div class="brief-next"><span>等待对象</span>${escapeHtml(attention.waitingFor)}</div>` : ""}
      ${attention.releaseCondition && attention.releaseCondition !== attention.text ? `<div class="brief-next"><span>放行条件</span>${escapeHtml(attention.releaseCondition)}</div>` : ""}
      ${attention.note ? `<p class="brief-attention-note">${escapeHtml(attention.note)}</p>` : ""}
      ${attention.verification === "unverified" && !attention.note ? `<p class="brief-attention-note">这是历史条件线索，尚未逐项核实是否仍有效，不作为当前阻塞结论。</p>` : ""}
      ${attentionSources}
      ${attention.suggestion ? `<div class="brief-next"><span>建议核对</span>${escapeHtml(attention.suggestion)}</div>` : ""}
    </section>`;
  const nextSection = brief.next ? `<section class="brief-next-step" aria-label="下一步">
      <h3 class="brief-question">下一步做什么？<span class="brief-source-tag">${escapeHtml(brief.next.label)}</span></h3>
      <p>${escapeHtml(brief.next.text)}</p>
      ${brief.next.owner || brief.next.deadline ? `<div class="brief-caption">${brief.next.owner ? `跟进 · ${escapeHtml(brief.next.owner)}` : "跟进人未记录"}${brief.next.deadline ? ` · 约定 ${escapeHtml(formatDeadline(brief.next.deadline))}` : ""}</div>` : ""}
      ${factSources(brief.next)}<p class="brief-caption">这是已保存的安排，本页没有新建或执行任务。</p>
    </section>` : brief.nextLifecycle && ["completed", "cancelled", "withdrawn", "superseded"].includes(brief.nextLifecycle.lifecycleStatus)
    ? `<section class="brief-next-step is-recorded" aria-label="下一步状态"><h3 class="brief-question">原有下一步 · ${escapeHtml(BUSINESS_LIFECYCLE_LABELS[brief.nextLifecycle.lifecycleStatus])}</h3>
      <p>这项安排不再作为当前待办。后续安排尚未单独记录。</p>${factSources(brief.nextLifecycle)}</section>`
    : brief.arrangements.length ? `<section class="brief-next-step is-recorded" aria-label="已有安排">
      <h3 class="brief-question">下一步做什么？<span class="brief-source-tag">尚未单独确认</span></h3>
      <p>可参考记录中的执行安排；安排不等于已执行，也不代表这些步骤当前仍未完成。</p>
      ${list(brief.arrangements.slice(0, 2))}
      ${brief.arrangements.length > 2 ? fold("arrangements", `另有 ${brief.arrangements.length - 2} 条已有安排`, list(brief.arrangements.slice(2))) : ""}
    </section>` : `<p class="brief-open-question"><strong>下一步做什么？</strong>尚未单独记录，不从旧计划或发言人推定待办。</p>`;
  const conflictsSection = brief.conflicts.length ? `<aside class="brief-conflicts" aria-label="记录待核对"><strong>记录有待核对</strong>
    ${brief.conflicts.map((item) => `<p>${escapeHtml(item.text)}</p>${factSources(item)}`).join("")}</aside>` : "";
  const extraGates = brief.gates.filter((gate, index) => attention.gateId ? gate.id !== attention.gateId : index !== attention.gateIndex);
  return `<article class="workstream-brief" aria-label="轨迹简报">
    ${businessHistoryControlsHtml(node)}
    <header class="brief-header"><div class="brief-eyebrow">轨迹简报 <span>${escapeHtml(data.progressStatus?.label || "进展待明确")}</span></div>
      <h2 class="detail-title">${escapeHtml(node.label)}</h2>
      ${payload ? `<button type="button" class="brief-watch" data-watch-workstream aria-pressed="${watched}">${watched ? "★ 已关注 · 点击取消" : "☆ 关注这条轨迹"}</button><span class="brief-caption">仅本浏览器会话，不订阅通知</span>` : ""}
      <div class="brief-question">现在怎么样？</div>
      <div class="brief-summary-label">${escapeHtml(reading.label)}</div>
      <p class="brief-summary">${escapeHtml(reading.text)}</p>
      ${factSources(reading)}
      ${reading.source === "message" ? `<p class="brief-current-note">原话只反映当时的发言，不自动作为整条轨迹的状态结论。</p>` : ""}
      ${brief.hasNewerDiscussion && reading.source === "business_state.current_summary" ? `<p class="brief-current-note">此简报之后还有新发言，建议核对；不据此判定简报已失效。</p>` : ""}
    </header>
    ${businessChangeSummaryHtml(node)}
    ${conflictsSection}
    ${attentionSection}
    ${payload ? impactSectionHtml(node, payload) : ""}
    ${extraGates.length ? fold("gates", `还有 ${extraGates.length} 项已记录放行条件`, extraGates.map((gate) => `<section class="brief-section"><h3>${escapeHtml(gate.scope === "stage" ? `阶段 · ${gate.stage || "未命名"}` : "工作推进条件")}</h3><p>${escapeHtml(gate.reason || gate.waitingFor || gate.releaseCondition)}</p>${gate.releaseCondition ? `<p>放行条件 · ${escapeHtml(gate.releaseCondition)}</p>` : ""}${factSources(gate)}</section>`).join("")) : ""}
    ${nextSection}
    <div class="brief-logistics"><span>负责人 <strong>${escapeHtml(brief.owner || "尚未明确")}</strong></span>
      <span>约定时间 <strong>${escapeHtml(brief.deadline ? formatDeadline(brief.deadline) : "尚未记录")}</strong></span>
      ${data.executionStatus?.value && !["not_requested", "unknown"].includes(data.executionStatus.value) ? `<span>GM 协作 <strong>${escapeHtml(data.executionStatus.label || "状态待核对")}</strong></span>` : ""}</div>
    ${brief.deadline && !/^\d{4}-\d{2}-\d{2}/.test(brief.deadline) ? `<p class="brief-caption brief-date-note">时间沿用原始记录的说法，未换算为今天的日期。</p>` : ""}
    ${latestSection}
    ${reading.text !== summary.text && summary.source !== "unavailable" ? `<section class="brief-section brief-goal"><h3>${escapeHtml(summary.label)}</h3><p>${escapeHtml(summary.text)}</p></section>` : ""}
    ${pointSection}
    ${conditions ? fold("conditions", `历史与待核实条件 · ${brief.risks.length + brief.dependencies.length + brief.constraints.length} 条`, `<section class="brief-section brief-conditions"><h3>${attention.kind === "closed" ? "历史条件记录" : "需要核实的条件"}</h3><p class="brief-caption">${attention.kind === "closed" ? "工作已结束，以下保留历史条件，不作为当前待办。" : "以下是记录中提过的条件，尚未重新确认是否已解除，不作为当前阻塞结论。"}</p>
      ${brief.risks.length ? `<h4>风险记录</h4>${list(brief.risks)}` : ""}
      ${brief.dependencies.length ? `<h4>依赖记录</h4>${list(brief.dependencies)}` : ""}
      ${brief.constraints.length ? fold("constraints", `约束与验收要求 · ${brief.constraints.length} 条`, list(brief.constraints)) : ""}</section>`) : ""}
    ${historySection}
    ${fold("evidence", `原话与依据 · ${(data.evidence || []).length} 条`, evidenceSection(data.evidence))}
    ${fold("source", "记录来源与系统判定", `<p class="brief-caption">摘要依据：${escapeHtml(source)}。这里整理已有记录，没有再次调用模型推断，也没有新增任务或派发 GM 动作。</p>
      ${attention.dataNote ? `<p class="brief-caption">${escapeHtml(attention.dataNote)}</p>` : ""}
      <p class="brief-caption">记录更新时间：${escapeHtml(formatTime(data.updatedAt))}。更新时间不等于原话发送时间；“建议核对”只是阅读建议，尚未被指派或执行。</p>
      ${stateAxesSection(data)}${arraySection("记录校验提示", data.statusWarnings, "warnings")}${lifecycleSection(data.lifecycle)}
      ${arraySection("源记录中的缺失字段", data.missingFields)}<details class="raw-json"><summary>原始投影数据</summary><pre>${escapeHtml(JSON.stringify(node, null, 2))}</pre></details>`)}
  </article>`;
}

function businessHistoryControlsHtml(node, selectedId = "") {
  const versions = businessHistoryVersions(node);
  const history = node.data?.businessState?.history || {};
  const pageStatus = history.lazy || history.deferred ? `<div class="brief-caption" role="status">${history.loading ? "正在读取这条轨迹的历史…" : history.error ? escapeHtml(history.error) : `已加载 ${versions.length} / ${history.totalVersions || versions.length} 个版本`}
    ${!history.loading && (history.error || history.nextCursor || !history.loaded) ? `<button type="button" class="brief-source-link" data-business-history-load>${history.error ? "重试" : "加载更早版本"}</button>` : ""}</div>` : "";
  if (!versions.length && history.available) return pageStatus;
  if (!versions.length) return `<p class="brief-history-unavailable">业务简报历史尚未记录；旧讨论摘录不等于历史状态回放。</p>`;
  return `<div class="business-history-controls"><label><span>简报时点</span><select data-business-version aria-label="业务简报历史时点">
    <option value=""${!selectedId ? " selected" : ""}>当前简报</option>
    ${versions.map((version) => `<option value="${escapeHtml(version.id)}"${selectedId === version.id ? " selected" : ""}>${escapeHtml(formatTime(version.observedAt))} · 版本 ${version.revision}${version.kind === "legacy_baseline" ? " · 已存快照" : ""}</option>`).join("")}
    </select></label>${selectedId ? `<button type="button" class="brief-source-link" data-business-current>回到当前</button>` : ""}</div>${pageStatus}`;
}

function businessEventHtml(version) {
  const changes = Array.isArray(version.changes) ? version.changes : [];
  return `<section class="business-event" aria-label="业务状态变化"><div class="brief-caption">${escapeHtml(formatTime(version.observedAt))} · 版本 ${version.revision}${version.actor?.name ? ` · ${escapeHtml(version.actor.name)}` : ""}</div>
    ${changes.length ? `<ul class="business-change-list">${changes.map((change) => `<li><strong>${escapeHtml(businessChangeLabel(change))}</strong>
      <div class="business-change-values"><span><small>此前</small>${escapeHtml(businessFactText(change.before, change.field))}</span><i aria-hidden="true">→</i><span><small>此后</small>${escapeHtml(businessFactText(change.after, change.field))}</span></div>
      ${change.reason && change.evidenceAvailable !== false ? `<p class="brief-caption">说明 · ${escapeHtml(change.reason)}</p>` : ""}
      ${change.evidenceAvailable === false ? `<p class="brief-caption">本次变更的原话依据当前不可用；不据此补全缺失内容。</p>` : ""}</li>`).join("")}</ul>`
      : `<p class="brief-caption">这是已保存的业务快照，没有可核验的前后变更记录。</p>`}</section>`;
}

function businessChangeSummaryHtml(node) {
  const latest = businessHistoryVersions(node).find((version) => version.kind === "event" && version.material === true);
  if (!latest) return "";
  return `<details class="brief-fold business-change-summary" data-brief-fold="business-changes"><summary>最近业务变化 · ${escapeHtml((latest.changes || []).map(businessChangeLabel).join("、") || "已接受更新")}</summary>
    ${businessEventHtml(latest)}<button type="button" class="brief-source-link" data-business-version-open="${escapeHtml(latest.id)}">查看此版本及原话 ↗</button></details>`;
}

export function businessHistoryHtml(node, versionId) {
  const version = businessHistoryVersions(node).find((item) => item.id === versionId);
  const controls = businessHistoryControlsHtml(node, versionId);
  if (!version) return `<article class="workstream-brief">${controls}<aside class="brief-conflicts">所选历史版本已不可用，未用当前状态替代。<button type="button" class="brief-source-link" data-business-current>回到当前</button></aside></article>`;
  const state = version.state || {};
  const evidence = Array.isArray(version.evidence) ? version.evidence : [];
  const ids = new Set(evidence.filter((item) => item.text).map((item) => item.id));
  const supported = (fact, lifecycle = false) => {
    const refs = lifecycle ? fact?.lifecycleEvidenceMessageIds || fact?.evidenceMessageIds : fact?.evidenceMessageIds;
    return fact && (lifecycle ? fact.lifecycleEvidenceAvailable ?? fact.evidenceAvailable : fact.evidenceAvailable) === true
      && Array.isArray(refs) && refs.length > 0 && refs.every((id) => ids.has(id));
  };
  const summary = supported(state.currentSummary) ? state.currentSummary : null;
  const summaryState = state.factLifecycle?.summary;
  const next = supported(state.nextStep) && !["completed", "cancelled", "withdrawn", "superseded"].includes(state.nextStep.lifecycleStatus) ? state.nextStep : null;
  const nextState = state.factLifecycle?.nextStep;
  const progress = supported(state.progress) ? BUSINESS_PROGRESS_LABELS[state.progress.value] || "进展待明确" : "当时进展未记录或依据不可用";
  const gates = (Array.isArray(state.gates) ? state.gates : []).filter((gate) => supported(gate)
    || (["resolved", "cancelled", "withdrawn"].includes(gate.status) && supported(gate, true)));
  const quoteLinks = (fact, lifecycle = false) => (lifecycle ? fact?.lifecycleEvidenceMessageIds || fact?.evidenceMessageIds : fact?.evidenceMessageIds || [])
    .filter((id) => ids.has(id)).map((id) => `<button type="button" class="brief-source-link" data-brief-evidence="${escapeHtml(id)}">查看依据 ↗</button>`).join("");
  const gateContents = (gate) => !supported(gate) || gate.status === "withdrawn"
    ? `<p class="brief-caption">${escapeHtml(businessFactText(gate, "gate"))}</p>`
    : `<dl class="business-gate-facts">${[["当时情况", gate.reason], ["等待对象", gate.waitingFor], ["放行条件", gate.releaseCondition]]
      .filter(([, text]) => text).map(([label, text]) => `<div><dt>${label}</dt><dd>${escapeHtml(text)}</dd></div>`).join("")}</dl>`;
  return `<article class="workstream-brief is-business-history" aria-label="业务简报历史">${controls}
    <aside class="business-history-notice"><strong>正在回看业务简报历史</strong><p>仅右侧显示这个已保存版本；左侧画布仍为当前状态。这里不补入当前目标、负责人、约定时间或后续发言。</p></aside>
    <header class="brief-header"><div class="brief-eyebrow">版本 ${version.revision} <span>${escapeHtml(formatTime(version.observedAt))}</span></div>
      <h2 class="detail-title">${escapeHtml(node.label)}</h2><p class="brief-caption">以上为轨迹定位名称，不代表该名称在当时已存在。</p>
      <div class="brief-question">当时记录了什么？</div><p class="brief-summary">${escapeHtml(summary?.text || (supported(summaryState, true) && summaryState.lifecycleStatus === "withdrawn" ? "原先的业务结论已撤回，尚无新结论。" : "这一版本未保存可核验的业务结论。"))}</p>
      ${summary ? quoteLinks(summary) : supported(summaryState, true) ? quoteLinks(summaryState, true) : ""}<p class="brief-caption">当时的工作进展 · ${escapeHtml(progress)}</p></header>
    ${businessEventHtml(version)}
    <section class="brief-section"><h3>当时的放行条件</h3>${gates.length ? gates.map((gate) => `<div class="business-history-gate"><strong>${escapeHtml(gate.scope === "stage" ? `阶段 · ${gate.stage || "未命名"}` : "整体推进")}</strong><span class="brief-source-tag">${escapeHtml(({ active: "等待放行", resolved: "已解除", cancelled: "已取消", withdrawn: "已撤回" })[gate.status] || "状态待核对")}</span>${gateContents(gate)}${quoteLinks(gate, !supported(gate))}</div>`).join("") : `<p class="brief-caption">未保存有可用依据的放行条件，不代表当时不存在卡点。</p>`}</section>
    <section class="brief-next-step"><h3 class="brief-question">当时的下一步</h3><p>${escapeHtml(next?.text || (supported(nextState, true) && nextState.lifecycleStatus !== "active" ? `原有安排${BUSINESS_LIFECYCLE_LABELS[nextState.lifecycleStatus] || "已结束"}，不再作为待办。` : "这一版本未保存可核验的下一步。"))}</p>${next ? quoteLinks(next) : supported(nextState, true) ? quoteLinks(nextState, true) : ""}</section>
    <details class="brief-fold" data-brief-fold="evidence"><summary>此版本原话与依据 · ${evidence.length} 条</summary>${evidenceSection(evidence)}</details>
    <p class="brief-caption">历史从 ${escapeHtml(formatTime(node.data?.businessState?.history?.coverageStart))} 起有保存记录；未保存的更早状态不能回推。</p>
  </article>`;
}

function updateViewQuery(view) {
  const url = new URL(window.location.href);
  if (view === "map") url.searchParams.set("view", "map");
  else url.searchParams.delete("view");
  window.history.replaceState({}, "", url);
}

function updateGraphQuery(scope, includeEvidence, layoutMode) {
  const url = new URL(window.location.href);
  if (scope && scope !== "active") url.searchParams.set("scope", scope);
  else url.searchParams.delete("scope");
  if (includeEvidence) url.searchParams.set("includeEvidence", "true");
  else url.searchParams.delete("includeEvidence");
  if (layoutMode === "orbit") url.searchParams.set("layout", "orbit");
  else url.searchParams.delete("layout");
  window.history.replaceState({}, "", url);
}

function arraySection(title, values, variant = "") {
  if (!Array.isArray(values) || !values.length) return "";
  return `
    <section class="detail-section">
      <h3>${escapeHtml(title)}</h3>
      <div class="state-detail-tags ${escapeHtml(variant)}">${values.map((value) => `<span>${escapeHtml(displayValue(value))}</span>`).join("")}</div>
    </section>
  `;
}

function stateAxesSection(data) {
  const axes = [
    ["讨论与工作进展", data.progressStatus, "进展待明确"],
    ["意图确认程度", data.recognitionStatus, "待明确"],
    ["GM 执行状态", data.executionStatus, "未确认"],
  ];
  return `<section class="detail-section state-axes" aria-label="三维状态">${axes.map(([label, status, fallback]) => `
    <div class="state-axis"><span>${escapeHtml(label)}</span><strong>${escapeHtml(status?.label || fallback)}</strong>
      <small>依据：${escapeHtml(sourceLabel(status?.source))}</small></div>`).join("")}</section>`;
}

function evidenceSection(evidence) {
  if (!Array.isArray(evidence) || !evidence.length) return `<section class="detail-section"><h3>原话依据</h3><p class="detail-note">尚无可追溯的原始消息；当前结论需进一步核对。</p></section>`;
  const quote = (item) => `<article class="evidence-quote" data-evidence-id="${escapeHtml(item.id)}">
    <header><strong>${escapeHtml(item.author || "发言人未记录")}</strong><time>${escapeHtml(formatTime(item.timestamp))}</time></header>
    <blockquote>${escapeHtml(item.text || "原始消息内容缺失")}</blockquote>
    <footer>${escapeHtml(sourceLabel(item.source))} · ${escapeHtml(item.id)}</footer></article>`;
  return `<section class="detail-section evidence-drawer" aria-label="原话依据"><h3>原话依据 · ${evidence.length} 条</h3>
    <p class="detail-note">外环开关仅控制画布；这里始终保留可追溯原话。</p>
    ${evidence.slice(-4).map(quote).join("")}
    ${evidence.length > 4 ? `<details class="evidence-more"><summary>查看更早的 ${evidence.length - 4} 条原话</summary>${evidence.slice(0, -4).map(quote).join("")}</details>` : ""}</section>`;
}

function lifecycleSection(lifecycle) {
  if (!Array.isArray(lifecycle) || !lifecycle.length) return "";
  return `<details class="detail-section lifecycle-section"><summary>生命周期 · ${lifecycle.length} 条关联记录</summary>
    <p class="detail-note">仅依据记录间明确的关联聚合；以下顺序不代表完整历史回放。</p>
    <ol>${lifecycle.map((item) => `<li><strong>${escapeHtml(KIND_LABEL[item.type] || ({ candidate: "候选意图", candidate_intent: "候选意图" }[item.type]) || item.type)}</strong>
      <span>${escapeHtml(STATUS_LABEL[item.status] || item.status || "状态未记录")}</span>
      <small>${escapeHtml(item.id)} · ${escapeHtml(formatTime(item.updatedAt || item.createdAt))}</small></li>`).join("")}</ol></details>`;
}

function sourceLabel(source) {
  const fieldSource = String(source || "").match(/^(goal|intent|task|agent_task)\.(.+)$/);
  if (fieldSource) return `${KIND_LABEL[fieldSource[1]]}记录 · ${fieldSource[2]}`;
  return ({ unavailable: "尚无明确记录", structured_record: "已记录的结构化状态", record_status: "记录状态",
    accepted_scope: "系统已记录的陈述", agent_task: "GM 执行记录",
    accepted_record: "系统已接受记录", explicit_status: "明确状态字段", human: "成员发言", member: "成员发言",
    user: "成员发言", message: "原始群聊消息", gm: "GM 输出", assistant: "GM 输出", executor: "执行回执",
    unknown: "来源待明确", inferred: "系统推断，需核对", not_observed: "未发现执行记录" })[source] || source || "来源未记录";
}

function compactText(value, limit) {
  const text = String(value || "").replace(/\s+/g, " ");
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}

function timelineSection(title, values) {
  if (!Array.isArray(values) || !values.length) return "";
  return `
    <section class="detail-section">
      <h3>${escapeHtml(title)}</h3>
      <div class="intent-timeline">
        ${values.map((value, index) => `
          <div class="intent-event ${index === values.length - 1 ? "is-latest" : ""}">
            <span class="intent-event-label">${index === values.length - 1 ? "此刻" : `动态 ${index + 1}`}</span>
            ${escapeHtml(displayValue(value))}
          </div>
        `).join("")}
      </div>
    </section>
  `;
}

function displayValue(value) {
  if (value == null) return "";
  if (typeof value === "string") return value;
  if (typeof value === "object") return value.changedText || value.summary || value.label || value.title || value.name || value.id || JSON.stringify(value);
  return String(value);
}

function personInitial(value) {
  const text = String(value || "GM").trim();
  const clean = text.replace(/^@/, "").split(/[·-]/, 1)[0].trim() || text;
  return clean.slice(Math.max(0, clean.length - 2));
}

function detailField(label, value) {
  return `<div class="detail-field"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value || "—")}</strong></div>`;
}

function statusTone(status) {
  if (["blocked", "failed"].includes(status)) return "danger";
  if (status === "completed") return "success";
  if (["forming", "awaiting_confirmation", "awaiting_authorization"].includes(status)) return "waiting";
  return "";
}

function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }).format(date);
}

function formatDeadline(value) {
  if (!value) return "持续推进";
  const text = String(value);
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
  const date = new Date(text);
  if (Number.isNaN(date.getTime())) return text;
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }).format(date);
}

function displayBadgeValue(badge) {
  const value = badge?.value ?? "";
  return /截止|时间|节点/.test(String(badge?.label || "")) ? formatDeadline(value) : String(value);
}

async function responseError(response) {
  try {
    const payload = await response.json();
    return typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail);
  } catch {
    return `${response.status} ${response.statusText}`;
  }
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}
