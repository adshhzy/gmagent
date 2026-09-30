import { createStateMapPanel } from "./state-map-panel.js?v=20260911-4";
import { resolveRequestedGroup, runtimeProblem, RefreshGate, installReplayFrameBridge, configureReplayEmbedding } from "./task-center-state.js?v=20260911-4";

configureReplayEmbedding(window, document.body);

const state = {
  groups: [],
  groupKey: "",
  snapshot: null,
  dispatcher: { available: false, service: "", items: [], error: null },
  activities: [],
  selectedId: "",
  groupSearch: "",
  taskSearch: "",
  filter: "all",
  refreshing: false,
  runtime: null,
  runtimeError: "",
  pinnedSourceId: new URLSearchParams(window.location.search).get("sourceId") || "",
};
const refreshGate = new RefreshGate();

const elements = {
  groupCount: document.querySelector("#groupCount"),
  groupSearch: document.querySelector("#groupSearch"),
  groupList: document.querySelector("#groupList"),
  groupTitle: document.querySelector("#groupTitle"),
  groupMeta: document.querySelector("#groupMeta"),
  openChatLink: document.querySelector("#openChatLink"),
  autoRefresh: document.querySelector("#autoRefresh"),
  refreshBtn: document.querySelector("#refreshBtn"),
  sourceBanner: document.querySelector("#sourceBanner"),
  sourceTitle: document.querySelector("#sourceTitle"),
  sourceDetail: document.querySelector("#sourceDetail"),
  summaryCards: document.querySelector("#summaryCards"),
  filterTabs: document.querySelector("#filterTabs"),
  taskSearch: document.querySelector("#taskSearch"),
  taskList: document.querySelector("#taskList"),
  taskDetail: document.querySelector("#taskDetail"),
  toastRegion: document.querySelector("#toastRegion"),
};

const stateMapPanel = createStateMapPanel({
  getGroupKey: () => state.groupKey,
  showToast,
  getSourceId: () => state.pinnedSourceId,
  canRefresh: () => Boolean(state.runtime && !state.runtimeError),
  onViewChange: () => queueMicrotask(() => refreshSelectedGroup()),
  onGraphStatus: renderGraphStatus,
});

bindEvents();
await initialize();
if (new URLSearchParams(window.location.search).get("replayFrame") === "true" && window.parent !== window && state.runtime && !state.runtimeError) {
  installReplayFrameBridge({ host: window, initialRequestId: new URLSearchParams(window.location.search).get("replayRequestId"),
    getSourceId: () => state.pinnedSourceId, applyFrame: async frame => {
    if (!state.groups.some(group => group.groupKey === frame.groupKey)) throw new Error("未知回放群组");
    if (state.runtimeError) await refreshRuntimeInfo();
    state.groupKey = frame.groupKey;
    state.selectedId = "";
    const url = new URL(window.location.href);
    for (const [key, value] of Object.entries({ groupKey: frame.groupKey, replayTurn: frame.turn,
      replayMessageId: frame.messageId, replayRequestId: frame.requestId })) url.searchParams.set(key, String(value));
    window.history.replaceState({}, "", url);
    renderGroups();
    renderHeader();
    await stateMapPanel.setReplayFrame(frame);
  } });
}
window.setInterval(() => {
  if (elements.autoRefresh.checked) refreshSelectedGroup({ quiet: true });
}, 5000);

async function initialize() {
  try {
    await refreshRuntimeInfo();
    const response = await fetchJson("/api/v1/groups");
    state.groups = response.groups || [];
    renderGroups();
    const requested = new URLSearchParams(window.location.search).get("groupKey")?.trim();
    const selection = resolveRequestedGroup(state.groups, requested);
    state.groupKey = selection.groupKey;
    if (selection.missing) {
      renderEmptyWorkspace("指定群组不在当前数据源中");
      elements.groupMeta.textContent = `未找到 ${selection.missing}。没有自动切换到其他群，请核对数据源或从左侧明确选择。`;
      elements.sourceBanner.className = "source-banner warning";
      elements.sourceTitle.textContent = "群组未找到 · 未自动切群";
      elements.sourceDetail.textContent = runtimeLabel();
      stateMapPanel.reset();
      stateMapPanel.markStale("指定群组不存在于当前数据源。请核对数据源，或从左侧明确选择一个群组。");
      return;
    }
    if (state.groupKey) await refreshSelectedGroup({ runtimeVerified: true });
    else renderEmptyWorkspace("还没有持久化群组");
  } catch (error) {
    renderEmptyWorkspace(state.runtimeError ? "数据源或版本校验未通过" : "群组 API 连接失败");
    elements.sourceBanner.className = "source-banner warning";
    elements.sourceTitle.textContent = "已暂停读取";
    elements.sourceDetail.textContent = error.message;
    stateMapPanel.markStale(error.message);
    showToast(error.message, "error");
  }
}

function bindEvents() {
  elements.groupSearch.addEventListener("input", () => {
    state.groupSearch = elements.groupSearch.value.trim().toLocaleLowerCase();
    renderGroups();
  });
  elements.groupList.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-group-key]");
    if (!button || button.dataset.groupKey === state.groupKey) return;
    state.groupKey = button.dataset.groupKey;
    state.selectedId = "";
    state.snapshot = null;
    state.activities = [];
    state.dispatcher = { available: false, items: [] };
    refreshGate.reset();
    stateMapPanel.reset();
    setGroupQuery(state.groupKey);
    renderGroups();
    await refreshSelectedGroup();
  });
  elements.refreshBtn.addEventListener("click", () => refreshSelectedGroup());
  elements.filterTabs.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-filter]");
    if (!button) return;
    state.filter = button.dataset.filter;
    renderFilterTabs();
    renderTaskList();
  });
  elements.taskSearch.addEventListener("input", () => {
    state.taskSearch = elements.taskSearch.value.trim().toLocaleLowerCase();
    renderTaskList();
  });
  elements.taskList.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-activity-id]");
    if (!button) return;
    state.selectedId = button.dataset.activityId;
    renderTaskList();
    renderDetail();
  });
}

async function refreshSelectedGroup({ quiet = false, runtimeVerified = false } = {}) {
  if (!state.groupKey) return;
  const groupKey = state.groupKey;
  const view = document.body.classList.contains("map-active") ? "map" : "list";
  const ticket = refreshGate.begin(`${groupKey}:${view}`);
  if (!ticket) return;
  state.refreshing = true;
  elements.refreshBtn.disabled = true;
  elements.refreshBtn.textContent = "刷新中…";
  if (!quiet) setSourceLoading();
  try {
    if (!runtimeVerified) await refreshRuntimeInfo();
    if (!refreshGate.current(ticket, `${state.groupKey}:${document.body.classList.contains("map-active") ? "map" : "list"}`)) return;
    if (view === "map") {
      // Maps consume the committed read-only projection. Hydrating the legacy
      // /state endpoint may migrate a runtime; dispatcher reads are unnecessary.
      renderGroups();
      renderHeader();
      await stateMapPanel.refresh({ quiet });
      return;
    }
    const encoded = encodeURIComponent(groupKey);
    const [snapshotResult, dispatchResult] = await Promise.allSettled([
      fetchJson(`/api/v1/groups/${encoded}/state`),
      fetchJson(`/api/task-dispatches?groupKey=${encoded}&limit=500`),
    ]);
    if (!refreshGate.current(ticket, `${state.groupKey}:${document.body.classList.contains("map-active") ? "map" : "list"}`)) return;
    if (snapshotResult.status === "rejected") throw snapshotResult.reason;
    state.snapshot = snapshotResult.value;
    state.dispatcher = dispatchResult.status === "fulfilled"
      ? dispatchResult.value
      : { available: false, service: "", items: [], error: dispatchResult.reason?.message };
    state.activities = buildActivities(state.snapshot, state.dispatcher.items || []);
    if (!state.activities.some((item) => item.id === state.selectedId)) {
      state.selectedId = state.activities[0]?.id || "";
    }
    renderAll();
    await stateMapPanel.refresh({ quiet });
  } catch (error) {
    if (!refreshGate.current(ticket, `${state.groupKey}:${document.body.classList.contains("map-active") ? "map" : "list"}`)) return;
    if (!quiet) showToast(`刷新失败：${error.message}`, "error");
    elements.sourceBanner.className = "source-banner warning";
    elements.sourceTitle.textContent = "真实群状态读取失败";
    elements.sourceDetail.textContent = error.message;
    stateMapPanel.markStale(error.message);
  } finally {
    if (ticket.revision === refreshGate.revision) {
      refreshGate.finish(ticket);
      state.refreshing = false;
      elements.refreshBtn.disabled = false;
      elements.refreshBtn.textContent = "立即刷新";
    }
  }
}

async function refreshRuntimeInfo() {
  let info;
  try {
    info = await fetchJson("/api/v1/visualization/info");
  } catch (error) {
    state.runtimeError = `无法确认可视化数据源：${error.message}`;
    throw new Error(state.runtimeError);
  }
  const problem = runtimeProblem(info, state.pinnedSourceId);
  state.runtimeError = problem;
  if (problem) throw new Error(problem);
  state.runtime = info;
  state.pinnedSourceId ||= info.sourceId;
  const url = new URL(window.location.href);
  url.searchParams.set("sourceId", state.pinnedSourceId);
  url.searchParams.set("projection", "1.4");
  window.history.replaceState({}, "", url);
  if (info.readOnlyPreview) {
    // This deployment intentionally exposes visualization only, without agent
    // runtime restoration, writes, dispatchers or model calls.
    const listTab = document.querySelector('[data-view="list"]');
    if (listTab) { listTab.disabled = true; listTab.title = "当前为只读脑图预览，协作流请使用完整服务"; }
    if (!document.body.classList.contains("map-active")) document.querySelector('[data-view="map"]')?.click();
    document.querySelectorAll('.sidebar-footer a, #openChatLink').forEach((link) => link.classList.add("hidden"));
  }
}

function runtimeLabel() {
  const info = state.runtime;
  return info ? `${info.readOnlyPreview ? "原库只读预览" : "已提交状态"} · ${info.storageKind} ${info.sourceId} · 前端 ${info.frontendVersion} · 投影 ${info.projectionVersion} · 构建 ${info.buildId}` : "数据源尚未验证";
}

function renderGraphStatus({ payload, error, stale, checkedAt } = {}) {
  if (payload?.groupKey && payload.groupKey !== state.groupKey) return;
  const problem = payload?.runtime ? runtimeProblem(payload.runtime, state.pinnedSourceId) : "";
  if (problem) state.runtimeError = problem;
  elements.sourceBanner.className = `source-banner${error || stale || problem ? " warning" : ""}`;
  elements.sourceTitle.textContent = error || stale || problem
    ? (payload ? "同步未完成 · 仅保留上次成功快照" : "同步未完成 · 暂无可用快照")
    : "工作轨迹已同步 · 只读投影";
  elements.sourceDetail.textContent = [problem || error?.message || error, runtimeLabel(), checkedAt ? `检查 ${formatTime(checkedAt)}` : ""].filter(Boolean).join(" · ");
}

function renderAll() {
  renderGroups();
  renderHeader();
  renderSourceBanner();
  renderSummary();
  renderFilterTabs();
  renderTaskList();
  renderDetail();
}

function renderGroups() {
  const groups = state.groups.filter((group) => {
    if (!state.groupSearch) return true;
    return [group.displayName, group.platform, group.groupKey, group.groupId, group.profileTitle]
      .filter(Boolean)
      .join(" ")
      .toLocaleLowerCase()
      .includes(state.groupSearch);
  });
  elements.groupCount.textContent = state.groupSearch
    ? `${groups.length} / ${state.groups.length} 个群组`
    : `${state.groups.length} 个持久化群组`;
  if (!groups.length) {
    elements.groupList.innerHTML = '<div class="sidebar-empty">没有匹配的群组</div>';
    return;
  }
  elements.groupList.innerHTML = groups.map((group) => {
    const colors = avatarColors(group.groupKey);
    return `
      <button class="group-item ${group.groupKey === state.groupKey ? "active" : ""}" type="button" data-group-key="${escapeHtml(group.groupKey)}">
        <span class="group-avatar" style="--avatar-a:${colors[0]};--avatar-b:${colors[1]}">${escapeHtml(groupInitial(group.displayName))}</span>
        <span class="group-copy">
          <strong>${escapeHtml(group.displayName || group.groupId || group.groupKey)}</strong>
          <span>${escapeHtml(group.platform || "unknown")} · ${escapeHtml(relativeTime(group.updatedAt))}</span>
          <span>${escapeHtml(group.groupKey)}</span>
        </span>
      </button>
    `;
  }).join("");
}

function renderHeader() {
  const group = state.snapshot?.group || selectedGroup() || {};
  elements.groupTitle.textContent = group.displayName || group.groupId || group.groupKey || "未命名群组";
  elements.groupMeta.textContent = [
    group.platform === "gm-chat-simulator" ? "模拟群聊 · 存量识别结果" : "",
    group.platform,
    group.memberCount != null ? `${group.memberCount} 位成员` : "",
    group.model,
    group.groupKey,
  ].filter(Boolean).join(" · ");
  const isSimulator = group.platform === "gm-chat-simulator";
  elements.openChatLink.classList.toggle("hidden", !isSimulator || Boolean(state.runtime?.readOnlyPreview));
  if (isSimulator) {
    elements.openChatLink.href = `/chat-simulator?groupKey=${encodeURIComponent(group.groupKey)}`;
  }
}

function renderSourceBanner() {
  const endpoint = `/api/v1/groups/${state.groupKey}/state`;
  if (state.dispatcher.available) {
    elements.sourceBanner.className = "source-banner";
    elements.sourceTitle.textContent = "真实数据源已连接";
    elements.sourceDetail.textContent = `${runtimeLabel()} · ${endpoint} · Dispatcher ${state.dispatcher.service} · ${state.dispatcher.items.length} 条本群派发记录`;
  } else {
    elements.sourceBanner.className = "source-banner warning";
    elements.sourceTitle.textContent = "群状态已连接，Dispatcher 暂不可用";
    elements.sourceDetail.textContent = `${runtimeLabel()} · ${endpoint} 可用；派发库：${state.dispatcher.error || "服务未启动"}`;
  }
}

function setSourceLoading() {
  elements.sourceBanner.className = "source-banner loading";
  const isMap = document.body.classList.contains("map-active");
  elements.sourceTitle.textContent = isMap ? "正在核对工作轨迹" : "正在刷新真实数据";
  elements.sourceDetail.textContent = isMap ? "校验数据源与版本，读取已提交的只读投影" : "读取群状态 API 与 Dispatcher 持久化记录";
}

function renderSummary() {
  const pendingCandidates = state.activities.filter((item) => item.kind === "candidate" && !isTerminal(item.status)).length;
  const formalTasks = state.activities.filter((item) => item.kind === "agent_task").length;
  const dispatchRecords = (state.dispatcher.items || []).length;
  const running = state.activities.filter((item) => ["received", "plan_ready", "awaiting_dispatch", "ready_to_submit", "queued", "submitted", "running", "dispatched"].includes(normalizeStatus(item.status))).length;
  const blocked = state.activities.filter((item) => statusFamily(item.status) === "blocked").length;
  const cards = [
    ["待确认意图", pendingCandidates, "Candidate 尚未正式化"],
    ["已创建 AgentTask", formalTasks, "任务信封 / 任务拆解入口"],
    ["Dispatcher 记录", dispatchRecords, state.dispatcher.available ? "来自持久派发表" : "派发服务不可用"],
    ["派发 / 执行中", running, "含排队、运行与待提交"],
    ["阻塞 / 抑制", blocked, "未真正执行，需检查原因"],
  ];
  elements.summaryCards.innerHTML = cards.map(([label, value, note]) => `
    <article class="summary-card"><span>${label}</span><strong>${value}</strong><small>${note}</small></article>
  `).join("");
}

function renderFilterTabs() {
  [...elements.filterTabs.querySelectorAll("button[data-filter]")].forEach((button) => {
    const active = button.dataset.filter === state.filter;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  });
}

function filteredActivities() {
  return state.activities.filter((item) => {
    if (state.filter !== "all" && activityFamily(item) !== state.filter) return false;
    if (!state.taskSearch) return true;
    return [item.title, item.objective, item.agent, item.id, item.recordId, item.status, item.kind]
      .filter(Boolean)
      .join(" ")
      .toLocaleLowerCase()
      .includes(state.taskSearch);
  });
}

function renderTaskList() {
  const activities = filteredActivities();
  if (!activities.length) {
    elements.taskList.innerHTML = '<div class="list-empty"><strong>当前筛选下没有任务</strong><span>可切换状态或清除搜索关键词</span></div>';
    return;
  }
  elements.taskList.innerHTML = activities.map((item) => `
    <button class="task-row ${item.id === state.selectedId ? "active" : ""}" type="button" data-activity-id="${escapeHtml(item.id)}">
      <span class="phase-line ${escapeHtml(item.kind)}"></span>
      <span class="task-row-main">
        <span class="task-row-top">
          <strong>${escapeHtml(item.title || "未命名任务")}</strong>
          <span class="status-badge ${statusTone(item.status)}">${escapeHtml(statusLabel(item.status))}</span>
        </span>
        <span class="task-objective">${escapeHtml(item.objective || item.reason || "暂无任务说明")}</span>
        <span class="task-row-meta">
          <span>${escapeHtml(kindLabel(item.kind))}</span>
          <span>${escapeHtml(item.agent || "尚未分配 Agent")}</span>
          <span>${escapeHtml(relativeTime(item.updatedAt || item.createdAt))}</span>
        </span>
      </span>
    </button>
  `).join("");
}

function renderDetail() {
  const item = state.activities.find((candidate) => candidate.id === state.selectedId);
  if (!item) {
    elements.taskDetail.innerHTML = '<div class="detail-empty"><span>⌁</span><strong>没有可显示的任务记录</strong><p>群状态中尚未出现 Candidate、AgentTask 或派发命令。</p></div>';
    return;
  }
  const sourceMessage = findMessage(item.messageId);
  const dispatch = item.dispatch;
  const error = item.error || dispatch?.last_error || "";
  elements.taskDetail.innerHTML = `
    <div class="detail-kicker">
      <span class="type-badge">${escapeHtml(kindLabel(item.kind))}</span>
      <span class="status-badge ${statusTone(item.status)}">${escapeHtml(statusLabel(item.status))}</span>
      ${dispatch ? '<span class="status-badge success">Dispatcher 已入库</span>' : ""}
    </div>
    <h2 class="detail-title">${escapeHtml(item.title || "未命名任务")}</h2>
    <p class="detail-objective">${escapeHtml(item.objective || item.reason || "暂无任务说明")}</p>
    <div class="detail-grid">
      ${detailField("分配 Agent", item.agent || "尚未分配")}
      ${detailField("当前状态", statusLabel(item.status))}
      ${detailField("业务记录 ID", item.recordId || item.id)}
      ${detailField("来源消息 ID", item.messageId || "—")}
      ${detailField("创建时间", formatTime(item.createdAt))}
      ${detailField("更新时间", formatTime(item.updatedAt || item.createdAt))}
    </div>
    ${sourceMessage ? `
      <section class="detail-section">
        <h3>来源群消息</h3>
        <div class="message-evidence">
          <strong>${escapeHtml(messageAuthor(sourceMessage))}</strong>
          <span>${escapeHtml(formatTime(messageTime(sourceMessage)))} · ${escapeHtml(sourceMessage.id || "")}</span>
          <p>${escapeHtml(messageText(sourceMessage))}</p>
        </div>
      </section>
    ` : ""}
    ${dispatch ? `
      <section class="detail-section">
        <h3>真实 Dispatcher 持久化记录</h3>
        <div class="dispatch-box">
          ${dispatchLine("Dispatch ID", dispatch.id)}
          ${dispatchLine("事件类型", dispatch.event_type)}
          ${dispatchLine("派发状态", statusLabel(dispatch.status))}
          ${dispatchLine("执行状态", dispatch.execution_status || "—")}
          ${dispatchLine("执行 ID", dispatch.execution_id || "—")}
          ${dispatchLine("重试次数", String(dispatch.attempts ?? 0))}
          ${dispatchLine("执行图 SHA-256", dispatch.graph_sha256 || "—")}
        </div>
      </section>
    ` : ""}
    ${item.reason ? `<section class="detail-section"><h3>判定 / 抑制原因</h3><div class="message-evidence"><p>${escapeHtml(item.reason)}</p></div></section>` : ""}
    ${error ? `<section class="detail-section"><h3>错误信息</h3><div class="error-box">${escapeHtml(error)}</div></section>` : ""}
    <details class="raw-json">
      <summary>查看原始 API JSON</summary>
      <pre>${escapeHtml(JSON.stringify({ record: item.raw, dispatcher: dispatch || null }, null, 2))}</pre>
    </details>
  `;
}

function buildActivities(snapshot, dispatches) {
  const messages = snapshot.messages || [];
  const goals = new Map((snapshot.goalTracks || snapshot.goal_tracks || []).map((goal) => [String(goal.id || ""), goal]));
  const activities = [];
  (snapshot.candidates || []).forEach((candidate) => {
    const task = candidate.event?.task_description || candidate.task_description || {};
    activities.push({
      id: `candidate:${candidate.id}`,
      recordId: candidate.id,
      kind: "candidate",
      title: task.title || task.objective || "待确认任务意图",
      objective: task.objective || task.deliverable || "",
      agent: actorName(task.owner) || actorNames(task.participants).find((name) => /agent/i.test(name)) || "",
      status: candidate.status || "pending",
      reason: candidate.reason || candidate.event?.reason_summary || "",
      messageId: candidate.message_id || candidate.origin_message_id,
      createdAt: candidate.created_at,
      updatedAt: candidate.updated_at,
      raw: candidate,
    });
  });
  (snapshot.agentTasks || snapshot.agent_tasks || []).forEach((task) => {
    activities.push({
      id: `agent_task:${task.id}`,
      recordId: task.id,
      kind: "agent_task",
      title: task.task_title || task.title || task.objective || "Agent 任务",
      objective: task.objective || task.deliverable || "",
      agent: actorName(task.target_agent) || actorName(task.owner) || actorNames(task.recommended_team).join("、") || "",
      status: task.execution_status || task.status || "created",
      reason: task.planning_blocked_diagnosis?.summary || task.blocking_reason || "",
      error: task.planning_error || task.error || "",
      messageId: task.lifecycle_message_id || task.created_from_message_id || task.source_message_id,
      createdAt: task.created_at,
      updatedAt: task.updated_at || task.execution?.occurred_at,
      raw: task,
    });
  });

  const commandMap = new Map();
  (snapshot.actionPlans || snapshot.action_plans || []).forEach((plan) => {
    (plan.effective_execution_commands || []).forEach((command) => {
      commandMap.set(String(command.id || ""), commandActivity(command, plan, goals, false));
    });
    (plan.suppressed_commands || []).filter((command) => command.command_type).forEach((command) => {
      commandMap.set(String(command.id || ""), commandActivity(command, plan, goals, true));
    });
  });
  activities.push(...commandMap.values());

  const byCommand = new Map(activities.filter((item) => item.commandId).map((item) => [item.commandId, item]));
  const byAgentTask = new Map(activities.filter((item) => item.kind === "agent_task").map((item) => [item.recordId, item]));
  dispatches.forEach((dispatch) => {
    const commandId = dispatch.payload?.command?.id;
    let target = commandId ? byCommand.get(String(commandId)) : null;
    if (!target) target = byAgentTask.get(String(dispatch.agent_task_id || ""));
    if (target) {
      target.dispatch = dispatch;
      target.status = dispatch.execution_status || dispatch.status || target.status;
      target.updatedAt = dispatch.updated_at || target.updatedAt;
      target.error = dispatch.last_error || target.error;
      return;
    }
    const agentTask = dispatch.payload?.agentTask || {};
    const goal = dispatch.payload?.goal || {};
    const command = dispatch.payload?.command || {};
    activities.push({
      id: `dispatch:${dispatch.id}`,
      recordId: dispatch.id,
      kind: "dispatch",
      title: agentTask.task_title || agentTask.title || goal.goal || command.payload?.goal || "派发任务",
      objective: agentTask.objective || goal.goal || command.payload?.goal || "",
      agent: actorName(agentTask.target_agent) || actorNames(agentTask.recommended_team).join("、") || command.executor?.name || command.executor?.id || "",
      status: dispatch.execution_status || dispatch.status || "received",
      reason: "",
      error: dispatch.last_error || "",
      messageId: dispatch.payload?.sourceMessageId || goal.anchor_message_id,
      createdAt: dispatch.created_at,
      updatedAt: dispatch.updated_at,
      dispatch,
      raw: dispatch,
    });
  });
  const messageOrder = new Map(messages.map((message, index) => [String(message.id || ""), index]));
  return activities.sort((a, b) => {
    const time = timeValue(b.updatedAt || b.createdAt) - timeValue(a.updatedAt || a.createdAt);
    if (time) return time;
    return (messageOrder.get(String(b.messageId)) || 0) - (messageOrder.get(String(a.messageId)) || 0);
  });
}

function commandActivity(command, plan, goals, suppressed) {
  const goal = goals.get(String(command.goal_id || "")) || {};
  const binding = goal.execution_binding || {};
  const bound = String(binding.command_id || goal.last_execution_command_id || "") === String(command.id || "");
  return {
    id: `command:${command.id}`,
    recordId: command.id,
    commandId: String(command.id || ""),
    kind: "dispatch",
    title: command.payload?.goal || goal.goal || mapCommandType(command.command_type),
    objective: command.payload?.goal || goal.goal || "",
    agent: command.executor?.name || command.executor?.id || goal.facts?.target_agent || "",
    status: suppressed
      ? "suppressed"
      : (bound ? (binding.status || goal.status || command.status || "dispatched") : (command.status || "dispatch_requested")),
    reason: command.suppression_reason || (command.blocking_reason_codes || []).join("、") || "",
    messageId: command.payload?.reply_to_message_id || goal.reply_to_message_id || goal.anchor_message_id,
    createdAt: command.created_at || plan.created_at,
    updatedAt: command.updated_at || command.created_at || plan.updated_at || plan.created_at,
    raw: command,
  };
}

function activityFamily(item) {
  if (item.kind === "candidate") return "candidate";
  const family = statusFamily(item.status);
  if (family === "blocked") return "blocked";
  if (family === "terminal") return "terminal";
  if (item.dispatch || item.kind === "dispatch") return "dispatched";
  return "created";
}

function statusFamily(status) {
  const value = normalizeStatus(status);
  if (["blocked", "suppressed", "failed", "cancelled", "canceled", "rejected", "planning_blocked"].some((part) => value.includes(part))) return "blocked";
  if (["completed", "succeeded", "done", "superseded"].includes(value)) return "terminal";
  return "active";
}

function isTerminal(status) {
  return ["blocked", "terminal"].includes(statusFamily(status));
}

function statusTone(status) {
  const value = normalizeStatus(status);
  if (statusFamily(value) === "blocked") return "danger";
  if (statusFamily(value) === "terminal") return "success";
  if (["pending", "collecting", "awaiting_confirmation", "pending_human_confirmation"].includes(value)) return "waiting";
  if (["created", "ready_to_plan", "planning", "dispatch_requested", "received", "plan_ready", "ready_to_submit", "queued", "running", "dispatched"].includes(value)) return "";
  return "muted";
}

function statusLabel(status) {
  const value = normalizeStatus(status);
  return {
    pending: "待确认",
    pending_human_confirmation: "待人工确认",
    created: "已创建",
    ready_to_plan: "待拆解",
    planning: "拆解中",
    ready_to_dispatch: "待派发",
    dispatch_ready: "待派发",
    dispatch_requested: "已生成派发指令",
    received: "Dispatcher 已接收",
    plan_ready: "执行图已就绪",
    awaiting_dispatch: "等待派发",
    ready_to_submit: "待提交执行引擎",
    queued: "执行队列中",
    submitted: "已提交",
    dispatched: "已派发",
    running: "执行中",
    completed: "已完成",
    succeeded: "已完成",
    blocked: "已阻塞",
    planning_blocked: "拆解阻塞",
    suppressed: "已抑制",
    failed: "失败",
    cancelled: "已取消",
    canceled: "已取消",
    rejected: "已拒绝",
    superseded: "已替代",
  }[value] || status || "未知";
}

function kindLabel(kind) {
  return { candidate: "任务候选", agent_task: "AgentTask", dispatch: "派发记录" }[kind] || kind;
}

function mapCommandType(type) {
  return {
    invoke_agent: "调用 Agent",
    schedule: "调度 Agent",
    revise_execution: "修订执行",
    amend_execution: "补充执行",
    cancel_execution: "取消执行",
    suspend_execution: "暂停执行",
  }[type] || type || "执行命令";
}

function normalizeStatus(status) {
  return String(status || "").trim().toLocaleLowerCase();
}

function actorNames(values) {
  const items = Array.isArray(values) ? values : (values ? [values] : []);
  return items.map(actorName).filter(Boolean);
}

function actorName(value) {
  if (!value) return "";
  if (typeof value === "string") return value;
  if (typeof value !== "object") return String(value);
  return String(
    value.name
    || value.agent_name
    || value.agentName
    || value.display_name
    || value.displayName
    || value.id
    || "",
  );
}

function selectedGroup() {
  return state.groups.find((group) => group.groupKey === state.groupKey);
}

function findMessage(messageId) {
  if (!messageId) return null;
  return (state.snapshot?.messages || []).find((message) => String(message.id || "") === String(messageId)) || null;
}

function messageAuthor(message) {
  return message.author_name || message.author || message.senderName || message.sender_name || message.senderId || "群成员";
}

function messageText(message) {
  return message.text || message.content || message.body?.text || message.payload?.text || "";
}

function messageTime(message) {
  return message.created_at || message.createdAt || message.timestamp || message.sentAt;
}

function detailField(label, value) {
  return `<div class="detail-field"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value || "—")}</strong></div>`;
}

function dispatchLine(label, value) {
  return `<div><span>${escapeHtml(label)}</span><strong>${escapeHtml(value || "—")}</strong></div>`;
}

function renderEmptyWorkspace(title) {
  elements.groupTitle.textContent = title;
  elements.groupMeta.textContent = "请先在 IM 接入或模拟器中创建群组运行时";
  elements.summaryCards.innerHTML = "";
  elements.taskList.innerHTML = '<div class="list-empty"><strong>暂无数据</strong><span>任务数据会通过 API 自动显示在这里</span></div>';
}

function setGroupQuery(groupKey) {
  const url = new URL(window.location.href);
  url.searchParams.set("groupKey", groupKey);
  window.history.replaceState({}, "", url);
}

function groupInitial(name) {
  const value = String(name || "GM").trim();
  return value.slice(0, 2).toLocaleUpperCase();
}

function avatarColors(seed) {
  const palettes = [
    ["#5b8ff9", "#3370ff"], ["#61d9a5", "#0f9f70"], ["#8b6df6", "#6546d7"],
    ["#f6bd55", "#d97706"], ["#5ad8a6", "#269b7a"], ["#78d3f8", "#3694be"],
  ];
  let hash = 0;
  for (const char of String(seed || "")) hash = ((hash * 31) + char.charCodeAt(0)) >>> 0;
  return palettes[hash % palettes.length];
}

function timeValue(value) {
  const time = Date.parse(value || "");
  return Number.isFinite(time) ? time : 0;
}

function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).format(date);
}

function relativeTime(value) {
  const time = timeValue(value);
  if (!time) return "时间未知";
  const seconds = Math.round((time - Date.now()) / 1000);
  const abs = Math.abs(seconds);
  const formatter = new Intl.RelativeTimeFormat("zh-CN", { numeric: "auto" });
  if (abs < 60) return formatter.format(seconds, "second");
  if (abs < 3600) return formatter.format(Math.round(seconds / 60), "minute");
  if (abs < 86400) return formatter.format(Math.round(seconds / 3600), "hour");
  return formatter.format(Math.round(seconds / 86400), "day");
}

async function fetchJson(url) {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const payload = await response.json();
      detail = payload.detail || detail;
    } catch { /* response is not JSON */ }
    throw new Error(detail);
  }
  return response.json();
}

function showToast(message, type = "") {
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;
  toast.textContent = message;
  elements.toastRegion.appendChild(toast);
  window.setTimeout(() => toast.remove(), 4500);
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}
