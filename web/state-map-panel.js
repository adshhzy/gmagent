const STATUS_STYLE = {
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
};

class StateMapRenderer {
  constructor(container, onSelect) {
    this.container = container;
    this.onSelect = onSelect;
    this.graph = null;
    this.topology = "";
    this.nodeIndex = new Map();
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(container);
  }

  async render(payload) {
    this.nodeIndex = new Map((payload.nodes || []).map((node) => [node.id, node]));
    if (!window.GMAgentG6?.Graph) {
      this.renderFallback(payload);
      return;
    }
    const nodes = payload.nodes.map(toG6Node);
    const layoutEdges = payload.layoutEdges.map((edge) => toG6Edge(edge, true));
    const relationEdges = payload.relationEdges.map((edge) => toG6Edge(edge, false));
    const topology = [
      ...nodes.map((node) => node.id),
      ...layoutEdges.map((edge) => edge.id),
      ...relationEdges.map((edge) => edge.id),
    ].sort().join("|");
    const isFirstRender = !this.graph;
    if (!this.graph) this.createGraph(nodes, layoutEdges);

    if (this.topology === topology) {
      this.graph.updateNodeData(nodes);
      await this.graph.draw();
      return;
    }
    this.topology = topology;
    this.graph.setData({ nodes, edges: layoutEdges });
    await this.graph.render();
    if (relationEdges.length) {
      this.graph.addEdgeData(relationEdges);
      await this.graph.draw();
    }
    if (isFirstRender) await this.fit();
  }

  createGraph(nodes, edges) {
    const { Graph, NodeEvent } = window.GMAgentG6;
    this.container.replaceChildren();
    this.graph = new Graph({
      container: this.container,
      width: Math.max(320, this.container.clientWidth),
      height: Math.max(320, this.container.clientHeight),
      data: { nodes, edges },
      layout: {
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
      behaviors: ["drag-canvas", "zoom-canvas", "click-select", "hover-activate"],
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
        },
      },
      edge: {
        animation: { enter: "fade", exit: "fade" },
      },
    });
    this.graph.on(NodeEvent.CLICK, (event) => {
      const node = this.nodeIndex.get(String(event.target?.id || ""));
      if (node) this.onSelect(node);
    });
  }

  renderFallback(payload) {
    this.container.innerHTML = `
      <div class="state-map-fallback">
        ${(payload.nodes || []).filter((node) => !["group", "lane"].includes(node.kind)).map((node) => `
          <button type="button" data-state-node-id="${escapeHtml(node.id)}">
            <span class="fallback-kind">${escapeHtml(KIND_LABEL[node.kind] || node.kind)}</span>
            <strong>${escapeHtml(node.label)}</strong>
            <small>${escapeHtml(STATUS_LABEL[node.canonicalStatus] || node.sourceStatus)}</small>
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
      await this.graph.fitView({ padding: [76, 64, 56, 64] });
    } catch { /* canvas may be temporarily hidden during a view switch */ }
  }

  resize() {
    if (!this.graph || !this.container.clientWidth || !this.container.clientHeight) return;
    this.graph.resize(this.container.clientWidth, this.container.clientHeight);
  }

  reset() {
    this.topology = "";
    this.nodeIndex.clear();
    if (this.graph) {
      this.graph.destroy();
      this.graph = null;
    }
    this.container.replaceChildren();
  }
}

function toG6Node(node) {
  const style = STATUS_STYLE[node.canonicalStatus] || STATUS_STYLE.observing;
  const root = node.kind === "group";
  const lane = node.kind === "lane";
  const width = root ? 258 : lane ? 158 : node.kind === "message" ? 278 : 300;
  const height = root ? 76 : lane ? 38 : node.subtitle ? 106 : 76;
  const status = STATUS_LABEL[node.canonicalStatus] || node.sourceStatus;
  const changeCount = Number(node.data?.changeCount || 0);
  const owner = String(node.data?.targetAgent || node.data?.owner || "").trim();
  const statusParts = [`${style.signal} ${status}`];
  if (owner) statusParts.push(`@${owner}`);
  if (changeCount) statusParts.push(`${changeCount} 条动态`);
  const statusLine = statusParts.join("  ·  ");
  const progress = String(node.subtitle || "").trim();
  const label = root
    ? `✦ ${node.label}`
    : lane
      ? node.label
    : `${node.label}\n${statusLine}${progress ? `\n${progress}` : ""}`;
  return {
    id: node.id,
    type: "rect",
    data: {
      original: node,
      width,
      height,
      side: node.side,
    },
    style: {
      size: [width, height],
      radius: root ? 24 : lane ? 19 : 20,
      fill: root ? "#28263d" : lane ? "rgba(255,255,255,0)" : style.fill,
      stroke: root ? "#8178ff" : lane ? "rgba(121,113,180,.18)" : style.stroke,
      lineWidth: root ? 1.4 : lane ? 1 : 1.15,
      lineDash: lane ? [3, 5] : undefined,
      labelText: label,
      labelPlacement: "center",
      labelFill: root ? "#ffffff" : lane ? "#77738f" : style.text,
      labelFontSize: root ? 14 : lane ? 11 : 12,
      labelFontWeight: root ? 700 : lane ? 600 : 600,
      labelWordWrap: true,
      labelMaxWidth: width - 34,
      labelMaxLines: 4,
      cursor: "pointer",
      shadowColor: root ? "rgba(73,63,175,.26)" : lane ? "rgba(0,0,0,0)" : style.glow,
      shadowBlur: root ? 24 : lane ? 0 : 18,
      shadowOffsetY: root ? 7 : 5,
    },
  };
}

function toG6Edge(edge, layout) {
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
    type: layout ? "cubic-horizontal" : "quadratic",
    data: { kind: edge.kind, layout },
    style: {
      stroke: layout ? "#c2bde5" : relationColor,
      lineWidth: layout ? 1.7 : 1.8,
      lineDash: layout ? undefined : [6, 4],
      opacity: layout ? 0.72 : 0.72,
      endArrow: !layout,
    },
  };
}

export function createStateMapPanel({ getGroupKey, showToast }) {
  const elements = {
    viewTabs: document.querySelector("#viewTabs"),
    filterTabs: document.querySelector("#filterTabs"),
    graphControls: document.querySelector("#graphControls"),
    graphScopeTabs: document.querySelector("#graphScopeTabs"),
    includeEvidence: document.querySelector("#includeEvidence"),
    fitGraphBtn: document.querySelector("#fitGraphBtn"),
    taskSearch: document.querySelector(".task-search"),
    taskContent: document.querySelector("#taskContent"),
    graphContent: document.querySelector("#graphContent"),
    canvas: document.querySelector("#stateMapCanvas"),
    loading: document.querySelector("#stateMapLoading"),
    detail: document.querySelector("#stateMapDetail"),
    avatars: document.querySelector("#stateMapAvatars"),
    pulseSummary: document.querySelector("#stateMapPulseSummary"),
  };
  if (!elements.canvas) return { refresh: async () => {}, reset: () => {} };
  const query = new URLSearchParams(window.location.search);
  const requestedScope = query.get("scope");
  const panelState = {
    view: query.get("view") === "map" ? "map" : "list",
    scope: ["active", "attention", "all"].includes(requestedScope)
      ? requestedScope
      : "active",
    includeEvidence: query.get("includeEvidence") === "true",
    etag: "",
    payload: null,
    selectedNodeId: "",
    loading: false,
    requestId: 0,
  };
  const renderer = new StateMapRenderer(elements.canvas, (node) => {
    panelState.selectedNodeId = node.id;
    renderDetail(node);
  });

  elements.viewTabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-view]");
    if (!button || button.dataset.view === panelState.view) return;
    panelState.view = button.dataset.view;
    applyView();
    updateViewQuery(panelState.view);
    if (panelState.view === "map") refresh();
  });
  elements.graphScopeTabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-graph-scope]");
    if (!button || button.dataset.graphScope === panelState.scope) return;
    panelState.scope = button.dataset.graphScope;
    renderScopeTabs();
    updateGraphQuery(panelState.scope, panelState.includeEvidence);
    invalidateAndRefresh();
  });
  elements.includeEvidence.addEventListener("change", () => {
    panelState.includeEvidence = elements.includeEvidence.checked;
    updateGraphQuery(panelState.scope, panelState.includeEvidence);
    invalidateAndRefresh();
  });
  elements.includeEvidence.checked = panelState.includeEvidence;

  function invalidateAndRefresh() {
    panelState.etag = "";
    // Let the request-id guard discard an older in-flight response while the
    // newly selected representation starts immediately.
    panelState.requestId += 1;
    panelState.loading = false;
    refresh();
  }
  elements.fitGraphBtn.addEventListener("click", () => renderer.fit());
  applyView();

  async function refresh({ quiet = false } = {}) {
    const groupKey = getGroupKey();
    if (panelState.view !== "map" || !groupKey || panelState.loading) return;
    panelState.loading = true;
    const requestId = ++panelState.requestId;
    elements.loading.classList.remove("hidden");
    renderLoading();
    try {
      const params = new URLSearchParams({
        scope: panelState.scope,
        includeEvidence: String(panelState.includeEvidence),
        maxNodes: "180",
      });
      const headers = { Accept: "application/json" };
      if (panelState.etag) headers["If-None-Match"] = panelState.etag;
      const response = await fetch(
        `/api/v1/groups/${encodeURIComponent(groupKey)}/state-graph?${params}`,
        { headers },
      );
      if (response.status === 304) return;
      if (!response.ok) throw new Error(await responseError(response));
      if (requestId !== panelState.requestId || groupKey !== getGroupKey()) return;
      panelState.etag = response.headers.get("ETag") || "";
      panelState.payload = await response.json();
      await renderer.render(panelState.payload);
      renderPresence(panelState.payload);
      let selected = panelState.payload.nodes.find((node) => node.id === panelState.selectedNodeId);
      if (!selected) {
        selected = defaultFocusNode(panelState.payload.nodes);
        panelState.selectedNodeId = selected?.id || "";
      }
      if (selected) renderDetail(selected);
      else renderEmptyDetail(panelState.payload);
    } catch (error) {
      elements.loading.innerHTML = `<strong>意图星图暂时离线</strong><small>${escapeHtml(error.message)}</small>`;
      if (!quiet) showToast(`意图星图同步失败：${error.message}`, "error");
      return;
    } finally {
      if (requestId === panelState.requestId) {
        panelState.loading = false;
        if (panelState.payload) elements.loading.classList.add("hidden");
      }
    }
  }

  function reset() {
    panelState.etag = "";
    panelState.payload = null;
    panelState.selectedNodeId = "";
    panelState.requestId += 1;
    panelState.loading = false;
    renderer.reset();
    renderPresence(null);
    renderEmptyDetail(null);
  }

  function applyView() {
    const isMap = panelState.view === "map";
    elements.taskContent.classList.toggle("hidden", isMap);
    elements.graphContent.classList.toggle("hidden", !isMap);
    elements.filterTabs.classList.toggle("hidden", isMap);
    elements.taskSearch.classList.toggle("hidden", isMap);
    elements.graphControls.classList.toggle("hidden", !isMap);
    document.body.classList.toggle("map-active", isMap);
    [...elements.viewTabs.querySelectorAll("button[data-view]")].forEach((button) => {
      const active = button.dataset.view === panelState.view;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    });
    renderScopeTabs();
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
    const visible = payload?.summary?.visible ?? workNodes.length;
    const active = payload?.summary?.running ?? 0;
    const changes = workNodes.reduce((total, node) => total + Number(node.data?.changeCount || 0), 0);
    elements.pulseSummary.textContent = payload
      ? `${visible} 条轨迹 · ${active} 条正在推进 · ${changes} 次状态脉冲`
      : "等待首次同步";
  }

  function renderScopeTabs() {
    [...elements.graphScopeTabs.querySelectorAll("button[data-graph-scope]")].forEach((button) => {
      button.classList.toggle("active", button.dataset.graphScope === panelState.scope);
    });
  }

  function renderDetail(node) {
    const data = node.data || {};
    const owner = data.targetAgent || data.owner || "群聊协作";
    const badges = (node.badges || []).map((badge) => `
      <span class="status-badge ${escapeHtml(badge.tone || "")}">${escapeHtml(badge.label)} ${escapeHtml(displayBadgeValue(badge))}</span>
    `).join("");
    elements.detail.innerHTML = `
      <div class="state-detail-hero">
        <span class="state-owner-avatar" aria-label="负责人 ${escapeHtml(owner)}">${escapeHtml(personInitial(owner))}</span>
        <div class="state-detail-copy">
          <div class="detail-kicker">
            <span class="type-badge">${escapeHtml(KIND_LABEL[node.kind] || node.kind)}</span>
            <span class="status-badge ${statusTone(node.canonicalStatus)}">${escapeHtml(STATUS_LABEL[node.canonicalStatus] || node.sourceStatus)}</span>
            ${badges}
          </div>
          <h2 class="detail-title">${escapeHtml(node.label)}</h2>
          <p class="detail-objective">${escapeHtml(node.subtitle || data.objective || data.deliverable || "当前节点没有额外说明")}</p>
        </div>
      </div>
      <div class="detail-grid">
        ${detailField("当前阶段", STATUS_LABEL[node.canonicalStatus] || node.sourceStatus || "—")}
        ${detailField("轨迹负责人", owner)}
        ${detailField("计划节点", formatDeadline(data.deadline))}
        ${detailField("信息完整度", data.readinessScore == null ? "持续补全" : `${data.readinessScore}%`)}
        ${detailField("最近同步", formatTime(data.updatedAt))}
        ${detailField("状态脉冲", `${Number(data.changeCount || node.revision || 0)} 次`)}
        ${node.kind === "action_plan" ? detailField("来源消息", data.sourceMessageId || "—") : ""}
        ${node.kind === "action_plan" ? detailField("有效执行", String(data.commandCount ?? 0)) : ""}
        ${node.kind === "action_plan" ? detailField("规划请求", String(data.planningRequestCount ?? 0)) : ""}
        ${node.kind === "action_plan" ? detailField("已抑制命令", String(data.suppressedCommandCount ?? 0)) : ""}
        ${node.kind === "action_plan" ? detailField("同工作流历史", String(data.planHistoryCount ?? 1)) : ""}
        ${node.kind === "goal" ? detailField("目标变更次数", String(data.changeCount ?? 0)) : ""}
      </div>
      ${arraySection("关联目标 / 工作项", data.goalIds)}
      ${arraySection("有效执行与规划", data.effectiveOutputs)}
      ${timelineSection("进展脉络", data.progressSnapshots)}
      ${timelineSection("最近群聊动态", data.goalMutations || data.recentChanges)}
      ${arraySection("命令抑制原因", data.suppressedReasons)}
      ${arraySection("缺失信息", data.missingFields)}
      ${arraySection("当前依赖", data.dependencies)}
      ${arraySection("已解决依赖", data.resolvedDependencies, "resolved")}
      ${arraySection("约束", data.constraints)}
      ${arraySection("当前风险", data.risks)}
      ${arraySection("已解决风险", data.resolvedRisks, "resolved")}
      ${data.blockingReason ? `<section class="detail-section"><h3>阻塞原因</h3><div class="error-box">${escapeHtml(data.blockingReason)}</div></section>` : ""}
      <details class="raw-json">
        <summary>数据溯源</summary>
        <pre>${escapeHtml(JSON.stringify(node, null, 2))}</pre>
      </details>
    `;
  }

  function renderEmptyDetail(payload) {
    const diagnostics = payload?.diagnostics || {};
    const collapsedPlans = diagnostics.collapsedActionPlanCount || 0;
    elements.detail.innerHTML = `
      <div class="detail-empty">
        <span class="empty-orbit">✦</span>
        <strong>${payload ? "选择一条意图轨迹" : "等待群聊态势同步"}</strong>
        <p>${payload
          ? `此刻有 ${payload.summary?.visible ?? 0} 条工作轨迹浮现；${collapsedPlans} 条后台动作已安静收纳，需要时仍可溯源。`
          : "选择群组并打开意图星图后，这里会呈现每条轨迹的来龙去脉。"}</p>
      </div>
    `;
  }

  return { refresh, reset };
}

function updateViewQuery(view) {
  const url = new URL(window.location.href);
  if (view === "map") url.searchParams.set("view", "map");
  else url.searchParams.delete("view");
  window.history.replaceState({}, "", url);
}

function updateGraphQuery(scope, includeEvidence) {
  const url = new URL(window.location.href);
  if (scope && scope !== "active") url.searchParams.set("scope", scope);
  else url.searchParams.delete("scope");
  if (includeEvidence) url.searchParams.set("includeEvidence", "true");
  else url.searchParams.delete("includeEvidence");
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

function defaultFocusNode(nodes) {
  const priority = { blocked: 0, failed: 0, running: 1, forming: 2, awaiting_confirmation: 2, completed: 3 };
  return (nodes || [])
    .filter((node) => !["group", "lane", "message", "action_plan"].includes(node.kind))
    .sort((left, right) => {
      const statusOrder = (priority[left.canonicalStatus] ?? 4) - (priority[right.canonicalStatus] ?? 4);
      if (statusOrder) return statusOrder;
      return Date.parse(right.data?.updatedAt || "") - Date.parse(left.data?.updatedAt || "");
    })[0] || null;
}

function personInitial(value) {
  const text = String(value || "GM").trim();
  const clean = text.replace(/^@/, "");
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
