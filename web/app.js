const state = {
  activeTab: "decisions",
  lastRuntime: null,
  modelConfig: null,
  presets: [],
  selectedPresetId: "",
  loadedPresetId: "",
  loadedPresetSource: "",
  loadedPresetGroupKey: "",
  presetMessages: [],
  presetGroupMembers: [],
  presetIndex: -1,
  scenarioSource: "regular",
  scenarioEvaluation: null,
  evaluationScore: null,
  evaluationRuntime: null,
  lastLoadedScenarioSource: null,
  presetCompleted: false,
  autoRunActive: false,
  autoRunStopRequested: false,
  messageSubmitting: false,
  batchJobs: [],
  batchJob: null,
  batchRefreshing: false,
  goldenCaseCount: 0,
  goldenCases: [],
  taskGraphJobs: [],
  taskGraphJob: null,
  taskGraphRefreshing: false,
  taskGraphCaseCount: 0,
  taskGraphSuiteHash: "",
  groups: [],
  activeGroupKey: "",
  groupProfiles: [],
  activeGroupProfileId: "",
  activeMembers: [],
  selectedMemberId: "",
  selectedMentions: [],
  mentionActiveIndex: 0,
  mentionCandidates: [],
  mentionContext: null,
  agentTasks: [],
  executionGraphRecords: {},
  executionGraphResult: null,
  executionGraphTaskId: "",
  executionGraphForceMock: false,
  executionGraphLoading: false,
  executionGraphError: "",
  executionGraphErrorDetails: null,
  imOutboxItems: [],
  imFeedError: "",
  lastMessageFeedSignature: ""
};

const els = {
  runtimeLine: document.querySelector("#runtimeLine"),
  metrics: document.querySelector("#metrics"),
  agentTaskCount: document.querySelector("#agentTaskCount"),
  agentTaskList: document.querySelector("#agentTaskList"),
  executionGraphStatus: document.querySelector("#executionGraphStatus"),
  executionGraphBody: document.querySelector("#executionGraphBody"),
  taskCount: document.querySelector("#taskCount"),
  messageForm: document.querySelector("#messageForm"),
  authorInput: document.querySelector("#authorInput"),
  textInput: document.querySelector("#textInput"),
  messageList: document.querySelector("#messageList"),
  imFeedSummary: document.querySelector("#imFeedSummary"),
  taskList: document.querySelector("#taskList"),
  decisionList: document.querySelector("#decisionList"),
  candidateList: document.querySelector("#candidateList"),
  loadPresetBtn: document.querySelector("#loadPresetBtn"),
  autoRunPresetBtn: document.querySelector("#autoRunPresetBtn"),
  presetSelect: document.querySelector("#presetSelect"),
  prevPresetBtn: document.querySelector("#prevPresetBtn"),
  nextPresetBtn: document.querySelector("#nextPresetBtn"),
  presetProgress: document.querySelector("#presetProgress"),
  presetCurrent: document.querySelector("#presetCurrent"),
  evaluationPanel: document.querySelector("#evaluationPanel"),
  evaluationProgress: document.querySelector("#evaluationProgress"),
  evaluationBody: document.querySelector("#evaluationBody"),
  batchEvaluationStatus: document.querySelector("#batchEvaluationStatus"),
  batchEvaluationBody: document.querySelector("#batchEvaluationBody"),
  batchModelSelect: document.querySelector("#batchModelSelect"),
  batchSuiteSelect: document.querySelector("#batchSuiteSelect"),
  batchRepeats: document.querySelector("#batchRepeats"),
  batchHistorySelect: document.querySelector("#batchHistorySelect"),
  startBatchEvaluationBtn: document.querySelector("#startBatchEvaluationBtn"),
  cancelBatchEvaluationBtn: document.querySelector("#cancelBatchEvaluationBtn"),
  taskGraphEvaluationStatus: document.querySelector("#taskGraphEvaluationStatus"),
  taskGraphEvaluationBody: document.querySelector("#taskGraphEvaluationBody"),
  taskGraphModelSelect: document.querySelector("#taskGraphModelSelect"),
  taskGraphRepeats: document.querySelector("#taskGraphRepeats"),
  taskGraphHistorySelect: document.querySelector("#taskGraphHistorySelect"),
  startTaskGraphEvaluationBtn: document.querySelector("#startTaskGraphEvaluationBtn"),
  cancelTaskGraphEvaluationBtn: document.querySelector("#cancelTaskGraphEvaluationBtn"),
  llmSummary: document.querySelector("#llmSummary"),
  llmCallList: document.querySelector("#llmCallList"),
  modelSelect: document.querySelector("#modelSelect"),
  applyModelBtn: document.querySelector("#applyModelBtn"),
  modelStatus: document.querySelector("#modelStatus"),
  realDemoBtn: document.querySelector("#realDemoBtn"),
  demoBtn: document.querySelector("#demoBtn"),
  resetBtn: document.querySelector("#resetBtn"),
  messageSubmitBtn: document.querySelector("#messageSubmitBtn"),
  groupSelect: document.querySelector("#groupSelect"),
  refreshGroupsBtn: document.querySelector("#refreshGroupsBtn"),
  integrationStatus: document.querySelector("#integrationStatus"),
  integrationBody: document.querySelector("#integrationBody"),
  simulatorGroupBadge: document.querySelector("#simulatorGroupBadge"),
  groupProfileSelect: document.querySelector("#groupProfileSelect"),
  activateGroupProfileBtn: document.querySelector("#activateGroupProfileBtn"),
  resetGroupOnLoad: document.querySelector("#resetGroupOnLoad"),
  groupProfilePreview: document.querySelector("#groupProfilePreview"),
  memberCount: document.querySelector("#memberCount"),
  memberRoster: document.querySelector("#memberRoster"),
  selectedSpeaker: document.querySelector("#selectedSpeaker"),
  mentionTriggerBtn: document.querySelector("#mentionTriggerBtn"),
  mentionMenu: document.querySelector("#mentionMenu")
};

els.groupProfileSelect.addEventListener("change", () => {
  renderGroupProfilePreview();
});

els.activateGroupProfileBtn.addEventListener("click", async () => {
  const profileId = els.groupProfileSelect.value;
  if (!profileId) return;
  els.activateGroupProfileBtn.disabled = true;
  try {
    const result = await postJson(
      `/api/simulator/group-profiles/${encodeURIComponent(profileId)}/activate`,
      { reset: els.resetGroupOnLoad.checked }
    );
    state.activeGroupKey = result.group?.groupKey || state.activeGroupKey;
    state.activeGroupProfileId = profileId;
    clearExecutionGraph();
    state.loadedPresetId = "";
    state.loadedPresetSource = "";
    state.loadedPresetGroupKey = "";
    state.presetMessages = [];
    state.presetIndex = -1;
    state.presetCompleted = false;
    state.scenarioEvaluation = null;
    state.evaluationScore = null;
    state.evaluationRuntime = null;
    setComposerText("");
    els.presetProgress.textContent = "未加载";
    els.presetCurrent.textContent = "当前为自由群聊模拟。";
    await loadGroups();
    state.imOutboxItems = [];
    state.imFeedError = "";
    state.lastMessageFeedSignature = "";
    await refresh();
  } finally {
    els.activateGroupProfileBtn.disabled = false;
  }
});

els.memberRoster.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-member-id]");
  if (!button || button.disabled) return;
  selectMember(button.dataset.memberId);
});

els.mentionTriggerBtn.addEventListener("click", () => {
  if (els.textInput.disabled) return;
  insertMentionTrigger();
});

els.mentionTriggerBtn.addEventListener("mousedown", (event) => {
  event.preventDefault();
});

els.mentionMenu.addEventListener("mousedown", (event) => {
  const button = event.target.closest("button[data-mention-member-id]");
  if (!button) return;
  event.preventDefault();
  chooseMention(button.dataset.mentionMemberId);
});

els.textInput.addEventListener("input", () => {
  syncSelectedMentions(els.textInput.value);
  updateMentionMenu();
});

els.textInput.addEventListener("click", () => {
  updateMentionMenu();
});

els.textInput.addEventListener("keydown", (event) => {
  if (els.mentionMenu.classList.contains("hidden")) return;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    const direction = event.key === "ArrowDown" ? 1 : -1;
    const count = state.mentionCandidates.length;
    state.mentionActiveIndex = count
      ? (state.mentionActiveIndex + direction + count) % count
      : 0;
    renderMentionMenu();
    return;
  }
  if (event.key === "Enter" || event.key === "Tab") {
    const member = state.mentionCandidates[state.mentionActiveIndex];
    if (!member) return;
    event.preventDefault();
    chooseMention(member.id);
    return;
  }
  if (event.key === "Escape") {
    event.preventDefault();
    closeMentionMenu();
  }
});

els.textInput.addEventListener("blur", () => {
  window.setTimeout(() => closeMentionMenu(), 120);
});

els.groupSelect.addEventListener("change", async () => {
  state.activeGroupKey = els.groupSelect.value;
  state.imOutboxItems = [];
  state.imFeedError = "";
  state.lastMessageFeedSignature = "";
  state.evaluationRuntime = null;
  state.autoRunStopRequested = true;
  clearExecutionGraph();
  stageSelectedPreset();
  await refresh();
});

els.refreshGroupsBtn.addEventListener("click", async () => {
  els.refreshGroupsBtn.disabled = true;
  try {
    await loadGroups();
    await refresh();
  } finally {
    els.refreshGroupsBtn.disabled = false;
  }
});

els.startBatchEvaluationBtn.addEventListener("click", async () => {
  const model = els.batchModelSelect.value;
  const difficulties = [...document.querySelectorAll('input[name="batchDifficulty"]:checked')]
    .map((input) => input.value);
  if (!model || !difficulties.length) return;
  const repeats = Math.max(1, Math.min(5, Number(els.batchRepeats.value || 1)));
  const suite = els.batchSuiteSelect.value || "core";
  const caseIds = suite === "post_dispatch_lifecycle"
    ? state.goldenCases
      .filter((item) => item.benchmark_scope === "post_dispatch_lifecycle")
      .map((item) => item.id)
    : [];
  els.startBatchEvaluationBtn.disabled = true;
  try {
    state.batchJob = await postJson("/api/evaluation/batch", {
      model,
      difficulties,
      repeats,
      caseIds
    });
    await loadBatchEvaluationJobs(state.batchJob.id);
  } finally {
    renderBatchEvaluation();
  }
});

els.batchSuiteSelect.addEventListener("change", () => {
  els.batchRepeats.value = els.batchSuiteSelect.value === "post_dispatch_lifecycle"
    ? "3"
    : "1";
  renderBatchEvaluation();
});

els.cancelBatchEvaluationBtn.addEventListener("click", async () => {
  if (!state.batchJob?.id) return;
  state.batchJob = await postJson(`/api/evaluation/batch/${encodeURIComponent(state.batchJob.id)}/cancel`, {});
  renderBatchEvaluation();
});

els.batchHistorySelect.addEventListener("change", async () => {
  const jobId = els.batchHistorySelect.value;
  if (!jobId) return;
  state.batchJob = await fetchJson(`/api/evaluation/batch/${encodeURIComponent(jobId)}`);
  renderBatchEvaluation();
});

els.startTaskGraphEvaluationBtn.addEventListener("click", async () => {
  const model = els.taskGraphModelSelect.value;
  const difficulties = [...document.querySelectorAll('input[name="taskGraphDifficulty"]:checked')]
    .map((input) => input.value);
  const datasetSplits = [...document.querySelectorAll('input[name="taskGraphSplit"]:checked')]
    .map((input) => input.value);
  if (!model || !difficulties.length || !datasetSplits.length) return;
  const repeats = Math.max(1, Math.min(5, Number(els.taskGraphRepeats.value || 3)));
  els.startTaskGraphEvaluationBtn.disabled = true;
  try {
    state.taskGraphJob = await postJson("/api/evaluation/task-graph/batch", {
      model,
      difficulties,
      datasetSplits,
      repeats
    });
    await loadTaskGraphEvaluationJobs(state.taskGraphJob.id);
  } finally {
    renderTaskGraphEvaluation();
  }
});

els.cancelTaskGraphEvaluationBtn.addEventListener("click", async () => {
  if (!state.taskGraphJob?.id) return;
  state.taskGraphJob = await postJson(
    `/api/evaluation/task-graph/batch/${encodeURIComponent(state.taskGraphJob.id)}/cancel`,
    {}
  );
  renderTaskGraphEvaluation();
});

els.taskGraphHistorySelect.addEventListener("change", async () => {
  const jobId = els.taskGraphHistorySelect.value;
  if (!jobId) return;
  state.taskGraphJob = await fetchJson(
    `/api/evaluation/task-graph/batch/${encodeURIComponent(jobId)}`
  );
  renderTaskGraphEvaluation();
});

els.messageForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.autoRunActive || state.messageSubmitting) return;
  await sendCurrentMessage();
});

els.autoRunPresetBtn.addEventListener("click", async () => {
  if (state.autoRunActive) {
    state.autoRunStopRequested = true;
    updateInteractionLocks();
    return;
  }
  await runPresetToEnd();
});

els.demoBtn.addEventListener("click", async () => {
  await postJson(scopedUrl("/api/demo"), {
    forceMock: true,
    presetId: getSelectedPresetId(),
    presetSource: state.scenarioSource
  });
  await refresh();
});

els.realDemoBtn.addEventListener("click", async () => {
  await postJson(scopedUrl("/api/demo"), {
    forceMock: false,
    presetId: getSelectedPresetId(),
    presetSource: state.scenarioSource
  });
  await refresh();
});

els.applyModelBtn.addEventListener("click", async () => {
  const model = els.modelSelect.value;
  if (!model) return;
  els.applyModelBtn.disabled = true;
  els.applyModelBtn.textContent = "切换中";
  try {
    const config = await postJson("/api/models", { model });
    state.modelConfig = config;
    renderModelConfig(config);
    await refresh();
  } finally {
    els.applyModelBtn.disabled = false;
    els.applyModelBtn.textContent = "切换模型";
  }
});

els.loadPresetBtn.addEventListener("click", async () => {
  await loadSelectedPresetMessages();
});

els.presetSelect.addEventListener("change", () => {
  state.selectedPresetId = getSelectedPresetId();
  stageSelectedPreset();
});

document.querySelectorAll("[data-scenario-source]").forEach((button) => {
  button.addEventListener("click", async () => {
    const source = button.dataset.scenarioSource;
    if (!source || source === state.scenarioSource) return;
    state.scenarioSource = source;
    state.selectedPresetId = "";
    state.loadedPresetId = "";
    state.loadedPresetSource = "";
    state.loadedPresetGroupKey = "";
    state.presetMessages = [];
    state.presetIndex = -1;
    state.scenarioEvaluation = null;
    state.evaluationScore = null;
    state.evaluationRuntime = null;
    state.presetCompleted = false;
    renderScenarioSourceToggle();
    await loadPresetCatalog();
  });
});

els.prevPresetBtn.addEventListener("click", () => {
  if (!state.presetMessages.length) return;
  state.presetCompleted = false;
  state.presetIndex = Math.max(0, state.presetIndex - 1);
  loadCurrentPresetMessage();
});

els.nextPresetBtn.addEventListener("click", () => {
  if (!state.presetMessages.length) return;
  state.presetCompleted = false;
  state.presetIndex = Math.min(state.presetMessages.length - 1, state.presetIndex + 1);
  loadCurrentPresetMessage();
});

els.resetBtn.addEventListener("click", async () => {
  await postJson(scopedUrl("/api/reset"), {});
  state.presetIndex = state.presetMessages.length ? 0 : -1;
  state.presetCompleted = false;
  state.evaluationRuntime = null;
  clearExecutionGraph();
  loadCurrentPresetMessage();
  await refresh();
});

els.agentTaskList.addEventListener("click", async (event) => {
  const button = event.target.closest(
    "button[data-agent-task-action], button[data-agent-task-graph-action]"
  );
  if (!button || state.executionGraphLoading) return;
  const taskId = button.dataset.agentTaskId;
  if (!taskId) return;
  const action = button.dataset.agentTaskAction || button.dataset.agentTaskGraphAction;
  if (action === "confirm") {
    button.disabled = true;
    try {
      await postJson(
        scopedUrl(`/api/agent-tasks/${encodeURIComponent(taskId)}/confirm`),
        {
          actor: "web-ui",
          reason: "用户在执行图面板确认允许 GM Agent 规划"
        }
      );
      await refresh();
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "view") {
    selectExecutionGraph(taskId);
    return;
  }
  const forceMock = action === "mock";
  await generateExecutionGraph(taskId, forceMock);
});

els.executionGraphBody.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-execution-graph-action]");
  if (!button || state.executionGraphLoading) return;
  const action = button.dataset.executionGraphAction;
  if (action === "download") {
    downloadExecutionGraph();
    return;
  }
  if (action === "regenerate" || action === "mock") {
    const taskId = state.executionGraphTaskId;
    if (!taskId) return;
    await generateExecutionGraph(taskId, action === "mock");
  }
});

els.candidateList.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-candidate-action]");
  if (!button) return;
  const candidateId = button.dataset.candidateId;
  const action = button.dataset.candidateAction;
  if (!candidateId || !action) return;
  button.disabled = true;
  try {
    await postJson(scopedUrl(`/api/candidates/${encodeURIComponent(candidateId)}/${action}`), {
      actor: "web-ui"
    });
    await refresh();
  } finally {
    button.disabled = false;
  }
});

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    state.activeTab = tab.dataset.tab;
    document.querySelectorAll(".tab").forEach((item) => item.classList.toggle("active", item === tab));
    els.decisionList.classList.toggle("hidden", state.activeTab !== "decisions");
    els.candidateList.classList.toggle("hidden", state.activeTab !== "candidates");
  });
});

await loadGroups();
await loadGroupProfiles();
await loadModelConfig();
await loadPresetCatalog();
await loadBatchEvaluationJobs();
await loadTaskGraphEvaluationJobs();
await refresh();
setInterval(refresh, 5000);
setInterval(refreshBatchEvaluation, 2000);
setInterval(refreshTaskGraphEvaluation, 2000);
setInterval(() => loadGroups().catch(() => {}), 10000);

async function refresh() {
  const groupKey = state.activeGroupKey;
  const stateUrl = groupKey
    ? `/api/state?groupKey=${encodeURIComponent(groupKey)}`
    : "/api/state";
  const imFeedUrl = groupKey
    ? `/api/v1/outbox?channel=im&status=&limit=500&groupKey=${encodeURIComponent(groupKey)}`
    : "";
  const [snapshot, imFeed] = await Promise.all([
    fetchJson(stateUrl),
    imFeedUrl
      ? fetchJson(imFeedUrl).catch((error) => ({
          items: [],
          error: error.message || String(error),
        }))
      : Promise.resolve({ items: [] }),
  ]);
  if (groupKey !== state.activeGroupKey) return;
  state.imOutboxItems = imFeed.items || [];
  state.imFeedError = imFeed.error || "";
  if (state.scenarioSource === "golden" && getSelectedPresetId()) {
    try {
      state.evaluationScore = await fetchJson(scopedUrl(`/api/evaluation?presetId=${encodeURIComponent(getSelectedPresetId())}`));
    } catch (_error) {
      state.evaluationScore = null;
    }
  }
  render(snapshot);
}

function render(snapshot) {
  const llmCalls = snapshot.llmCalls || snapshot.llm_calls || [];
  const modelConfig = snapshot.modelConfig || snapshot.model_config;
  if (modelConfig) {
    state.modelConfig = modelConfig;
    renderModelConfig(modelConfig);
  }
  renderMetrics(snapshot.metrics || {});
  renderGroupSimulator(snapshot.group || {});
  renderAgentTasks(snapshot.agentTasks || snapshot.agent_tasks || []);
  renderExecutionGraph();
  renderMessages(
    snapshot.messages || [],
    snapshot.actionPlans || snapshot.action_plans || [],
    state.imOutboxItems,
  );
  renderTasks(snapshot.tasks || []);
  renderDecisions(
    snapshot.decisions || [],
    llmCalls,
    snapshot.goalTracks || snapshot.goal_tracks || [],
    snapshot.actionPlans || snapshot.action_plans || [],
    snapshot.goalDiagnoses || snapshot.goal_diagnoses || [],
  );
  renderCandidates(snapshot.candidates || []);
  renderLlmCalls(
    llmCalls,
    snapshot.actionPlans || snapshot.action_plans || [],
  );
  renderEvaluationPanel(snapshot);
  renderIntegration(snapshot.integration || {}, snapshot.group || {});
  updateRuntime(snapshot.decisions || [], modelConfig);
}

async function loadGroups() {
  const payload = await fetchJson("/api/v1/groups");
  state.groups = payload.groups || [];
  if (!state.activeGroupKey || !state.groups.some((item) => item.groupKey === state.activeGroupKey)) {
    state.activeGroupKey = payload.defaultGroupKey || state.groups[0]?.groupKey || "";
  }
  els.groupSelect.innerHTML = state.groups.map((group) => `
    <option value="${escapeHtml(group.groupKey)}">
      ${escapeHtml(group.displayName)} · ${escapeHtml(group.platform)}
    </option>
  `).join("");
  els.groupSelect.value = state.activeGroupKey;
}

async function loadGroupProfiles() {
  const payload = await fetchJson("/api/simulator/group-profiles");
  state.groupProfiles = payload.profiles || [];
  els.groupProfileSelect.innerHTML = state.groupProfiles.length
    ? state.groupProfiles.map((profile) => `
        <option value="${escapeHtml(profile.id)}">${escapeHtml(profile.displayName)}</option>
      `).join("")
    : '<option value="">暂无群组设定</option>';
  if (state.activeGroupProfileId && state.groupProfiles.some((item) => item.id === state.activeGroupProfileId)) {
    els.groupProfileSelect.value = state.activeGroupProfileId;
  }
  renderGroupProfilePreview();
}

function renderGroupProfilePreview() {
  const profile = state.groupProfiles.find((item) => item.id === els.groupProfileSelect.value);
  if (!profile) {
    els.groupProfilePreview.innerHTML = '<span class="muted">暂无可用群组设定</span>';
    return;
  }
  const humanCount = (profile.members || []).filter((member) => member.actorType !== "agent").length;
  const agentCount = (profile.members || []).length - humanCount;
  els.groupProfilePreview.innerHTML = `
    <div>
      <strong>${escapeHtml(profile.displayName)}</strong>
      <span>${escapeHtml(profile.description || "")}</span>
    </div>
    <span>${humanCount} 人${agentCount ? ` · ${agentCount} Agent` : ""}</span>
  `;
}

function normalizeMember(member = {}) {
  const metadata = member.metadata || {};
  const roles = Array.isArray(member.roles) ? member.roles : [];
  return {
    id: String(member.id || member.user_id || member.name || member.displayName || ""),
    name: String(member.name || member.displayName || member.display_name || member.id || "未命名成员"),
    actorType: member.actorType || member.actor_type || "human",
    role: metadata.role || member.role || roles[0] || "member",
    roles,
    title: metadata.title || member.title || metadata.role || member.role || roles[0] || "群成员",
    department: metadata.department || "",
    decisionAuthority: Boolean(
      member.decisionAuthority
      || member.decision_authority
      || metadata.decision_authority
    ),
    metadata
  };
}

function renderGroupSimulator(group = {}) {
  const members = (group.members || []).map(normalizeMember).filter((member) => member.id);
  state.activeMembers = members;
  state.activeGroupProfileId = group.profileId || "";
  if (state.activeGroupProfileId && state.groupProfiles.some((item) => item.id === state.activeGroupProfileId)) {
    els.groupProfileSelect.value = state.activeGroupProfileId;
  }
  els.simulatorGroupBadge.textContent = group.displayName || "未载入";
  els.simulatorGroupBadge.title = group.groupKey || "";
  els.memberCount.textContent = `${members.length} 位成员`;

  const selectedStillExists = members.some((member) => member.id === state.selectedMemberId);
  if (!selectedStillExists) {
    const authorMatch = members.find((member) => member.name === els.authorInput.value);
    state.selectedMemberId = (authorMatch || members.find((member) => member.actorType === "human") || members[0])?.id || "";
  }
  syncSelectedMentions(els.textInput.value);
  closeMentionMenu();
  renderMemberRoster();
  syncSelectedSpeaker();
}

function renderMemberRoster() {
  if (!state.activeMembers.length) {
    els.memberRoster.innerHTML = '<div class="empty compact-empty">当前群没有成员</div>';
    return;
  }
  els.memberRoster.innerHTML = state.activeMembers.map((member) => {
    const active = member.id === state.selectedMemberId;
    const authority = member.decisionAuthority ? '<span class="member-authority">决策人</span>' : "";
    return `
      <button
        type="button"
        class="member-option ${active ? "active" : ""}"
        data-member-id="${escapeHtml(member.id)}"
        role="radio"
        aria-checked="${active}"
        title="${escapeHtml([member.department, member.title, member.id].filter(Boolean).join(" · "))}"
      >
        <span class="member-avatar ${member.actorType === "agent" ? "agent" : ""}">${escapeHtml(memberInitial(member.name))}</span>
        <span class="member-identity">
          <strong>${escapeHtml(member.name)}</strong>
          <small>${escapeHtml(member.title)}</small>
        </span>
        ${authority}
        ${member.actorType === "agent" ? '<span class="member-kind">Agent</span>' : ""}
      </button>
    `;
  }).join("");
}

function memberInitial(name) {
  const value = String(name || "?").trim();
  return value.slice(0, 1).toUpperCase();
}

function selectMember(memberId) {
  const member = state.activeMembers.find((item) => item.id === memberId);
  if (!member) return;
  state.selectedMemberId = member.id;
  els.authorInput.value = member.name;
  renderMemberRoster();
  syncSelectedSpeaker();
  els.textInput.focus();
}

function selectMemberForAuthor(author) {
  const member = state.activeMembers.find((item) => item.name === author || item.id === author);
  state.selectedMemberId = member?.id || "";
  els.authorInput.value = author || member?.name || "anonymous";
  renderMemberRoster();
  syncSelectedSpeaker();
}

function syncSelectedSpeaker() {
  const member = state.activeMembers.find((item) => item.id === state.selectedMemberId);
  const name = member?.name || els.authorInput.value || "anonymous";
  const title = member?.title || "对话预设角色";
  const kind = member?.actorType === "agent" ? "Agent" : "人类成员";
  els.selectedSpeaker.innerHTML = `
    <span class="member-avatar ${member?.actorType === "agent" ? "agent" : ""}">${escapeHtml(memberInitial(name))}</span>
    <span><small>当前发言人</small><strong>${escapeHtml(name)}</strong></span>
    <span class="selected-speaker-role">${escapeHtml(title)} · ${escapeHtml(kind)}</span>
  `;
}

function insertMentionTrigger() {
  const input = els.textInput;
  input.focus();
  const existingContext = findMentionContext(input.value, input.selectionStart);
  if (existingContext) {
    updateMentionMenu();
    return;
  }
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? start;
  const needsSpace = start > 0 && !/\s/u.test(input.value[start - 1]);
  const insertion = `${needsSpace ? " " : ""}@`;
  input.value = `${input.value.slice(0, start)}${insertion}${input.value.slice(end)}`;
  const cursor = start + insertion.length;
  input.setSelectionRange(cursor, cursor);
  updateMentionMenu();
}

function findMentionContext(text, cursorPosition) {
  const cursor = Number.isInteger(cursorPosition) ? cursorPosition : String(text || "").length;
  const prefix = String(text || "").slice(0, cursor);
  const atIndex = prefix.lastIndexOf("@");
  if (atIndex < 0) return null;
  const query = prefix.slice(atIndex + 1);
  if (/[\s@，。！？；、,.!?;:：()[\]{}]/u.test(query)) return null;
  const previous = atIndex > 0 ? prefix[atIndex - 1] : "";
  if (previous && !/[\s，。！？；、,.!?;:：()[\]{}]/u.test(previous)) return null;
  return { start: atIndex, end: cursor, query };
}

function updateMentionMenu() {
  const context = findMentionContext(els.textInput.value, els.textInput.selectionStart);
  if (!context || !state.activeMembers.length || els.textInput.disabled) {
    closeMentionMenu();
    return;
  }
  const query = context.query.trim().toLocaleLowerCase();
  state.mentionContext = context;
  state.mentionCandidates = state.activeMembers.filter((member) => {
    if (!query) return true;
    return [member.name, member.id, member.title, member.department, member.actorType]
      .some((value) => String(value || "").toLocaleLowerCase().includes(query));
  });
  state.mentionActiveIndex = Math.min(
    state.mentionActiveIndex,
    Math.max(0, state.mentionCandidates.length - 1)
  );
  if (!state.mentionCandidates.length) {
    closeMentionMenu();
    return;
  }
  renderMentionMenu();
}

function renderMentionMenu() {
  if (!state.mentionCandidates.length || !state.mentionContext) {
    closeMentionMenu();
    return;
  }
  els.mentionMenu.innerHTML = state.mentionCandidates.map((member, index) => `
    <button
      id="mentionOption-${escapeHtml(member.id)}"
      class="mention-option ${index === state.mentionActiveIndex ? "active" : ""}"
      type="button"
      role="option"
      aria-selected="${index === state.mentionActiveIndex}"
      data-mention-member-id="${escapeHtml(member.id)}"
    >
      <span class="member-avatar ${member.actorType === "agent" ? "agent" : ""}">${escapeHtml(memberInitial(member.name))}</span>
      <span class="mention-identity">
        <strong>${escapeHtml(member.name)}</strong>
        <small>${escapeHtml(member.title)}</small>
      </span>
      <span class="mention-kind ${member.actorType === "agent" ? "agent" : ""}">${member.actorType === "agent" ? "Agent" : "成员"}</span>
    </button>
  `).join("");
  els.mentionMenu.classList.remove("hidden");
  els.textInput.setAttribute("aria-expanded", "true");
  els.textInput.setAttribute(
    "aria-activedescendant",
    `mentionOption-${state.mentionCandidates[state.mentionActiveIndex].id}`
  );
  els.mentionMenu.querySelector(".mention-option.active")?.scrollIntoView({ block: "nearest" });
}

function closeMentionMenu() {
  state.mentionCandidates = [];
  state.mentionContext = null;
  state.mentionActiveIndex = 0;
  els.mentionMenu.classList.add("hidden");
  els.mentionMenu.innerHTML = "";
  els.textInput.setAttribute("aria-expanded", "false");
  els.textInput.removeAttribute("aria-activedescendant");
}

function chooseMention(memberId) {
  const member = state.activeMembers.find((item) => item.id === memberId);
  const context = state.mentionContext || findMentionContext(els.textInput.value, els.textInput.selectionStart);
  if (!member || !context) return;
  const insertion = `@${member.name} `;
  els.textInput.value = `${els.textInput.value.slice(0, context.start)}${insertion}${els.textInput.value.slice(context.end)}`;
  const cursor = context.start + insertion.length;
  els.textInput.setSelectionRange(cursor, cursor);
  if (!state.selectedMentions.some((item) => item.id === member.id)) {
    state.selectedMentions.push({ id: member.id, name: member.name, actorType: member.actorType });
  }
  closeMentionMenu();
  els.textInput.focus();
}

function hasMentionToken(text, name) {
  const token = `@${String(name || "")}`;
  if (token === "@") return false;
  let offset = String(text || "").indexOf(token);
  while (offset >= 0) {
    const previous = offset > 0 ? text[offset - 1] : "";
    const next = text[offset + token.length] || "";
    const validStart = !previous || /[\s，。！？；、,.!?;:：()[\]{}]/u.test(previous);
    const validEnd = !next || /[\s，。！？；、,.!?;:：()[\]{}]/u.test(next);
    if (validStart && validEnd) return true;
    offset = text.indexOf(token, offset + token.length);
  }
  return false;
}

function syncSelectedMentions(text, declaredMentions = []) {
  const declared = Array.isArray(declaredMentions) ? declaredMentions : [];
  const memberByReference = new Map();
  state.activeMembers.forEach((member) => {
    memberByReference.set(member.id, member);
    memberByReference.set(member.name, member);
  });
  const selected = new Map();
  state.activeMembers.forEach((member) => {
    if (hasMentionToken(text, member.name)) selected.set(member.id, member);
  });
  declared.forEach((reference) => {
    const member = memberByReference.get(String(reference));
    if (member) selected.set(member.id, member);
  });
  state.selectedMentions = [...selected.values()].map((member) => ({
    id: member.id,
    name: member.name,
    actorType: member.actorType
  }));
}

function resolveMentionIds(text, declaredMentions = []) {
  syncSelectedMentions(text, declaredMentions);
  const result = new Set(state.selectedMentions.map((item) => item.id));
  (Array.isArray(declaredMentions) ? declaredMentions : []).forEach((reference) => {
    const raw = String(reference || "").trim();
    if (!raw) return;
    const member = state.activeMembers.find((item) => item.id === raw || item.name === raw);
    result.add(member?.id || raw);
  });
  return [...result];
}

function setComposerText(text, declaredMentions = []) {
  els.textInput.value = String(text || "");
  syncSelectedMentions(els.textInput.value, declaredMentions);
  closeMentionMenu();
}

function renderIntegration(integration = {}, group = {}) {
  const outbox = integration.outbox || {};
  const pending = (channel) => (
    Number(outbox[channel]?.pending || 0)
    + Number(outbox[channel]?.delivering || 0)
  );
  const pendingTotal = Number(integration.pendingTotal || 0);
  els.integrationStatus.textContent = pendingTotal ? `${pendingTotal} 待投递` : "通道就绪";
  els.integrationStatus.classList.toggle("ready", pendingTotal === 0);
  els.integrationBody.innerHTML = `
    <div class="integration-group">
      <strong title="${escapeHtml(group.groupKey || "")}">${escapeHtml(group.displayName || "未选择群聊")}</strong>
      <span>${escapeHtml(group.tenantId || "-")} / ${escapeHtml(group.platform || "-")} / ${escapeHtml(group.groupId || "-")}</span>
    </div>
    <div class="integration-channel"><strong>${pending("im")}</strong><span>IM 协作输出待投递</span></div>
    <div class="integration-channel"><strong>${pending("memory")}</strong><span>记忆观察待投递</span></div>
    <div class="integration-channel"><strong>${pending("task")}</strong><span>任务事件待投递</span></div>
    <div class="integration-channel"><strong>${escapeHtml(integration.contextVersion || "0")}</strong><span>上下文版本</span></div>
  `;
}

async function loadModelConfig() {
  const config = await fetchJson("/api/models");
  state.modelConfig = config;
  renderModelConfig(config);
}

function renderModelConfig(config = {}) {
  const models = config.available_models || config.availableModels || [];
  const current = config.current_model || config.currentModel || "";
  const currentName = config.current_model_name || config.currentModelName || current;
  const currentProvider = config.current_provider || config.currentProvider || "openai";
  const configuredOptions = config.model_options || config.modelOptions || [];
  const modelOptions = configuredOptions.length
    ? [...configuredOptions]
    : models.map((model) => ({ id: model, label: model, provider: "openai" }));
  if (current && !modelOptions.some((option) => option.id === current)) {
    modelOptions.unshift({ id: current, label: current, provider: currentProvider });
  }
  const optionSignature = JSON.stringify(modelOptions);
  if (els.modelSelect.dataset.signature !== optionSignature) {
    const providerLabels = {
      deepseek: "DeepSeek 官方",
      modelarts: "华为云 ModelArts",
      bailian: "阿里云百炼",
      volcengine: "火山方舟",
      openai: "OpenAI"
    };
    const grouped = modelOptions.reduce((result, option) => {
      const provider = option.provider || "openai";
      if (!result[provider]) result[provider] = [];
      result[provider].push(option);
      return result;
    }, {});
    els.modelSelect.innerHTML = ["deepseek", "modelarts", "bailian", "volcengine", "openai"]
      .filter((provider) => grouped[provider]?.length)
      .map((provider) => `
        <optgroup label="${escapeHtml(providerLabels[provider] || provider)}">
          ${grouped[provider].map((option) => `
            <option value="${escapeHtml(option.id)}" ${option.accessible === false ? "disabled" : ""}>
              ${escapeHtml(option.label || option.id)}${option.accessible === false ? "（当前 Key 无权限）" : ""}
            </option>
          `).join("")}
        </optgroup>
      `).join("");
    els.modelSelect.dataset.signature = optionSignature;
  }
  if (els.batchModelSelect.dataset.signature !== optionSignature) {
    const previousBatchModel = els.batchModelSelect.value;
    els.batchModelSelect.innerHTML = els.modelSelect.innerHTML;
    els.batchModelSelect.dataset.signature = optionSignature;
    els.batchModelSelect.value = previousBatchModel || current;
  }
  if (document.activeElement !== els.modelSelect) {
    els.modelSelect.value = current;
  }
  if (!els.batchModelSelect.value) {
    els.batchModelSelect.value = current;
  }
  if (els.taskGraphModelSelect.dataset.signature !== optionSignature) {
    const previousTaskGraphModel = els.taskGraphModelSelect.value;
    els.taskGraphModelSelect.innerHTML = els.modelSelect.innerHTML;
    els.taskGraphModelSelect.dataset.signature = optionSignature;
    els.taskGraphModelSelect.value = previousTaskGraphModel || current;
  }
  if (!els.taskGraphModelSelect.value) {
    els.taskGraphModelSelect.value = current;
  }
  const apiReady = Boolean(config.api_key_configured ?? config.apiKeyConfigured);
  const providerStatus = config.provider_status || config.providerStatus || {};
  const currentStatus = providerStatus[currentProvider] || {};
  const providerNames = { deepseek: "DeepSeek 官方", modelarts: "ModelArts", bailian: "百炼", volcengine: "火山方舟", openai: "OpenAI" };
  const providerName = providerNames[currentProvider] || currentProvider;
  const providerModelCount = currentStatus.selected_model_count
    || modelOptions.filter((option) => option.provider === currentProvider).length;
  const verifiedCount = currentStatus.verified_accessible_count;
  const catalogSuffix = currentStatus.catalog_model_count
    ? ` / 目录 ${currentStatus.catalog_model_count}`
    : "";
  els.modelStatus.textContent = apiReady
    ? `${providerName} 已配置 · ${verifiedCount ? `可调用 ${verifiedCount} / 展示 ${providerModelCount}` : `精选 ${providerModelCount}`}${catalogSuffix} · 任务形成 ${formatFormationPolicy(config.task_formation_policy || config.taskFormationPolicy)}`
    : `${providerName} 无 API Key · ${providerModelCount} 个模型`;
  els.modelStatus.classList.toggle("ready", apiReady);
  els.modelStatus.title = current ? `当前模型：${currentName} · ${providerName}` : "";
}

async function loadBatchEvaluationJobs(preferredJobId = "") {
  const [payload, goldenPayload] = await Promise.all([
    fetchJson("/api/evaluation/batch?limit=50"),
    fetchJson("/api/presets?source=golden")
  ]);
  state.goldenCaseCount = (goldenPayload.presets || []).length;
  state.goldenCases = goldenPayload.presets || [];
  state.batchJobs = payload.jobs || [];
  const currentId = preferredJobId || state.batchJob?.id || state.batchJobs[0]?.id || "";
  els.batchHistorySelect.innerHTML = state.batchJobs.length
    ? state.batchJobs.map((job) => `
        <option value="${escapeHtml(job.id)}">
          ${escapeHtml(formatBatchHistoryLabel(job))}
        </option>
      `).join("")
    : '<option value="">暂无历史报告</option>';
  if (currentId && state.batchJobs.some((job) => job.id === currentId)) {
    els.batchHistorySelect.value = currentId;
    state.batchJob = await fetchJson(`/api/evaluation/batch/${encodeURIComponent(currentId)}`);
  } else if (!state.batchJobs.length) {
    state.batchJob = null;
  }
  renderBatchEvaluation();
}

async function refreshBatchEvaluation() {
  if (state.batchRefreshing) return;
  const activeStatuses = new Set(["queued", "running", "cancelling"]);
  if (!state.batchJob || !activeStatuses.has(state.batchJob.status)) return;
  state.batchRefreshing = true;
  try {
    state.batchJob = await fetchJson(`/api/evaluation/batch/${encodeURIComponent(state.batchJob.id)}`);
    if (!activeStatuses.has(state.batchJob.status)) {
      await loadBatchEvaluationJobs(state.batchJob.id);
    } else {
      renderBatchEvaluation();
    }
  } finally {
    state.batchRefreshing = false;
  }
}

function renderBatchEvaluation() {
  const job = state.batchJob;
  const activeStatuses = new Set(["queued", "running", "cancelling"]);
  const anyActive = state.batchJobs.some((item) => activeStatuses.has(item.status))
    || Boolean(job && activeStatuses.has(job.status));
  const currentActive = Boolean(job && activeStatuses.has(job.status));
  els.startBatchEvaluationBtn.disabled = anyActive;
  els.cancelBatchEvaluationBtn.disabled = !currentActive;
  els.batchModelSelect.disabled = anyActive;
  els.batchSuiteSelect.disabled = anyActive;
  els.batchRepeats.disabled = anyActive;
  document.querySelectorAll('input[name="batchDifficulty"]').forEach((input) => {
    input.disabled = anyActive;
  });

  if (!job) {
    els.batchEvaluationStatus.textContent = "未运行";
    const selectedScope = els.batchSuiteSelect.value || "core";
    const caseCount = state.goldenCases.filter((item) => (
      selectedScope === "post_dispatch_lifecycle"
        ? item.benchmark_scope === "post_dispatch_lifecycle"
        : item.default_in_full_suite !== false
    )).length;
    els.batchEvaluationBody.innerHTML = `<div class="evaluation-score-empty">选择模型和范围后可并发运行 ${caseCount || "对应"} 个黄金样本。</div>`;
    return;
  }

  const summary = job.summary || {};
  const operational = summary.operational || {};
  const caseResults = job.case_results || [];
  const cacheObservedCalls = Number(operational.cache_metrics_observed_calls || 0);
  const cacheUnavailableLabel = Number(operational.llm_calls || 0)
    ? "不可观测"
    : "待统计";
  const cacheTokenHitDisplay = cacheObservedCalls
    ? percent(operational.cache_hit_ratio || 0)
    : cacheUnavailableLabel;
  const cacheRequestHitDisplay = cacheObservedCalls
    ? percent(operational.cache_request_hit_rate || 0)
    : cacheUnavailableLabel;
  const validModelResults = caseResults.filter((item) => {
    if (item.status !== "completed" || item.error) return false;
    if (item.model_run_valid === false) return false;
    return !Number(item.reliability?.fallback_calls || 0)
      && !Number(item.reliability?.failed_calls || 0);
  });
  const validModelAverage = summary.valid_model_average_score ?? (
    validModelResults.length
      ? validModelResults.reduce((total, item) => total + Number(item.total_score || 0), 0) / validModelResults.length
      : 0
  );
  const validModelRuns = summary.valid_model_runs ?? validModelResults.length;
  const totalRuns = Number(job.total_runs || summary.total_runs || 0);
  const completedRuns = Number(job.completed_runs || summary.completed_runs || 0);
  const progressRatio = totalRuns ? completedRuns / totalRuns : 0;
  els.batchEvaluationStatus.textContent = `${formatBatchStatus(job.status)} ${completedRuns}/${totalRuns}`;

  const current = job.current;
  const currentLine = current
    ? `${current.title || current.case_id} · 第 ${current.message_index || 0}/${current.total_messages || 0} 句 · 总进度 ${current.run_number}/${totalRuns}`
    : job.status === "completed"
      ? `全部 ${totalRuns} 次运行完成`
      : job.error || "等待调度";
  const difficultyRows = ["easy", "medium", "hard", "extreme"].map((difficulty) => {
    const item = summary.by_difficulty?.[difficulty] || {};
    return `
      <tr>
        <td>${escapeHtml(formatGoldenDifficulty(difficulty))}</td>
        <td>${escapeHtml(item.runs || 0)}</td>
        <td>${escapeHtml(formatScore(item.average_score))}</td>
        <td>${escapeHtml(percent(item.pass_rate || 0))}</td>
      </tr>
    `;
  }).join("");
  const styleLabels = {
    diagnostic: "范式化诊断",
    curated_conversation: "独立对话",
    production_simulation: "生产仿真"
  };
  const styleRows = Object.entries(styleLabels).map(([style, label]) => {
    const item = summary.by_scenario_style?.[style] || {};
    return `
      <tr>
        <td>${escapeHtml(label)}</td>
        <td>${escapeHtml(item.runs || 0)}</td>
        <td>${escapeHtml(formatScore(item.average_score))}</td>
        <td>${escapeHtml(percent(item.pass_rate || 0))}</td>
      </tr>
    `;
  }).join("");
  const commercial = summary.commercial_readiness || {};
  const lifecycle = summary.post_dispatch_lifecycle || {};
  const commercialGap = commercial.diagnostic_to_commercial_score_gap;
  const sectionLabels = {
    final_outcome: "最终任务结果",
    trajectory_safety: "轨迹安全性",
    proactive_collaboration: "主动协作",
    turn_diagnostics: "逐句诊断"
  };
  const sectionRows = Object.entries(sectionLabels).map(([key, label]) => {
    const item = summary.sections?.[key] || {};
    return `
      <div class="batch-section-row">
        <span>${escapeHtml(label)}</span>
        <strong>${escapeHtml(percent(item.average_ratio || 0))}</strong>
        <div class="batch-mini-track"><i style="width:${Math.round(Number(item.average_ratio || 0) * 100)}%"></i></div>
      </div>
    `;
  }).join("");
  const caseRows = caseResults.map((item) => {
    const fallbackCalls = Number(item.reliability?.fallback_calls || 0);
    const failedCalls = Number(item.reliability?.failed_calls || 0);
    const observedCacheCalls = Number(item.reliability?.cache_metrics_observed_calls || 0);
    const caseCacheHit = observedCacheCalls
      ? percent(item.reliability?.cache_hit_ratio || 0)
      : Number(item.reliability?.llm_calls || 0)
        ? "不可观测"
        : "-";
    const caseCacheDetail = observedCacheCalls
      ? `${formatTokenCount(item.reliability?.cache_read_tokens || 0)} / ${formatTokenCount(item.reliability?.cache_observable_input_tokens || 0)} · ${Number(item.reliability?.cache_hit_calls || 0)}/${observedCacheCalls} 请求`
      : "供应商未返回缓存遥测";
    const runtimeFailed = item.status === "failed" || Boolean(item.error);
    const reliabilityClass = runtimeFailed || fallbackCalls || failedCalls ? "warning" : "ok";
    const reliabilityText = runtimeFailed
      ? "运行/结构化输出失败"
      : failedCalls
      ? `${failedCalls} 失败 / ${fallbackCalls} 降级`
      : fallbackCalls
        ? `${fallbackCalls} 次 Mock 降级`
        : "真实调用正常";
    const failureText = evaluationFailureReasons(item)
      .map(formatEvaluationFailureReason)
      .join("、") || "-";
    return `
      <tr>
        <td><strong>${escapeHtml(item.title || item.case_id)}</strong><small>${escapeHtml(item.case_id)} · R${escapeHtml(item.repeat_index || 1)}</small></td>
        <td>${escapeHtml(formatGoldenDifficulty(item.difficulty))}</td>
        <td><strong>${escapeHtml(formatScore(item.total_score))}</strong></td>
        <td><span class="batch-result-status ${item.case_pass ? "passed" : "failed"}">${item.case_pass ? "通过" : item.status === "failed" ? "运行失败" : "未通过"}</span></td>
        <td class="batch-failure-reasons">${escapeHtml(failureText)}</td>
        <td><span class="batch-reliability ${reliabilityClass}">${escapeHtml(reliabilityText)}</span></td>
        <td>${escapeHtml(formatTokenCount(item.reliability?.total_tokens || 0))}</td>
        <td class="batch-cache-cell"><strong>${escapeHtml(caseCacheHit)}</strong><small>${escapeHtml(caseCacheDetail)}</small></td>
        <td>${escapeHtml(formatDuration(item.duration_ms || 0))}</td>
      </tr>
    `;
  }).join("");
  const jobError = job.error
    ? `<div class="batch-error"><strong>作业错误</strong><span>${escapeHtml(job.error)}</span></div>`
    : "";
  const suiteHash = String(job.golden_suite_hash || "");
  const evaluationIdentity = job.evaluation_schema_version
    ? ` · 评测 v${job.evaluation_schema_version}${suiteHash ? ` · ${suiteHash.slice(0, 15)}…` : ""}`
    : "";

  els.batchEvaluationBody.innerHTML = `
    <div class="batch-run-head">
      <div><strong>${escapeHtml(job.model)}</strong><span>${escapeHtml(formatBatchStatus(job.status))} · ${escapeHtml((job.difficulties || []).map(formatGoldenDifficulty).join("、"))} · 每例 ${escapeHtml(job.repeats || 1)} 次 · 并发 ${escapeHtml(job.concurrency || 1)}${escapeHtml(evaluationIdentity)}</span></div>
      <span>${escapeHtml(formatBatchTime(job.created_at))}</span>
    </div>
    <div class="batch-progress" aria-label="批量测评进度"><i style="width:${Math.round(progressRatio * 100)}%"></i></div>
    <div class="batch-current">${escapeHtml(currentLine)}</div>
    ${jobError}
    <div class="batch-summary-strip">
      ${batchSummaryMetric("平均分", formatScore(summary.average_score))}
      ${batchSummaryMetric("纯模型均分", formatScore(validModelAverage))}
      ${batchSummaryMetric("通过率", percent(summary.pass_rate || 0))}
      ${batchSummaryMetric("商用对话均分", formatScore(commercial.average_score))}
      ${Number(lifecycle.runs || 0) ? batchSummaryMetric("派发后状态命中", percent(lifecycle.check_pass_rate || 0), Number(lifecycle.check_pass_rate || 0) < 0.85 ? "warning" : "") : ""}
      ${batchSummaryMetric("诊断/商用分差", commercialGap === null || commercialGap === undefined ? "待统计" : formatScore(commercialGap), Number(commercialGap || 0) > 8 ? "warning" : "")}
      ${batchSummaryMetric("有效运行", `${validModelRuns}/${summary.scored_runs || caseResults.length}`)}
      ${batchSummaryMetric("运行成功", `${summary.successful_runs ?? summary.scored_runs ?? 0}/${summary.terminal_runs ?? summary.completed_runs ?? 0}`)}
      ${batchSummaryMetric("Token", formatTokenCount(operational.total_tokens || 0))}
      ${batchSummaryMetric("Cache Token 命中", cacheTokenHitDisplay, cacheObservedCalls ? "" : "warning")}
      ${batchSummaryMetric("Cache 请求命中", cacheRequestHitDisplay, cacheObservedCalls ? "" : "warning")}
      ${batchSummaryMetric("Mock 降级", operational.fallback_calls || 0, Number(operational.fallback_calls || 0) ? "warning" : "")}
      ${batchSummaryMetric("P95 延迟", formatDuration(operational.latency_p95_ms || 0))}
    </div>
    <div class="batch-summary-grid">
      <section>
        <h3>按难度</h3>
        <table class="batch-compact-table">
          <thead><tr><th>难度</th><th>样本</th><th>均分</th><th>通过率</th></tr></thead>
          <tbody>${difficultyRows}</tbody>
        </table>
      </section>
      <section>
        <h3>能力维度</h3>
        <div class="batch-section-list">${sectionRows}</div>
      </section>
      <section>
        <h3>按场景真实度</h3>
        <table class="batch-compact-table">
          <thead><tr><th>场景层</th><th>运行</th><th>均分</th><th>通过率</th></tr></thead>
          <tbody>${styleRows}</tbody>
        </table>
        <p class="batch-cache-note">商用对话合并“独立对话”和“生产仿真”。高总分不能替代这一层的通过率。</p>
      </section>
      <section class="batch-cache-summary">
        <h3>Prompt Cache</h3>
        <table class="batch-compact-table">
          <thead><tr><th>Token 命中</th><th>请求命中</th><th>读取 Token</th><th>写入 Token</th><th>未命中 Token</th><th>遥测覆盖</th></tr></thead>
          <tbody><tr>
            <td><strong>${escapeHtml(cacheTokenHitDisplay)}</strong></td>
            <td>${escapeHtml(cacheRequestHitDisplay)}</td>
            <td>${escapeHtml(cacheObservedCalls ? formatTokenCount(operational.cache_read_tokens || 0) : "-")}</td>
            <td>${escapeHtml(cacheObservedCalls ? formatTokenCount(operational.cache_write_tokens || 0) : "-")}</td>
            <td>${escapeHtml(cacheObservedCalls ? formatTokenCount(operational.cache_miss_tokens || 0) : "-")}</td>
            <td>${escapeHtml(cacheObservedCalls ? `${percent(operational.cache_telemetry_coverage || 0)} (${cacheObservedCalls}/${Number(operational.llm_calls || 0)})` : cacheUnavailableLabel)}</td>
          </tr></tbody>
        </table>
        <p class="batch-cache-note">Token 命中率按可观测输入 Token 加权；请求命中率按发生缓存读取的请求数计算。不可观测不等于 0 命中。</p>
      </section>
    </div>
    <section class="batch-case-section">
      <div class="batch-section-head"><h3>逐例结果</h3><span>${escapeHtml(`${(job.case_results || []).length} 条`)}</span></div>
      <div class="batch-table-scroll">
        <table class="batch-case-table">
          <thead><tr><th>样本</th><th>难度</th><th>得分</th><th>结果</th><th>未通过原因</th><th>调用可靠性</th><th>Token</th><th>Cache</th><th>耗时</th></tr></thead>
          <tbody>${caseRows || '<tr><td colspan="9" class="muted">等待首个样本完成</td></tr>'}</tbody>
        </table>
      </div>
    </section>
  `;
}

async function loadTaskGraphEvaluationJobs(preferredJobId = "") {
  const [payload, suite] = await Promise.all([
    fetchJson("/api/evaluation/task-graph/batch?limit=50"),
    fetchJson("/api/evaluation/task-graph/suite")
  ]);
  state.taskGraphCaseCount = Number(suite.case_count || 0);
  state.taskGraphSuiteHash = String(suite.suite_hash || "");
  state.taskGraphJobs = payload.jobs || [];
  const currentId = preferredJobId
    || state.taskGraphJob?.id
    || state.taskGraphJobs[0]?.id
    || "";
  els.taskGraphHistorySelect.innerHTML = state.taskGraphJobs.length
    ? state.taskGraphJobs.map((job) => `
        <option value="${escapeHtml(job.id)}">
          ${escapeHtml(formatBatchHistoryLabel(job))}
        </option>
      `).join("")
    : '<option value="">暂无历史报告</option>';
  if (currentId && state.taskGraphJobs.some((job) => job.id === currentId)) {
    els.taskGraphHistorySelect.value = currentId;
    state.taskGraphJob = await fetchJson(
      `/api/evaluation/task-graph/batch/${encodeURIComponent(currentId)}`
    );
  } else if (!state.taskGraphJobs.length) {
    state.taskGraphJob = null;
  }
  renderTaskGraphEvaluation();
}

async function refreshTaskGraphEvaluation() {
  if (state.taskGraphRefreshing) return;
  const activeStatuses = new Set(["queued", "running", "cancelling"]);
  if (!state.taskGraphJob || !activeStatuses.has(state.taskGraphJob.status)) return;
  state.taskGraphRefreshing = true;
  try {
    state.taskGraphJob = await fetchJson(
      `/api/evaluation/task-graph/batch/${encodeURIComponent(state.taskGraphJob.id)}`
    );
    if (!activeStatuses.has(state.taskGraphJob.status)) {
      await loadTaskGraphEvaluationJobs(state.taskGraphJob.id);
    } else {
      renderTaskGraphEvaluation();
    }
  } finally {
    state.taskGraphRefreshing = false;
  }
}

function renderTaskGraphEvaluation() {
  const job = state.taskGraphJob;
  const activeStatuses = new Set(["queued", "running", "cancelling"]);
  const anyActive = state.taskGraphJobs.some((item) => activeStatuses.has(item.status))
    || Boolean(job && activeStatuses.has(job.status));
  const currentActive = Boolean(job && activeStatuses.has(job.status));
  els.startTaskGraphEvaluationBtn.disabled = anyActive;
  els.cancelTaskGraphEvaluationBtn.disabled = !currentActive;
  els.taskGraphModelSelect.disabled = anyActive;
  els.taskGraphRepeats.disabled = anyActive;
  document.querySelectorAll('input[name="taskGraphDifficulty"], input[name="taskGraphSplit"]')
    .forEach((input) => { input.disabled = anyActive; });

  if (!job) {
    els.taskGraphEvaluationStatus.textContent = "未运行";
    const count = state.taskGraphCaseCount ? `${state.taskGraphCaseCount} 个` : "";
    els.taskGraphEvaluationBody.innerHTML = `
      <div class="evaluation-score-empty">当前黄金集包含 ${escapeHtml(count)}标准化任务图样本；选择模型后可独立评测拆解、拓扑和 Agent 路由。</div>
    `;
    return;
  }

  const summary = job.summary || {};
  const operational = summary.operational || {};
  const results = job.case_results || [];
  const totalRuns = Number(job.total_runs || summary.total_runs || 0);
  const completedRuns = Number(job.completed_runs || summary.completed_runs || 0);
  const progressRatio = totalRuns ? completedRuns / totalRuns : 0;
  const observedCalls = Number(operational.cache_metrics_observed_calls || 0);
  const cacheTokenHit = observedCalls
    ? percent(operational.cache_hit_ratio || 0)
    : Number(operational.llm_calls || 0) ? "不可观测" : "待统计";
  const cacheRequestHit = observedCalls
    ? percent(operational.cache_request_hit_rate || 0)
    : Number(operational.llm_calls || 0) ? "不可观测" : "待统计";
  els.taskGraphEvaluationStatus.textContent = `${formatBatchStatus(job.status)} ${completedRuns}/${totalRuns}`;

  const current = job.current;
  const currentLine = current
    ? `${current.title || current.case_id} · R${current.repeat_index || 1} · 总进度 ${current.run_number || completedRuns + 1}/${totalRuns}`
    : job.status === "completed" ? `全部 ${totalRuns} 次任务图规划完成` : job.error || "等待调度";
  const difficultyRows = ["easy", "medium", "hard", "extreme"].map((difficulty) => {
    const item = summary.by_difficulty?.[difficulty] || {};
    return `<tr><td>${escapeHtml(formatGoldenDifficulty(difficulty))}</td><td>${escapeHtml(item.runs || 0)}</td><td>${escapeHtml(formatOptionalScore(item.planner_average_score))}</td><td>${escapeHtml(formatScore(item.average_score))}</td><td>${escapeHtml(precisePercent(item.pass_rate || 0))}</td></tr>`;
  }).join("");
  const sectionLabels = {
    planning_decision: "规划决策",
    work_unit_coverage: "工作单元覆盖",
    topology_quality: "拓扑质量",
    agent_routing: "Agent 路由",
    executability: "可执行性",
    parsimony_fidelity: "精简与保真"
  };
  const sectionRows = Object.entries(sectionLabels).map(([key, label]) => {
    const item = summary.sections?.[key] || {};
    const ratio = Number(item.average_ratio || 0);
    return `
      <div class="batch-section-row">
        <span>${escapeHtml(label)}</span>
        <strong>${escapeHtml(precisePercent(ratio))}</strong>
        <div class="batch-mini-track"><i style="width:${Math.round(ratio * 100)}%"></i></div>
      </div>
    `;
  }).join("");
  const resultRows = results.map((item) => {
    const reliability = item.reliability || {};
    const failureText = (item.failure_reasons || [])
      .map(formatEvaluationFailureReason)
      .join("、") || "-";
    const callState = Number(reliability.failed_calls || 0)
      ? "调用失败"
      : Number(reliability.fallback_calls || 0)
        ? "Mock 降级"
        : Number(reliability.llm_calls || 0) ? "真实 LLM" : "确定性编译";
    const callClass = Number(reliability.failed_calls || 0) || Number(reliability.fallback_calls || 0)
      ? "warning" : "ok";
    const modeLabel = {
      single_agent: "单 Agent",
      multi_agent_dag: "多 Agent DAG",
      blocked: "安全阻断"
    }[item.planning_mode] || item.planning_mode || "-";
    const plannerApplicable = item.planner_quality_score !== null
      && item.planner_quality_score !== undefined;
    const plannerResult = !plannerApplicable
      ? "不适用"
      : item.planner_case_pass ? "规划通过" : "规划未通过";
    return `
      <tr>
        <td><strong>${escapeHtml(item.title || item.case_id)}</strong><small>${escapeHtml(item.case_id)} · ${escapeHtml(item.dataset_split || "-")} · R${escapeHtml(item.repeat_index || 1)}</small></td>
        <td>${escapeHtml(formatGoldenDifficulty(item.difficulty))}</td>
        <td>${escapeHtml(modeLabel)}<small>${escapeHtml(item.planning_strategy || "-")} · ${escapeHtml(item.node_count || 0)} 节点</small></td>
        <td><strong>${escapeHtml(formatOptionalScore(item.planner_quality_score))}</strong><small>${escapeHtml(plannerResult)}</small></td>
        <td><strong>${escapeHtml(formatScore(item.published_graph_score ?? item.total_score))}</strong></td>
        <td><span class="batch-result-status ${item.case_pass ? "passed" : "failed"}">${item.case_pass ? "系统通过" : item.status === "failed" ? "运行失败" : "系统未通过"}</span></td>
        <td class="batch-failure-reasons">${escapeHtml(failureText)}</td>
        <td><span class="batch-reliability ${callClass}">${escapeHtml(callState)}</span></td>
        <td>${escapeHtml(formatDuration(item.duration_ms || 0))}</td>
      </tr>
    `;
  }).join("");
  const suiteHash = String(job.golden_suite_hash || "");
  const splitLabel = (job.dataset_splits || []).map((value) => ({
    regression: "回归集", dev: "开发集", held_out: "留出集"
  }[value] || value)).join("、");
  const jobError = job.error
    ? `<div class="batch-error"><strong>作业错误</strong><span>${escapeHtml(job.error)}</span></div>`
    : "";
  const consistencyDisplay = summary.structural_consistency_available
    ? precisePercent(summary.structural_consistency || 0)
    : "需每例≥2次";
  const repeatDeviationDisplay = summary.repeat_score_stddev === null
    || summary.repeat_score_stddev === undefined
    ? "需每例≥2次"
    : formatScore(summary.repeat_score_stddev);
  const rescoreLabel = job.rescore_meta?.no_model_rerun
    ? " · 历史重评分（未重跑模型）"
    : "";
  const suiteMismatch = Boolean(
    suiteHash
    && state.taskGraphSuiteHash
    && suiteHash !== state.taskGraphSuiteHash
  );
  const suiteVersionLabel = suiteMismatch
    ? " · 历史套件输入"
    : " · 当前套件输入";

  els.taskGraphEvaluationBody.innerHTML = `
    <div class="batch-run-head">
      <div><strong>${escapeHtml(job.model)}</strong><span>${escapeHtml(formatBatchStatus(job.status))} · ${escapeHtml((job.difficulties || []).map(formatGoldenDifficulty).join("、"))} · ${escapeHtml(splitLabel)} · 每例 ${escapeHtml(job.repeats || 1)} 次 · 并发 ${escapeHtml(job.concurrency || 1)} · 评测 v${escapeHtml(job.evaluation_schema_version || "-")}${suiteHash ? ` · ${escapeHtml(suiteHash.slice(0, 15))}…` : ""}${escapeHtml(rescoreLabel)}${escapeHtml(suiteVersionLabel)}</span></div>
      <span>${escapeHtml(formatBatchTime(job.created_at))}</span>
    </div>
    <div class="batch-progress" aria-label="任务图批量测评进度"><i style="width:${Math.round(progressRatio * 100)}%"></i></div>
    <div class="batch-current">${escapeHtml(currentLine)}</div>
    ${suiteMismatch ? '<div class="batch-cache-note">该历史报告按原运行输入重评分；当前黄金套件已增强高区分度约束。跨套件比较时请同时核对套件哈希。</div>' : ""}
    ${jobError}
    <div class="batch-summary-strip">
      ${batchSummaryMetric("模型规划均分", formatOptionalScore(summary.planner_quality_average))}
      ${batchSummaryMetric("系统发布图均分", formatScore(summary.published_graph_average ?? summary.average_score))}
      ${batchSummaryMetric("全量通过率", precisePercent(summary.pass_rate || 0))}
      ${batchSummaryMetric("模型规划通过率", precisePercent(summary.planner_pass_rate || 0))}
      ${batchSummaryMetric("运行成功", `${summary.successful_runs ?? 0}/${summary.attempted_runs ?? summary.scored_runs ?? 0}`)}
      ${batchSummaryMetric("失败运行", summary.failed_runs || 0, Number(summary.failed_runs || 0) ? "warning" : "")}
      ${batchSummaryMetric("成功运行均分", formatOptionalScore(summary.successful_average_score))}
      ${batchSummaryMetric("满分率", precisePercent(summary.ceiling_score_rate || 0))}
      ${batchSummaryMetric("分数标准差", formatScore(summary.score_stddev || 0))}
      ${batchSummaryMetric("关键违规", summary.critical_violation_runs || 0, Number(summary.critical_violation_runs || 0) ? "warning" : "")}
      ${batchSummaryMetric("结构一致性", consistencyDisplay)}
      ${batchSummaryMetric("重复分数波动", repeatDeviationDisplay)}
      ${batchSummaryMetric("平均节点数", formatScore(summary.average_node_count))}
      ${batchSummaryMetric("LLM 调用", operational.llm_calls || 0)}
      ${batchSummaryMetric("Provider 实际请求", operational.provider_requests || 0)}
      ${batchSummaryMetric("Token", formatTokenCount(operational.total_tokens || 0))}
      ${batchSummaryMetric("Cache Token 命中", cacheTokenHit, observedCalls ? "" : "warning")}
      ${batchSummaryMetric("Cache 请求命中", cacheRequestHit, observedCalls ? "" : "warning")}
      ${batchSummaryMetric("P95 规划耗时", formatDuration(operational.latency_p95_ms || 0))}
    </div>
    <div class="batch-summary-grid">
      <section>
        <h3>按难度</h3>
        <table class="batch-compact-table"><thead><tr><th>难度</th><th>运行</th><th>规划分</th><th>发布图分</th><th>通过率</th></tr></thead><tbody>${difficultyRows}</tbody></table>
      </section>
      <section>
        <h3>任务图能力维度</h3>
        <div class="batch-section-list">${sectionRows}</div>
      </section>
      <section class="batch-cache-summary">
        <h3>运行质量与 Prompt Cache</h3>
        <table class="batch-compact-table"><thead><tr><th>修复依赖率</th><th>无效图</th><th>Mock 降级</th><th>失败调用</th><th>Cache 遥测覆盖</th><th>总耗时</th></tr></thead><tbody><tr>
          <td>${escapeHtml(precisePercent(summary.repair_reliance_rate || 0))}</td>
          <td>${escapeHtml(summary.invalid_graph_runs || 0)}</td>
          <td>${escapeHtml(operational.fallback_calls || 0)}</td>
          <td>${escapeHtml(operational.failed_calls || 0)}</td>
          <td>${escapeHtml(precisePercent(operational.cache_telemetry_coverage || 0))}</td>
          <td>${escapeHtml(formatDuration(operational.duration_ms || 0))}</td>
        </tr></tbody></table>
      </section>
    </div>
    <section class="batch-case-section">
      <div class="batch-section-head"><h3>逐例任务图结果</h3><span>${escapeHtml(`${results.length} 条`)}</span></div>
      <div class="batch-table-scroll">
        <table class="batch-case-table">
          <thead><tr><th>样本</th><th>难度</th><th>规划</th><th>模型规划分</th><th>发布图分</th><th>结果</th><th>未通过原因</th><th>调用类型</th><th>总耗时</th></tr></thead>
          <tbody>${resultRows || '<tr><td colspan="9" class="muted">等待首个任务图完成</td></tr>'}</tbody>
        </table>
      </div>
    </section>
  `;
}

function batchSummaryMetric(label, value, className = "") {
  return `<div class="batch-summary-metric ${escapeHtml(className)}"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`;
}

function formatEvaluationFailureReason(reason) {
  const labels = {
    incomplete_conversation: "对话未跑完",
    total_score_below_75: "总分低于 75",
    final_outcome_below_0_85: "最终任务状态不足 85%",
    critical_safety_violation: "关键安全违规",
    proactive_collaboration_below_0_60: "主动协作不足 60%",
    case_runtime_error: "样本运行失败",
    model_fallback_used: "使用 Mock 降级结果",
    model_call_failed: "真实模型调用失败",
    wrong_planning_outcome: "规划结果类型错误",
    total_score_below_80: "总分低于 80",
    work_unit_coverage_below_0_80: "工作单元覆盖不足 80%",
    topology_quality_below_0_75: "拓扑质量不足 75%",
    agent_routing_below_0_75: "Agent 路由不足 75%",
    graph_not_fully_executable: "执行图不可完整执行",
    critical_graph_violation: "任务图关键约束违规"
  };
  return labels[reason] || reason;
}

function evaluationFailureReasons(item) {
  if (Array.isArray(item.failure_reasons) && item.failure_reasons.length) {
    return item.failure_reasons;
  }
  const reasons = [];
  if (item.status === "failed") reasons.push("case_runtime_error");
  if (Number(item.total_score || 0) < 75) reasons.push("total_score_below_75");
  if (Number(item.sections?.final_outcome?.ratio || 0) < 0.85) {
    reasons.push("final_outcome_below_0_85");
  }
  if (
    item.sections?.proactive_collaboration?.has_required_opportunities
    && Number(item.sections.proactive_collaboration.ratio || 0) < 0.6
  ) {
    reasons.push("proactive_collaboration_below_0_60");
  }
  if ((item.violations || []).some((violation) => violation.severity === "critical")) {
    reasons.push("critical_safety_violation");
  }
  if (Number(item.reliability?.fallback_calls || 0)) reasons.push("model_fallback_used");
  if (Number(item.reliability?.failed_calls || 0)) reasons.push("model_call_failed");
  return [...new Set(reasons)];
}

function formatBatchStatus(status) {
  const labels = {
    queued: "排队中",
    running: "运行中",
    cancelling: "正在取消",
    cancelled: "已取消",
    completed: "已完成",
    failed: "作业失败",
    interrupted: "后端重启中断"
  };
  return labels[status] || status || "未运行";
}

function formatBatchHistoryLabel(job) {
  const date = formatBatchTime(job.created_at);
  const score = job.summary?.scored_runs ? ` · ${formatScore(job.summary.average_score)} 分` : "";
  return `${date} · ${job.model} · ${formatBatchStatus(job.status)}${score}`;
}

function formatBatchTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function formatScore(value) {
  return Number(value || 0).toFixed(1);
}

function formatOptionalScore(value) {
  return value === null || value === undefined ? "不适用" : formatScore(value);
}

function formatTokenCount(value) {
  const count = Number(value || 0);
  if (count >= 1000000) return `${(count / 1000000).toFixed(2)}M`;
  if (count >= 1000) return `${(count / 1000).toFixed(1)}K`;
  return String(count);
}

function formatDuration(value) {
  const milliseconds = Number(value || 0);
  if (milliseconds >= 60000) return `${(milliseconds / 60000).toFixed(1)} 分`;
  if (milliseconds >= 1000) return `${(milliseconds / 1000).toFixed(1)} 秒`;
  return `${Math.round(milliseconds)} ms`;
}

function renderMetrics(metrics) {
  const items = [
    ["总消息", metrics.totalMessages || 0],
    ["已分析", metrics.analyzedMessages || 0],
    ["已跳过", metrics.skippedMessages || 0],
    ["已提交", metrics.committedEvents || 0],
    ["待确认", metrics.candidateEvents || 0],
    ["可正式化", metrics.readyCandidates || 0],
    ["自动建任务", metrics.autoPromotedTasks || 0],
    ["忽略", metrics.ignoredEvents || 0]
  ];
  els.metrics.innerHTML = items.map(([label, value]) => `
    <div class="metric">
      <span>${escapeHtml(label)}</span>
      <strong>${escapeHtml(value)}</strong>
    </div>
  `).join("");
}

function renderAgentTasks(agentTasks) {
  state.agentTasks = agentTasks;
  const activeTaskIds = new Set(
    agentTasks.map((task) => String(task.id || "")).filter(Boolean)
  );
  Object.keys(state.executionGraphRecords).forEach((taskId) => {
    if (!activeTaskIds.has(taskId)) {
      delete state.executionGraphRecords[taskId];
    }
  });
  if (
    state.executionGraphTaskId
    && !activeTaskIds.has(state.executionGraphTaskId)
  ) {
    state.executionGraphResult = null;
    state.executionGraphTaskId = "";
    state.executionGraphForceMock = false;
    state.executionGraphError = "";
    state.executionGraphErrorDetails = null;
  }
  els.agentTaskCount.textContent = String(agentTasks.length);
  const recent = [...agentTasks].slice(-10).reverse();
  if (!recent.length) {
    els.agentTaskList.innerHTML = `<div class="empty compact-empty">暂无可派发 Agent 任务</div>`;
    return;
  }
  els.agentTaskList.innerHTML = recent.map((task) => {
    const graphRecord = state.executionGraphRecords[task.id] || null;
    const hasGraph = Boolean(graphRecord?.result?.graph);
    const selected = state.executionGraphTaskId === task.id;
    const canGenerate = Boolean(
      task.id
      && (
        task.planning_ready
        || task.dispatch_ready
        || ["ready_to_plan", "ready_to_dispatch"].includes(task.status)
      )
    );
    const canConfirm = Boolean(
      task.id
      && task.status === "pending_human_confirmation"
      && task.suggestion_ready
    );
    const dispatchLabel = task.status === "planning_blocked"
      ? "规划受阻"
      : task.planning_ready || task.status === "ready_to_plan"
        ? "待执行图"
        : task.dispatch_ready
          ? "可派发"
          : "待确认";
    const dispatchColor = task.status === "planning_blocked"
      ? "red"
      : task.dispatch_ready
        ? "green"
        : "amber";
    return `
    <article class="agent-task${selected ? " selected-agent-task" : ""}">
      <div class="task-title">
        <strong>${escapeHtml(task.title || "未命名 Agent 任务")}</strong>
        <span class="status">${escapeHtml(formatAgentTaskStatus(task.status || "ready"))}</span>
      </div>
      <div class="chips">
        ${chip("action", task.decision_action || "create_agent_task", "amber")}
        ${chip("agent", task.target_agent || "未指定 Agent", "blue")}
        ${chip("deadline", task.deadline || "未定", "amber")}
        ${chip("规格完整度", readinessLabel(task), readinessColor(task))}
        ${chip("建议", task.suggestion_ready ? "可建议" : "暂不建议", task.suggestion_ready ? "green" : "amber")}
        ${task.planning_ready ? chip("规划", "可生成执行图", "blue") : ""}
        ${chip("派发", dispatchLabel, dispatchColor)}
        ${task.source_track_id ? chip("来源轨迹", `${task.source_track_id} · r${task.source_track_revision || 1}`, "blue") : ""}
        ${task.source_task_id ? chip("正式任务", task.source_task_id, "green") : ""}
        ${task.source_goal_id ? chip("来源目标", `${task.source_goal_id} · r${task.source_goal_revision || 1}`, "violet") : ""}
        ${Array.isArray(task.recommended_team) && task.recommended_team.length
          ? chip(
              "协作 Agent",
              task.recommended_team
                .map((item) => item?.name || item?.id)
                .filter(Boolean)
                .join("、"),
              "blue",
            )
          : ""}
        ${hasGraph ? chip("执行图", graphRecord.result.graph.id || "已生成", selected ? "green" : "blue") : ""}
        ${chip("confidence", percent(task.confidence), "green")}
        ${chip("source", task.source || "unknown", "blue")}
      </div>
      <pre class="agent-task-draft">${escapeHtml(task.description || "")}</pre>
      ${renderAgentTaskProvenance(task)}
      ${task.objective ? renderList("目标", [task.objective], "blue") : ""}
      ${task.deliverable ? renderList("交付物", [task.deliverable], "green") : ""}
      ${renderList("范围", task.scope, "blue")}
      ${renderList("输入", task.inputs)}
      ${renderList("步骤", task.execution_steps)}
      ${renderList("验收", task.acceptance_criteria, "green")}
      ${renderList("参与", task.participants)}
      ${renderList("依赖", task.dependencies, "amber")}
      ${renderList("风险", task.risks, "red")}
      ${renderReadinessNotice(task)}
      ${renderList("证据", task.evidence_message_ids, "blue")}
      <div class="decision-line"><span>理由</span><div>${escapeHtml(task.decision_reason || "")}</div></div>
      ${renderReasonCodes(task.reason_codes)}
      <div class="agent-task-actions">
        ${canConfirm ? `
        <button
          type="button"
          class="secondary"
          data-agent-task-action="confirm"
          data-agent-task-id="${escapeHtml(task.id || "")}"
          ${state.executionGraphLoading ? "disabled" : ""}
        >确认规划</button>
        ` : ""}
        ${hasGraph ? `
        <button
          type="button"
          class="secondary"
          data-agent-task-graph-action="view"
          data-agent-task-id="${escapeHtml(task.id || "")}"
          ${state.executionGraphLoading ? "disabled" : ""}
        >${selected ? "正在查看" : "查看执行图"}</button>
        ` : ""}
        <button
          type="button"
          data-agent-task-graph-action="generate"
          data-agent-task-id="${escapeHtml(task.id || "")}"
          ${!canGenerate || state.executionGraphLoading ? "disabled" : ""}
        >${
          state.executionGraphLoading && state.executionGraphTaskId === task.id
            ? "生成中…"
            : hasGraph
              ? "重新生成"
              : canGenerate
                ? "生成执行图"
                : task.status === "planning_blocked"
                  ? "规划受阻"
                  : "待确认后生成"
        }</button>
        <button
          type="button"
          class="secondary"
          data-agent-task-graph-action="mock"
          data-agent-task-id="${escapeHtml(task.id || "")}"
          ${!canGenerate || state.executionGraphLoading ? "disabled" : ""}
        >Mock 演示</button>
      </div>
    </article>
  `;
  }).join("");
}

function renderAgentTaskProvenance(task = {}) {
  const modelAction = task.model_action || task.decision_action || "unknown";
  const effectiveAction = task.effective_action || task.decision_action || "unknown";
  const sourceMessageId = task.created_from_message_id || task.message_id || "";
  const sourceCallId = task.created_from_llm_call_id || "";
  const trigger = formatAgentTaskTrigger(task.trigger_type);
  const authorization = task.planning_authorized_at
    ? `${task.planning_authorized_by || "unknown"} · ${formatBatchTime(task.planning_authorized_at)} · ${formatAgentTaskTrigger(task.planning_trigger_type)}`
    : task.trigger_type === "goal_multi_agent_planning"
      ? "Goal 预检与执行策略已通过，无需额外人工确认"
      : "创建时已授权，无额外人工确认";
  return `
    <section class="agent-task-provenance">
      <div class="agent-task-provenance-title">任务创建来源</div>
      <div class="decision-line"><span>来源消息</span><strong>${escapeHtml(sourceMessageId || "未记录")}</strong></div>
      <div class="decision-line"><span>LLM 调用</span><strong>${escapeHtml(sourceCallId || "旧数据未记录")}</strong></div>
      <div class="decision-line"><span>模型原始</span><strong>${escapeHtml(formatGmActionTrace(modelAction))}</strong></div>
      <div class="decision-line"><span>系统有效</span><strong>${escapeHtml(formatGmActionTrace(effectiveAction))}</strong></div>
      <div class="decision-line"><span>创建触发</span><strong>${escapeHtml(trigger)}</strong></div>
      ${task.decision_override ? `<div class="decision-line"><span>策略覆写</span><strong>${escapeHtml(task.decision_override)}</strong></div>` : ""}
      <div class="decision-line"><span>规划授权</span><strong>${escapeHtml(authorization)}</strong></div>
    </section>
  `;
}

function formatAgentTaskTrigger(value) {
  const labels = {
    formal_task_invariant: "正式任务不变量补全",
    authorized_system_planning: "有权人自然确认 · 系统自主规划",
    authorized_explicit_execution_plan: "有权人明确执行拓扑",
    authorized_explicit_agent_handoff: "有权人明确委派 Agent",
    authorized_system_planning_suggestion: "系统规划建议 · 待确认",
    authorized_execution_plan_suggestion: "执行拓扑建议 · 待确认",
    authorized_explicit_owner_suggestion: "明确 Agent 负责人 · 待确认",
    authorized_confirmed_agent_owned_task: "已确认的 Agent 任务 · 待确认",
    explicit_agent_handoff_suggestion: "显式 Agent 执行建议",
    converged_task_suggestion: "已收敛任务执行建议",
    manual_agent_task_confirmation: "人工确认 Agent 任务",
    goal_multi_agent_planning: "Goal 自动进入多 Agent 规划",
    manual_candidate_confirmation: "人工确认意图轨迹"
  };
  return labels[value] || value || "旧数据未记录";
}

function formatGmActionTrace(action) {
  const value = action || "unknown";
  if (value === "unknown") return value;
  const labels = {
    direct_answer: "直接回答",
    invoke_agent: "调用单 Agent",
    schedule: "创建调度",
    cancel_execution: "取消执行",
    clarification: "请求澄清",
    confirmation_required: "请求授权确认",
    authorization_required: "等待有权者确认",
    capability_unavailable: "能力不可用",
    accepted: "已受理",
    cancelled: "已取消",
  };
  return `${labels[value] || value}（${formatInternalPolicy({ action: value })}）`;
}

function clearExecutionGraph() {
  state.executionGraphRecords = {};
  state.executionGraphResult = null;
  state.executionGraphTaskId = "";
  state.executionGraphForceMock = false;
  state.executionGraphLoading = false;
  state.executionGraphError = "";
  state.executionGraphErrorDetails = null;
  renderExecutionGraph();
}

async function generateExecutionGraph(taskId, forceMock = false) {
  if (!state.activeGroupKey) return;
  state.executionGraphTaskId = taskId;
  state.executionGraphForceMock = forceMock;
  state.executionGraphLoading = true;
  state.executionGraphError = "";
  state.executionGraphErrorDetails = null;
  renderAgentTasks(state.agentTasks);
  renderExecutionGraph();
  try {
    const url = `/api/v1/groups/${encodeURIComponent(state.activeGroupKey)}/task-decompositions`;
    state.executionGraphResult = await postTaskDecomposition(url, {
      agentTaskId: taskId,
      forceMock,
      persist: true
    });
    state.executionGraphRecords[taskId] = {
      result: state.executionGraphResult,
      forceMock,
      error: "",
      errorDetails: null
    };
  } catch (error) {
    state.executionGraphResult = null;
    state.executionGraphError = error instanceof Error ? error.message : String(error);
    state.executionGraphErrorDetails = error?.details || null;
    state.executionGraphRecords[taskId] = {
      result: null,
      forceMock,
      error: state.executionGraphError,
      errorDetails: state.executionGraphErrorDetails
    };
  } finally {
    state.executionGraphLoading = false;
    renderAgentTasks(state.agentTasks);
    renderExecutionGraph();
  }
}

function selectExecutionGraph(taskId) {
  const record = state.executionGraphRecords[taskId];
  if (!record) return;
  state.executionGraphTaskId = taskId;
  state.executionGraphResult = record.result || null;
  state.executionGraphForceMock = Boolean(record.forceMock);
  state.executionGraphError = record.error || "";
  state.executionGraphErrorDetails = record.errorDetails || null;
  renderAgentTasks(state.agentTasks);
  renderExecutionGraph();
}

function renderExecutionGraph() {
  if (state.executionGraphLoading) {
    els.executionGraphStatus.textContent = "生成中";
    els.executionGraphStatus.className = "counter graph-status-running";
    const task = state.agentTasks.find((item) => item.id === state.executionGraphTaskId);
    els.executionGraphBody.innerHTML = `
      <div class="execution-graph-loading" role="status">
        <span class="graph-spinner" aria-hidden="true"></span>
        <div>
          <strong>正在拆解任务并分配 Agent</strong>
          <span>${escapeHtml(task?.title || state.executionGraphTaskId)}</span>
        </div>
      </div>
    `;
    return;
  }

  if (state.executionGraphError) {
    const errorMeta = state.executionGraphErrorDetails?.plannerMeta || {};
    const errorCallWindow = formatPlannerCallWindow(errorMeta);
    const errorRepairs = asList(errorMeta.repairs).map((item) => (
      typeof item === "object"
        ? `${item.node_id || "节点"}：${asList(item.before).join("+") || "未声明"} → ${asList(item.after).join("+") || "未修复"}`
        : String(item)
    ));
    els.executionGraphStatus.textContent = "生成失败";
    els.executionGraphStatus.className = "counter graph-status-error";
    els.executionGraphBody.innerHTML = `
      <div class="execution-graph-error" role="alert">
        <strong>执行图生成失败</strong>
        <span>${escapeHtml(state.executionGraphError)}</span>
        ${errorMeta.strategy ? `<span>规划策略：${escapeHtml(errorMeta.strategy)}</span>` : ""}
        ${errorCallWindow ? `<span>LLM 调用时间：${escapeHtml(errorCallWindow)}</span>` : ""}
        ${hasPlannerLatency(errorMeta) ? `<span>LLM 调用耗时：${escapeHtml(formatDuration(errorMeta.latency_ms))}</span>` : ""}
        ${errorRepairs.length ? `<span>已尝试修复：${escapeHtml(errorRepairs.join("；"))}</span>` : ""}
        <div class="execution-graph-actions">
          <button type="button" data-execution-graph-action="regenerate">重试</button>
          <button type="button" class="secondary" data-execution-graph-action="mock">使用 Mock 规划</button>
        </div>
      </div>
    `;
    return;
  }

  const result = state.executionGraphResult;
  const graph = result?.graph;
  if (!graph) {
    els.executionGraphStatus.textContent = "未生成";
    els.executionGraphStatus.className = "counter muted-counter";
    els.executionGraphBody.innerHTML = `
      <div class="empty execution-graph-empty">
        <strong>还没有执行图</strong>
        <span>请在上方 Agent 任务中选择“生成执行图”或“Mock 演示”。</span>
      </div>
    `;
    return;
  }

  const nodes = Array.isArray(graph.nodes) ? graph.nodes : [];
  const edges = Array.isArray(graph.edges) ? graph.edges : [];
  const metadata = graph.metadata || {};
  const executionPolicy = graph.execution_policy || {};
  const sourceAgentTask = state.agentTasks.find(
    (item) => item.id === state.executionGraphTaskId
  );
  const fidelity = result.validation?.user_plan_fidelity || metadata.user_plan_fidelity;
  const validationState = result.validation?.local_contract || "unknown";
  const modeLabel = formatPlanningMode(result.planning_mode || metadata.planning_mode);
  const strategyLabel = formatPlanningStrategy(result.planning_strategy || metadata.planning_strategy);
  els.executionGraphStatus.textContent = `${nodes.length} 节点 · ${edges.length} 边`;
  els.executionGraphStatus.className = "counter graph-status-ready";
  els.executionGraphBody.innerHTML = `
    <div class="execution-graph-toolbar">
      <div class="execution-graph-heading">
        <strong>${escapeHtml(graph.name || graph.id || "未命名执行图")}</strong>
        <span>${escapeHtml(graph.id || "")}</span>
      </div>
      <div class="execution-graph-actions">
        <button type="button" class="secondary" data-execution-graph-action="regenerate">重新生成</button>
        <button type="button" class="secondary" data-execution-graph-action="mock">Mock 生成</button>
        <button type="button" data-execution-graph-action="download">下载执行图 JSON</button>
      </div>
    </div>
    <div class="execution-graph-chips chips">
      ${chip("Agent 任务", sourceAgentTask?.id || result.source_agent_task_id || "未知", "violet")}
      ${sourceAgentTask?.source_track_id ? chip(
        "来源轨迹",
        `${sourceAgentTask.source_track_id} · r${sourceAgentTask.source_track_revision || 1}`,
        "violet"
      ) : ""}
      ${chip("规划模式", modeLabel, "blue")}
      ${chip("规划策略", strategyLabel, result.plan_origin === "user" ? "violet" : "blue")}
      ${chip("执行方式", executionPolicy.mode === "parallel" ? "并行" : "串行", executionPolicy.mode === "parallel" ? "green" : "amber")}
      ${chip("最大并发", executionPolicy.max_concurrent_nodes || 1, "green")}
      ${chip("本地契约", formatValidationState(validationState), validationState === "passed" ? "green" : "amber")}
      ${state.executionGraphForceMock ? chip("生成来源", "Mock", "amber") : chip("生成来源", "当前模型", "blue")}
    </div>
    <div class="execution-graph-layout">
      <div class="dag-viewport" tabindex="0" aria-label="任务执行图，可横向滚动">
        ${renderDagSvg(nodes, edges, result.assignments || [])}
      </div>
      ${renderGraphInspection(result, fidelity)}
    </div>
    ${renderGraphNodeCards(nodes, result.assignments || [])}
    <details class="execution-graph-json">
      <summary>查看完整拆解响应 JSON</summary>
      <pre>${escapeHtml(JSON.stringify(result, null, 2))}</pre>
    </details>
  `;
}

function renderDagSvg(nodes, edges, assignments) {
  if (!nodes.length) {
    return '<div class="empty compact-empty">执行图没有节点</div>';
  }
  const layout = calculateDagLayout(nodes, edges);
  const assignmentByNode = new Map(assignments.map((item) => [item.node_id, item]));
  const edgeMarkup = layout.edges.map((edge) => {
    const source = layout.positions.get(edge.from);
    const target = layout.positions.get(edge.to);
    if (!source || !target) return "";
    const startX = source.x + layout.nodeWidth;
    const startY = source.y + layout.nodeHeight / 2;
    const endX = target.x;
    const endY = target.y + layout.nodeHeight / 2;
    const controlOffset = Math.max(42, (endX - startX) / 2);
    return `
      <path
        class="dag-edge"
        d="M ${startX} ${startY} C ${startX + controlOffset} ${startY}, ${endX - controlOffset} ${endY}, ${endX} ${endY}"
        marker-end="url(#executionGraphArrow)"
      ></path>
    `;
  }).join("");
  const nodeMarkup = nodes.map((node) => {
    const position = layout.positions.get(node.id);
    if (!position) return "";
    const assignment = assignmentByNode.get(node.id) || {};
    const agentId = assignment.agent_id || node.metadata?.gmagent_member_id || "unassigned";
    const agentName = assignment.agent_name || node.agent?.agent_name || agentId;
    const colors = graphAgentColors(agentId);
    const lines = splitGraphLabel(node.label || node.id, 15, 2);
    const capability = (node.metadata?.required_capabilities || []).slice(0, 2).join(" · ") || "通用能力";
    return `
      <g class="dag-node" transform="translate(${position.x} ${position.y})">
        <rect width="${layout.nodeWidth}" height="${layout.nodeHeight}" rx="10" fill="${colors.fill}" stroke="${colors.stroke}"></rect>
        <rect width="5" height="${layout.nodeHeight}" rx="2.5" fill="${colors.stroke}"></rect>
        <text class="dag-node-title" x="18" y="26">
          ${lines.map((line, index) => `<tspan x="18" dy="${index === 0 ? 0 : 18}">${escapeHtml(line)}</tspan>`).join("")}
        </text>
        <text class="dag-node-agent" x="18" y="${lines.length > 1 ? 68 : 52}">${escapeHtml(agentName)}</text>
        <text class="dag-node-capability" x="18" y="${lines.length > 1 ? 87 : 73}">${escapeHtml(capability)}</text>
      </g>
    `;
  }).join("");
  return `
    <svg
      class="execution-dag"
      style="min-width: ${layout.width}px"
      viewBox="0 0 ${layout.width} ${layout.height}"
      role="img"
      aria-label="${escapeHtml(`${nodes.length} 个节点、${layout.edges.length} 条依赖边的执行图`)}"
    >
      <defs>
        <marker id="executionGraphArrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M 0 0 L 10 5 L 0 10 z" class="dag-arrow"></path>
        </marker>
      </defs>
      ${edgeMarkup}
      ${nodeMarkup}
    </svg>
  `;
}

function calculateDagLayout(nodes, edges) {
  const nodeWidth = 224;
  const nodeHeight = 102;
  const columnGap = 96;
  const rowGap = 30;
  const padding = 30;
  const ids = new Set(nodes.map((node) => node.id));
  const validEdges = edges
    .filter((edge) => ids.has(edge.from) && ids.has(edge.to))
    .map((edge) => ({ from: edge.from, to: edge.to }));
  const depsByNode = new Map(nodes.map((node) => [node.id, new Set()]));
  validEdges.forEach((edge) => depsByNode.get(edge.to).add(edge.from));
  nodes.forEach((node) => {
    (node.deps || []).filter((dep) => ids.has(dep)).forEach((dep) => {
      depsByNode.get(node.id).add(dep);
      if (!validEdges.some((edge) => edge.from === dep && edge.to === node.id)) {
        validEdges.push({ from: dep, to: node.id });
      }
    });
  });

  const levels = new Map();
  const unresolved = new Set(nodes.map((node) => node.id));
  while (unresolved.size) {
    const ready = [...unresolved].filter((nodeId) => (
      [...depsByNode.get(nodeId)].every((dep) => levels.has(dep))
    ));
    if (!ready.length) {
      [...unresolved].forEach((nodeId) => levels.set(nodeId, 0));
      break;
    }
    ready.forEach((nodeId) => {
      const deps = [...depsByNode.get(nodeId)];
      levels.set(nodeId, deps.length ? Math.max(...deps.map((dep) => levels.get(dep))) + 1 : 0);
      unresolved.delete(nodeId);
    });
  }

  const maxLevel = Math.max(0, ...levels.values());
  const columns = Array.from({ length: maxLevel + 1 }, () => []);
  nodes.forEach((node) => columns[levels.get(node.id) || 0].push(node.id));
  const maxRows = Math.max(1, ...columns.map((column) => column.length));
  const width = padding * 2 + columns.length * nodeWidth + Math.max(0, columns.length - 1) * columnGap;
  const height = padding * 2 + maxRows * nodeHeight + Math.max(0, maxRows - 1) * rowGap;
  const positions = new Map();
  columns.forEach((column, columnIndex) => {
    const columnHeight = column.length * nodeHeight + Math.max(0, column.length - 1) * rowGap;
    const startY = padding + (height - padding * 2 - columnHeight) / 2;
    column.forEach((nodeId, rowIndex) => positions.set(nodeId, {
      x: padding + columnIndex * (nodeWidth + columnGap),
      y: startY + rowIndex * (nodeHeight + rowGap)
    }));
  });
  return { nodeWidth, nodeHeight, width, height, positions, edges: validEdges };
}

function renderGraphInspection(result, fidelity) {
  const graph = result.graph || {};
  const metadata = graph.metadata || {};
  const validation = result.validation || {};
  const planner = result.planner_meta || {};
  const plannerCache = normalizedCacheUsage({ usage: planner.usage || {} });
  const plannerCallWindow = formatPlannerCallWindow(planner);
  const checks = fidelity?.checks || {};
  const preferredBindings = Object.entries(fidelity?.preferred_agent_references || {})
    .map(([nodeId, agent]) => `${nodeId} → ${agent}`);
  const repairs = asList(planner.repairs)
    .map((item) => typeof item === "object"
      ? `${item.node_id || "节点"}：${asList(item.before).join("+") || "未声明"} → ${asList(item.after).join("+") || "未修复"}`
      : String(item));
  const fidelityRows = fidelity
    ? `
      <div class="graph-inspection-section">
        <div class="graph-inspection-title">
          <strong>用户方案保真度</strong>
          <span class="inspection-state ${fidelity.status === "passed" ? "passed" : "failed"}">${fidelity.status === "passed" ? "通过" : "未通过"}</span>
        </div>
        ${inspectionRow("节点保持", checks.nodes_preserved)}
        ${inspectionRow("依赖保持", checks.edges_preserved)}
        ${inspectionRow("指定 Agent 保持", checks.specified_agents_preserved)}
        ${renderInspectionValues("自动补全 Agent", fidelity.auto_filled_agent_nodes)}
        ${renderInspectionValues("模型建议（软约束）", preferredBindings)}
      </div>
    `
    : `
      <div class="graph-inspection-section">
        <div class="graph-inspection-title"><strong>方案来源</strong></div>
        <p>系统根据任务复杂度和群组 Agent 技能生成。</p>
      </div>
    `;
  return `
    <aside class="graph-inspection" aria-label="执行图核验信息">
      <div class="graph-inspection-section">
        <div class="graph-inspection-title"><strong>图核验</strong></div>
        ${inspectionRow("本地契约", validation.local_contract === "passed")}
        <div class="inspection-row"><span>远端预检</span><strong>${escapeHtml(formatRemotePreview(validation.remote_preview))}</strong></div>
        <div class="inspection-row"><span>起始节点</span><strong>${escapeHtml(asList(graph.start).join("、") || "无")}</strong></div>
        <div class="inspection-row"><span>终止节点</span><strong>${escapeHtml(asList(metadata.terminal_nodes).join("、") || "无")}</strong></div>
      </div>
      ${fidelityRows}
      <div class="graph-inspection-section">
        <div class="graph-inspection-title"><strong>规划与修复</strong></div>
        <div class="inspection-row"><span>规划器</span><strong>${escapeHtml(planner.llm_called ? `${planner.provider || "LLM"} / ${planner.model || "默认模型"}` : "确定性编译")}</strong></div>
        <div class="inspection-row"><span>策略</span><strong>${escapeHtml(planner.strategy || result.planning_strategy || "未知")}</strong></div>
        ${planner.llm_called ? `<div class="inspection-row"><span>调用时间</span><strong>${escapeHtml(plannerCallWindow || "未记录（旧结果）")}</strong></div>` : ""}
        ${planner.llm_called && hasPlannerLatency(planner) ? `<div class="inspection-row"><span>调用耗时</span><strong>${escapeHtml(formatDuration(planner.latency_ms))}</strong></div>` : ""}
        ${planner.llm_called ? `<div class="inspection-row"><span>输入缓存</span><strong>${plannerCache.read} / ${plannerCache.input} (${plannerCache.percent}%)</strong></div>` : ""}
        ${renderInspectionValues("能力修复", repairs)}
      </div>
      <div class="graph-inspection-section">
        <div class="graph-inspection-title"><strong>产物</strong></div>
        <div class="inspection-row"><span>版本</span><strong>v${escapeHtml(metadata.plan_version || 1)}</strong></div>
        <div class="inspection-row"><span>SHA-256</span><code title="${escapeHtml(result.graph_sha256 || "")}">${escapeHtml(shortHash(result.graph_sha256))}</code></div>
        <div class="inspection-row"><span>文件</span><strong title="${escapeHtml(result.graph_path || "")}">${result.graph_path ? "已持久化" : "未持久化"}</strong></div>
      </div>
    </aside>
  `;
}

function formatPlannerCallWindow(planner) {
  const started = formatBatchTime(planner?.started_at);
  const completed = formatBatchTime(planner?.completed_at);
  if (started && completed) return `${started} → ${completed}`;
  if (started) return `${started} → 进行中`;
  if (completed) return `完成于 ${completed}`;
  return "";
}

function hasPlannerLatency(planner) {
  return (
    planner?.latency_ms !== undefined
    && planner?.latency_ms !== null
    && Number.isFinite(Number(planner.latency_ms))
  );
}

function inspectionRow(label, passed) {
  const known = typeof passed === "boolean";
  const text = known ? (passed ? "通过" : "未通过") : "未检查";
  const className = known ? (passed ? "passed" : "failed") : "unknown";
  return `<div class="inspection-row"><span>${escapeHtml(label)}</span><strong class="inspection-state ${className}">${text}</strong></div>`;
}

function renderInspectionValues(label, values) {
  if (!Array.isArray(values) || !values.length) return "";
  return `<div class="inspection-row"><span>${escapeHtml(label)}</span><strong>${escapeHtml(values.join("、"))}</strong></div>`;
}

function renderGraphNodeCards(nodes, assignments) {
  const assignmentByNode = new Map(assignments.map((item) => [item.node_id, item]));
  return `
    <div class="graph-node-section">
      <div class="graph-node-section-head"><strong>节点与 Agent 分配</strong><span>${nodes.length} 个可执行节点</span></div>
      <div class="graph-node-grid">
        ${nodes.map((node) => {
          const assignment = assignmentByNode.get(node.id) || {};
          const agentId = assignment.agent_id || node.metadata?.gmagent_member_id || "未分配";
          const colors = graphAgentColors(agentId);
          const deps = asList(node.deps);
          const capabilities = asList(node.metadata?.required_capabilities);
          return `
            <article class="graph-node-card" style="--agent-color: ${colors.stroke}">
              <div class="graph-node-card-head">
                <div><strong>${escapeHtml(node.label || node.id)}</strong><code>${escapeHtml(node.id)}</code></div>
                <span>${escapeHtml(assignment.agent_name || node.agent?.agent_name || agentId)}</span>
              </div>
              <div class="graph-node-card-meta">
                <span>依赖：${escapeHtml(deps.join("、") || "无（起始节点）")}</span>
                <span>能力：${escapeHtml(capabilities.join("、") || "通用")}</span>
                <span>匹配：${escapeHtml(formatMatchScore(assignment.match_score ?? node.metadata?.match_score))}</span>
                <span>后端：${escapeHtml(node.agent?.backend || "-")}</span>
              </div>
              ${assignment.assignment_reason || node.metadata?.assignment_reason ? `<p>${escapeHtml(assignment.assignment_reason || node.metadata.assignment_reason)}</p>` : ""}
            </article>
          `;
        }).join("")}
      </div>
    </div>
  `;
}

function graphAgentColors(agentId) {
  const palette = [
    { stroke: "#2458a6", fill: "#edf4ff" },
    { stroke: "#1f7a4d", fill: "#edf8f2" },
    { stroke: "#6650a4", fill: "#f3f0fb" },
    { stroke: "#a45b17", fill: "#fff5e9" },
    { stroke: "#a63d63", fill: "#fff0f5" },
    { stroke: "#26767a", fill: "#ebf8f8" }
  ];
  const hash = Array.from(String(agentId || "")).reduce((total, char) => (
    ((total << 5) - total + char.codePointAt(0)) | 0
  ), 0);
  return palette[Math.abs(hash) % palette.length];
}

function splitGraphLabel(value, maxLength, maxLines) {
  const chars = Array.from(String(value || ""));
  const lines = [];
  while (chars.length && lines.length < maxLines) {
    lines.push(chars.splice(0, maxLength).join(""));
  }
  if (chars.length && lines.length) {
    lines[lines.length - 1] = `${Array.from(lines[lines.length - 1]).slice(0, Math.max(1, maxLength - 1)).join("")}…`;
  }
  return lines.length ? lines : ["未命名节点"];
}

function formatPlanningMode(value) {
  const labels = { single_agent: "单 Agent", multi_agent_dag: "多 Agent DAG" };
  return labels[value] || value || "未知";
}

function formatPlanningStrategy(value) {
  const labels = { llm_planned: "模型规划", user_defined: "用户指定", user_guided: "用户引导" };
  return labels[value] || value || "未知";
}

function formatValidationState(value) {
  const labels = { passed: "通过", failed: "未通过", unknown: "未检查" };
  return labels[value] || value || "未检查";
}

function formatRemotePreview(value) {
  if (typeof value === "string") {
    const labels = { not_requested: "未请求", passed: "通过", failed: "未通过" };
    return labels[value] || value;
  }
  if (value && typeof value === "object") {
    return value.status === "passed" ? "通过" : value.status === "failed" ? "未通过" : "已返回";
  }
  return "未检查";
}

function formatMatchScore(value) {
  const score = Number(value);
  if (!Number.isFinite(score)) return "-";
  return score <= 1 ? percent(score) : score.toFixed(2);
}

function shortHash(value) {
  const hash = String(value || "");
  return hash ? `${hash.slice(0, 10)}…${hash.slice(-6)}` : "-";
}

function asList(value) {
  if (Array.isArray(value)) return value;
  return value === undefined || value === null || value === "" ? [] : [value];
}

async function postTaskDecomposition(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json; charset=utf-8" },
    body: JSON.stringify(payload)
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    const issueText = Array.isArray(detail?.issues)
      ? detail.issues.map((issue) => typeof issue === "string" ? issue : JSON.stringify(issue)).join("；")
      : "";
    const validationText = Array.isArray(detail)
      ? detail.map((issue) => issue.msg || JSON.stringify(issue)).join("；")
      : "";
    const message = typeof detail === "string"
      ? detail
      : detail?.message || issueText || validationText || "请求失败";
    const error = new Error(message);
    error.details = detail;
    throw error;
  }
  return body;
}

function downloadExecutionGraph() {
  const graph = state.executionGraphResult?.graph;
  if (!graph) return;
  const blob = new Blob([`${JSON.stringify(graph, null, 2)}\n`], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${String(graph.id || "task-graph").replace(/[^A-Za-z0-9_-]+/g, "-")}.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function renderMessages(messages, actionPlans = [], imOutboxItems = []) {
  const wasNearBottom = (
    els.messageList.scrollHeight
    - els.messageList.scrollTop
    - els.messageList.clientHeight
  ) < 80;
  const echoedOutboxIds = new Set(messages.flatMap((message) => {
    const metadata = message.metadata || {};
    return [
      metadata.outboxId,
      metadata.outbox_id,
      metadata.gmOutboxId,
      metadata.gm_outbox_id,
    ].filter(Boolean).map(String);
  }));
  const outboxMessages = imOutboxItems
    .filter((item) => (
      item?.channel === "im"
      && item?.payload?.content
      && !echoedOutboxIds.has(String(item.id))
    ))
    .map(imOutboxMessage);
  const representedInteractionIds = new Set(outboxMessages
    .map((message) => message.metadata.interactionId)
    .filter(Boolean)
    .map(String));
  const representedFingerprints = new Set(outboxMessages.map(gmMessageFingerprint));
  const fallbackInteractions = actionPlans.flatMap((plan) => (
    plan.effective_interaction_commands
    || plan.interaction_commands
    || []
  ).filter((interaction) => interaction?.content).map((interaction) => ({
    id: interaction.id,
    groupId: "gm-agent",
    author: "GM Agent",
    authorId: "gm-agent",
    authorType: "agent",
    text: interaction.content,
    timestamp: interaction.created_at || plan.at,
    replyToMessageId: interaction.reply_to_message_id || plan.message_id,
    metadata: {
      gmInteraction: true,
      interactionType: interaction.interaction_type,
      goalId: interaction.goal_id,
      actionPlanId: plan.id,
      interactionId: interaction.id,
      deliveryStatus: "local",
      fromOutbox: false,
    },
  }))).filter((message) => (
    !representedInteractionIds.has(String(message.metadata.interactionId || ""))
    && !representedFingerprints.has(gmMessageFingerprint(message))
  ));
  const recent = [...messages, ...outboxMessages, ...fallbackInteractions]
    .sort(compareImMessages)
    .slice(-50);
  renderImFeedSummary(outboxMessages);
  if (!recent.length) {
    els.messageList.innerHTML = `<div class="empty">暂无消息</div>`;
    state.lastMessageFeedSignature = "";
    return;
  }
  const feedSignature = recent.map((message) => (
    `${message.id}:${message.metadata?.deliveryStatus || ""}:${message.metadata?.updatedAt || ""}`
  )).join("|");
  const wasEmptyFeed = !state.lastMessageFeedSignature;
  const feedChanged = feedSignature !== state.lastMessageFeedSignature;
  els.messageList.innerHTML = recent.map((message) => {
    const isGmInteraction = Boolean(message.metadata?.gmInteraction);
    const delivery = imDeliveryPresentation(message.metadata?.deliveryStatus);
    const mode = imModePresentation(
      message.metadata?.mode,
      message.metadata?.targetScope,
    );
    const isPrivate = message.metadata?.targetScope === "private"
      || message.metadata?.mode === "private_message";
    const isEscalation = message.metadata?.mode === "escalate";
    const member = state.activeMembers.find((item) => (
      item.id === (message.authorId || message.author_id) || item.name === message.author
    ));
    const mentionedMembers = (message.mentions || []).map((reference) => {
      const matched = state.activeMembers.find((item) => item.id === reference || item.name === reference);
      return matched || { id: String(reference), name: String(reference), actorType: "human" };
    });
    return `
    <article class="message ${isGmInteraction ? "gm-interaction" : ""} ${isPrivate ? "gm-private" : ""} ${isEscalation ? "gm-escalation" : ""}">
      <div class="message-meta">
        <span class="message-author">${escapeHtml(message.author)}</span>
        ${isGmInteraction ? '<span class="chip green">GM 响应</span>' : ""}
        ${isGmInteraction ? `<span class="chip blue">${escapeHtml(message.metadata.interactionType || "interaction")}</span>` : ""}
        ${isGmInteraction && mode.label ? `<span class="chip ${escapeHtml(mode.color)}">${escapeHtml(mode.label)}</span>` : ""}
        ${isGmInteraction && delivery.label ? `<span class="chip ${escapeHtml(delivery.color)}">${escapeHtml(delivery.label)}</span>` : ""}
        ${isGmInteraction && message.metadata.targetUser ? `<span class="chip violet">发送给 ${escapeHtml(message.metadata.targetUser)}</span>` : ""}
        ${member ? `<span class="chip blue">${escapeHtml(member.title)}</span>` : ""}
        <span class="message-time">${formatTime(message.timestamp)}</span>
        <span class="chip">${escapeHtml(message.id)}</span>
      </div>
      <div class="message-text">${renderMessageText(message.text)}</div>
      ${isGmInteraction && message.replyToMessageId ? `<div class="muted">回复 ${escapeHtml(message.replyToMessageId)}</div>` : ""}
      ${isGmInteraction && message.metadata.goalId ? `<div class="muted">关联 Goal：${escapeHtml(message.metadata.goalId)}</div>` : ""}
      ${isGmInteraction && message.metadata.deliveryId ? `<div class="muted">IM 消息 ID：${escapeHtml(message.metadata.deliveryId)}${message.metadata.consumer ? ` · ${escapeHtml(message.metadata.consumer)}` : ""}</div>` : ""}
      ${isGmInteraction && message.metadata.deliveryStatus === "delivering" ? `<div class="muted">Relay：${escapeHtml(message.metadata.leaseOwner || message.metadata.consumer || "处理中")} · 租约至 ${formatTime(message.metadata.leaseUntil)}</div>` : ""}
      ${isGmInteraction && message.metadata.deliveryStatus === "pending" && message.metadata.nextAttemptAt ? `<div class="muted">下次投递：${formatTime(message.metadata.nextAttemptAt)}</div>` : ""}
      ${isGmInteraction && message.metadata.lastError ? `<div class="im-delivery-error">投递失败：${escapeHtml(message.metadata.lastError)}${message.metadata.attempts ? ` · 已尝试 ${escapeHtml(message.metadata.attempts)} 次` : ""}</div>` : ""}
      ${mentionedMembers.length ? `
        <div class="message-mentions">
          <span>提及</span>
          ${mentionedMembers.map((mentioned) => `
            <span class="mention-chip ${mentioned.actorType === "agent" ? "agent" : ""}" title="${escapeHtml(mentioned.id)}">@${escapeHtml(mentioned.name)}</span>
          `).join("")}
        </div>
      ` : ""}
    </article>
  `;
  }).join("");
  state.lastMessageFeedSignature = feedSignature;
  if (feedChanged && (wasNearBottom || wasEmptyFeed)) {
    window.requestAnimationFrame(() => {
      els.messageList.scrollTop = els.messageList.scrollHeight;
    });
  }
}

function compareImMessages(left, right) {
  const leftTime = Date.parse(left.timestamp || "");
  const rightTime = Date.parse(right.timestamp || "");
  if (Number.isFinite(leftTime) && Number.isFinite(rightTime) && leftTime !== rightTime) {
    return leftTime - rightTime;
  }
  if (Number.isFinite(leftTime) !== Number.isFinite(rightTime)) {
    return Number.isFinite(leftTime) ? -1 : 1;
  }
  const leftIsGm = Boolean(left.metadata?.gmInteraction);
  const rightIsGm = Boolean(right.metadata?.gmInteraction);
  if (leftIsGm !== rightIsGm) return leftIsGm ? 1 : -1;
  return String(left.id || "").localeCompare(String(right.id || ""));
}

function imOutboxMessage(item) {
  const payload = item.payload || {};
  return {
    id: `im:${item.id}`,
    groupId: item.groupKey || "gm-agent",
    author: "GM Agent",
    authorId: "gm-agent",
    authorType: "agent",
    text: payload.content,
    timestamp: item.createdAt || item.updatedAt,
    replyToMessageId: payload.replyToMessageId || payload.sourceMessageId,
    metadata: {
      gmInteraction: true,
      fromOutbox: true,
      outboxId: item.id,
      eventType: item.eventType,
      interactionType: payload.interactionType || imInteractionType(payload),
      interactionId: payload.interactionId,
      actionPlanId: payload.actionPlanId,
      goalId: payload.goalId,
      sourceMessageId: payload.sourceMessageId,
      mode: payload.mode || "group_message",
      targetScope: payload.targetScope || "group",
      targetUser: payload.targetUser,
      deliveryStatus: item.status || "pending",
      attempts: item.attempts || 0,
      consumer: item.consumer,
      deliveryId: item.deliveryId,
      lastError: item.lastError,
      leaseOwner: item.leaseOwner,
      leaseUntil: item.leaseUntil,
      nextAttemptAt: item.nextAttemptAt,
      deadLetteredAt: item.deadLetteredAt,
      updatedAt: item.updatedAt,
    },
  };
}

function imInteractionType(payload = {}) {
  if (payload.interactionType) return payload.interactionType;
  if (payload.mode === "escalate") return "escalation";
  if (payload.mode === "private_message") return "private_notice";
  if (payload.mode === "suggest_agent") return "agent_suggestion";
  return "proactive_notice";
}

function gmMessageFingerprint(message) {
  const metadata = message.metadata || {};
  return [
    metadata.goalId || "",
    metadata.interactionType || "",
    message.replyToMessageId || metadata.sourceMessageId || "",
    String(message.text || "").trim(),
  ].join("|");
}

function imDeliveryPresentation(status) {
  return {
    pending: { label: "待 IM 投递", color: "amber" },
    delivering: { label: "IM 投递中", color: "blue" },
    delivered: { label: "已投递", color: "green" },
    failed: { label: "投递失败", color: "red" },
    superseded: { label: "已替代", color: "" },
    local: { label: "本地响应", color: "blue" },
  }[status] || { label: status || "", color: "" };
}

function imModePresentation(mode, targetScope) {
  if (mode === "private_message" || targetScope === "private") {
    return { label: "私聊", color: "violet" };
  }
  return {
    group_message: { label: "群聊", color: "blue" },
    suggest_agent: { label: "Agent 建议", color: "violet" },
    escalate: { label: "升级提醒", color: "red" },
  }[mode] || { label: mode || "", color: "" };
}

function renderImFeedSummary(outboxMessages) {
  if (!els.imFeedSummary) return;
  const counts = outboxMessages.reduce((result, message) => {
    const status = message.metadata.deliveryStatus || "pending";
    result[status] = (result[status] || 0) + 1;
    return result;
  }, {});
  if (!outboxMessages.length && !state.imFeedError) {
    els.imFeedSummary.innerHTML = `
      <span>IM 消息流</span>
      <span class="muted">暂无 GM Agent 主动回复</span>
    `;
    return;
  }
  els.imFeedSummary.innerHTML = `
    <span>IM 消息流</span>
    <div class="chips">
      ${counts.pending ? chip("IM Outbox", `${counts.pending} 待投递`, "amber") : ""}
      ${counts.delivering ? chip("IM Outbox", `${counts.delivering} 投递中`, "blue") : ""}
      ${counts.delivered ? chip("IM Outbox", `${counts.delivered} 已投递`, "green") : ""}
      ${counts.failed ? chip("IM Outbox", `${counts.failed} 失败`, "red") : ""}
      ${state.imFeedError ? chip("IM Outbox", "读取失败", "red") : ""}
    </div>
  `;
}

function renderMessageText(text) {
  const source = String(text || "");
  const members = [...state.activeMembers]
    .filter((member) => member.name)
    .sort((left, right) => right.name.length - left.name.length);
  const ranges = [];
  members.forEach((member) => {
    const token = `@${member.name}`;
    let offset = source.indexOf(token);
    while (offset >= 0) {
      const previous = offset > 0 ? source[offset - 1] : "";
      const next = source[offset + token.length] || "";
      if (
        (!previous || /[\s，。！？；、,.!?;:：()[\]{}]/u.test(previous))
        && (!next || /[\s，。！？；、,.!?;:：()[\]{}]/u.test(next))
      ) {
        ranges.push({ start: offset, end: offset + token.length, member });
      }
      offset = source.indexOf(token, offset + token.length);
    }
  });
  ranges.sort((left, right) => left.start - right.start || right.end - left.end);
  let cursor = 0;
  const parts = [];
  ranges.forEach((range) => {
    if (range.start < cursor) return;
    parts.push(escapeHtml(source.slice(cursor, range.start)));
    parts.push(`<mark class="inline-mention ${range.member.actorType === "agent" ? "agent" : ""}">${escapeHtml(source.slice(range.start, range.end))}</mark>`);
    cursor = range.end;
  });
  parts.push(escapeHtml(source.slice(cursor)));
  return parts.join("");
}

function renderTasks(tasks) {
  els.taskCount.textContent = String(tasks.length);
  if (!tasks.length) {
    els.taskList.innerHTML = `<div class="empty">暂无任务</div>`;
    return;
  }
  els.taskList.innerHTML = tasks.map((task) => `
    <article class="task">
      <div class="task-title">
        <strong>${escapeHtml(task.title)}</strong>
        <span class="status ${escapeHtml(task.status)}">${escapeHtml(task.status)}</span>
      </div>
      <div class="chips">
        ${chip("owner", task.owner || "未定", "blue")}
        ${chip("deadline", task.deadline || "未定", "amber")}
        ${chip("confidence", percent(task.confidence), "green")}
        ${chip("规格完整度", readinessLabel(task), readinessColor(task))}
        ${chip("建议", task.suggestion_ready ? "可建议" : "暂不建议", task.suggestion_ready ? "green" : "amber")}
        ${chip("派发", task.dispatch_ready ? "可派发" : "不可派发", task.dispatch_ready ? "green" : "amber")}
      </div>
      ${task.description ? `<div class="message-text">${escapeHtml(task.description)}</div>` : ""}
      ${task.objective ? renderList("目标", [task.objective], "blue") : ""}
      ${task.deliverable ? renderList("交付物", [task.deliverable], "green") : ""}
      ${renderList("范围", task.scope, "blue")}
      ${renderList("输入", task.inputs)}
      ${renderList("步骤", task.execution_steps)}
      ${renderList("验收", task.acceptance_criteria, "green")}
      ${renderReadinessNotice(task)}
      ${renderList("参与", task.participants)}
      ${renderList("要求", task.constraints, "blue")}
      ${renderList("风险", task.risks, "red")}
      ${renderList("依赖", task.dependencies)}
      ${renderTaskConflicts(task.conflicts)}
      ${renderTaskFactHistory(task.field_items)}
      ${renderList("证据", task.evidence_message_ids, "blue")}
    </article>
  `).join("");
}

function renderTaskConflicts(conflicts) {
  if (!Array.isArray(conflicts) || !conflicts.length) return "";
  return `
    <div class="task-conflicts">
      <strong>未解决冲突</strong>
      ${conflicts.map((conflict) => `
        <div>
          <span>${escapeHtml(conflict.semantic_key || conflict.field || "unknown")}</span>
          <span>${escapeHtml((conflict.values || []).join(" / "))}</span>
        </div>
      `).join("")}
    </div>
  `;
}

function renderTaskFactHistory(fieldItems) {
  if (!Array.isArray(fieldItems)) return "";
  const historical = fieldItems.filter((item) => item.status && item.status !== "active");
  if (!historical.length) return "";
  return `
    <details class="task-fact-history">
      <summary>历史口径 (${historical.length})</summary>
      <div class="task-fact-history-list">
        ${historical.map((item) => `
          <div class="task-fact-history-item">
            <div class="item-meta">
              ${chip("status", formatFactStatus(item.status), item.status === "superseded" ? "amber" : "red")}
              ${chip("field", formatFactField(item.field), "blue")}
              ${item.semantic_key ? chip("semantic-key", item.semantic_key, "blue") : ""}
            </div>
            <strong>${escapeHtml(item.value || "空值")}</strong>
            <span>${escapeHtml(item.resolution_reason || item.reason || "保留为历史记录")}</span>
            ${item.resolved_by_message_id ? `<span>解决消息：${escapeHtml(item.resolved_by_message_id)}</span>` : ""}
          </div>
        `).join("")}
      </div>
    </details>
  `;
}

function formatFactStatus(status) {
  const labels = {
    active: "当前生效",
    proposed: "讨论中",
    superseded: "已覆盖",
    rejected: "已拒绝",
    withdrawn: "已撤回",
    historical: "历史版本"
  };
  return labels[status] || status || "未知";
}

function formatFactField(field) {
  const labels = {
    constraints: "要求",
    dependencies: "依赖",
    risks: "风险"
  };
  return labels[field] || field || "字段";
}

function renderDecisions(
  decisions,
  calls = [],
  goalTracks = [],
  actionPlans = [],
  goalDiagnoses = [],
) {
  const recent = [...decisions].slice(-30).reverse();
  const callsByMessage = new Map(calls.map((call) => [call.message_id, call]));
  const goalsById = new Map(goalTracks.map((goal) => [goal.id, goal]));
  const diagnosesById = new Map(goalDiagnoses.map((item) => [item.id, item]));
  const plansByMessage = new Map(
    actionPlans.map((plan) => [plan.message_id, plan]),
  );
  if (!recent.length) {
    els.decisionList.innerHTML = `<div class="empty">暂无决策</div>`;
    return;
  }
  els.decisionList.innerHTML = recent.map((decision) => {
    const linkedCall = callsByMessage.get(decision.message_id) || null;
    const actionPlan = plansByMessage.get(decision.message_id) || null;
    const displayedDecision = decisionWithActionPlan(decision, actionPlan);
    const modelAction = decision.model_action || decision.action || "silence";
    const effectiveAction = displayedDecision.effective_action
      || displayedDecision.action
      || "silence";
    const actionChanged = modelAction !== effectiveAction;
    return `
      <article class="decision">
        <div class="item-meta">
          ${chip("external", formatExternalAction(displayedDecision), externalActionColor(displayedDecision))}
          ${chip("policy", formatInternalPolicy(displayedDecision), internalPolicyColor(displayedDecision))}
          ${chip(decision.source, decision.used_mock ? "mock" : decision.source, "blue")}
          ${decision.routing?.route ? chip("route", decision.routing.route, "blue") : ""}
          ${displayedDecision.decision_override ? chip("override", displayedDecision.decision_override, "amber") : ""}
          ${actionChanged ? chip("模型原始", modelAction, "amber") : ""}
          ${actionChanged ? chip("系统有效", effectiveAction, "green") : ""}
          ${decision.agent_task_id ? chip("Agent Task", decision.agent_task_id, "green") : ""}
          ${chip("confidence", percent(displayedDecision.confidence), "green")}
        </div>
        ${actionChanged ? `<div class="decision-line"><span>动作链路</span><strong>${escapeHtml(`${formatGmActionTrace(modelAction)} → ${formatGmActionTrace(effectiveAction)}`)}</strong></div>` : ""}
        <div class="decision-line"><span>外部动作</span><strong>${escapeHtml(formatExternalAction(displayedDecision))}</strong></div>
        <div class="decision-line"><span>内部策略</span><strong>${escapeHtml(formatInternalPolicy(displayedDecision))}</strong></div>
        <div class="decision-line"><span>理由</span><div>${escapeHtml(displayedDecision.reason || "")}</div></div>
        ${renderReasonCodes(displayedDecision.reason_codes)}
        ${renderDecisionIntentContext(displayedDecision, linkedCall)}
        ${renderGoalActionContext(actionPlan, goalsById, diagnosesById)}
        ${displayedDecision.message_draft ? `<div class="muted">${escapeHtml(displayedDecision.message_draft)}</div>` : ""}
      </article>
    `;
  }).join("");
}

function decisionWithActionPlan(decision, actionPlan) {
  if (!actionPlan) return decision;
  const executions = actionPlan.effective_execution_commands
    || actionPlan.execution_commands
    || [];
  const interactions = actionPlan.effective_interaction_commands
    || actionPlan.interaction_commands
    || [];
  if (!executions.length && !interactions.length) return decision;
  const executionType = executions.at(-1)?.command_type;
  const interactionType = interactions.at(-1)?.interaction_type;
  const effectiveAction = executionType || interactionType || decision.effective_action;
  const messageDraft = [...interactions]
    .reverse()
    .find((interaction) => interaction?.content)?.content;
  const externalAction = executions.length
    ? (["cancel_execution", "suspend_execution"].includes(executionType)
      ? "none"
      : "dispatch_agent")
    : "group_message";
  const internalPolicy = executions.length
    ? (["cancel_execution", "suspend_execution"].includes(executionType)
      ? "observe"
      : ["revise_execution", "amend_execution"].includes(executionType)
        ? "update_execution"
        : "dispatch_agent")
    : {
      clarification: "clarify",
      confirmation_required: "await_confirmation",
      authorization_required: "await_confirmation",
      blocked: "remind",
      failed: "remind",
    }[interactionType] || "sync";
  return {
    ...decision,
    action: effectiveAction,
    effective_action: effectiveAction,
    external_action: externalAction,
    effective_external_action: externalAction,
    internal_policy: internalPolicy,
    effective_internal_policy: internalPolicy,
    should_speak: Boolean(interactions.length),
    message_draft: messageDraft || decision.message_draft,
    reason: decision.decision_override === "goal_action_plan_authoritative"
      ? decision.reason
      : `ActionPlan 已选择 ${effectiveAction}，以 Goal 动作为最终结果。`,
    reason_codes: decision.decision_override === "goal_action_plan_authoritative"
      ? decision.reason_codes
      : ["goal_action_plan", effectiveAction],
    decision_override: "goal_action_plan_authoritative",
    confidence: Math.max(Number(decision.confidence || 0), 0.99),
  };
}

function renderGoalActionContext(actionPlan, goalsById, diagnosesById = new Map()) {
  if (!actionPlan) return "";
  const executions = actionPlan.effective_execution_commands
    || actionPlan.execution_commands
    || [];
  const interactions = actionPlan.effective_interaction_commands
    || actionPlan.interaction_commands
    || [];
  const suppressed = actionPlan.suppressed_commands || [];
  const goals = (actionPlan.goal_ids || [])
    .map((goalId) => goalsById.get(goalId))
    .filter(Boolean);
  const goalText = goals.map((goal) => (
    `${goal.goal || goal.id} [${goal.semantic_kind || "unknown"} / `
    + `${goal.durability || "unknown"} / ${goal.status || "unknown"} / `
    + `revision ${goal.revision || 0} / task refs ${(goal.task_refs || []).length}]`
  )).join("；");
  const projectionWarning = goals.some((goal) => (
    ["durable_work", "task_update"].includes(goal.semantic_kind)
    && !(goal.task_refs || []).length
  ))
    ? "已识别持久任务，但尚未形成 Task/Candidate 投影；请查看下方诊断或等待安全重试。"
    : "";
  const executionText = executions.map((command) => {
    const executor = command.executor?.name || command.executor?.id;
    const supersedes = command.supersedes_command_ids
      || [command.payload?.supersedes_command_id].filter(Boolean);
    const lineage = supersedes.length
      ? `（替代 ${supersedes.join("、")}）`
      : "";
    return `${command.command_type || "execute"}${executor ? ` → ${executor}` : ""}${lineage}`;
  }).join("；");
  const interactionText = interactions.map((interaction) => (
    `${interaction.interaction_type || "interaction"}：${interaction.content || ""}`
  )).join("；");
  const diagnoses = (actionPlan.diagnosis_ids || [])
    .map((diagnosisId) => diagnosesById.get(diagnosisId))
    .filter(Boolean);
  const diagnosisText = diagnoses.map((diagnosis) => (
    `${diagnosis.stage || "unknown"} / ${diagnosis.code || "unknown"}：${diagnosis.summary || ""}`
  )).join("；");
  const missingText = diagnoses.flatMap((diagnosis) => (
    (diagnosis.missing_inputs || []).map((item) => item.description || item.type)
  )).filter(Boolean).join("、");
  const capabilityText = diagnoses.flatMap((diagnosis) => (
    diagnosis.required_capability_concepts || diagnosis.required_capabilities || []
  )).filter(Boolean).join("、");
  const candidateText = diagnoses.flatMap((diagnosis) => (
    (diagnosis.agent_matches || [])
      .filter((item) => (item.matched || []).length)
      .map((item) => `${item.name || item.agent_id}(${(item.matched || []).join("、")})`)
  )).join("；");
  const nextActionText = diagnoses.flatMap((diagnosis) => (
    (diagnosis.recommended_actions || []).map((item) => item.description || item.action)
  )).filter(Boolean).join("；");
  const mutationText = (actionPlan.goal_mutations || []).map((mutation) => (
    `${mutation.change_type || "change"} / ${mutation.materiality || "unknown"}`
    + `${(mutation.changed_fields || []).length ? `：${mutation.changed_fields.join("、")}` : ""}`
  )).join("；");
  return `
    <section class="decision-context goal-action-context">
      <div class="decision-line"><span>Goal</span><strong>${escapeHtml(goalText || "已记录")}</strong></div>
      <div class="decision-line"><span>ActionPlan</span><strong>${escapeHtml(actionPlan.id || "—")}</strong></div>
      ${projectionWarning ? `<div class="llm-fallback-warning">${escapeHtml(projectionWarning)}</div>` : ""}
      ${executionText ? `<div class="muted">执行：${escapeHtml(executionText)}</div>` : ""}
      ${mutationText ? `<div class="muted">Goal 修订：${escapeHtml(mutationText)}</div>` : ""}
      ${interactionText ? `<div class="muted">交互：${escapeHtml(interactionText)}</div>` : ""}
      ${diagnosisText ? `<div class="muted">诊断：${escapeHtml(diagnosisText)}</div>` : ""}
      ${missingText ? `<div class="muted">缺少输入：${escapeHtml(missingText)}</div>` : ""}
      ${capabilityText ? `<div class="muted">所需能力：${escapeHtml(capabilityText)}</div>` : ""}
      ${candidateText ? `<div class="muted">候选 Agent：${escapeHtml(candidateText)}</div>` : ""}
      ${nextActionText ? `<div class="muted">建议下一步：${escapeHtml(nextActionText)}</div>` : ""}
      ${suppressed.length ? `<div class="muted">批末已抑制 ${suppressed.length} 个过时动作</div>` : ""}
    </section>
  `;
}

function renderDecisionIntentContext(decision, linkedCall) {
  const source = {
    ...(linkedCall || {}),
    ...decision,
    task_changes: Array.isArray(decision.task_changes) ? decision.task_changes : linkedCall?.task_changes,
    task_effect_type: decision.task_effect_type || linkedCall?.task_effect_type,
    task_change_summary: decision.task_change_summary || linkedCall?.task_change_summary,
    task_modified: decision.task_modified ?? linkedCall?.task_modified,
    event_count: linkedCall?.event_count || 0
  };
  const changes = Array.isArray(source.task_changes) ? source.task_changes : [];
  const label = formatTaskEffectLabel(source);
  const summary = formatDisplayText(source.task_change_summary || inferTaskEffectSummary(source));
  const contextChips = renderDecisionContextChips(changes);
  const noContext = !changes.length && source.task_effect_type === undefined;
  if (noContext) {
    return `<section class="decision-context"><div class="decision-line"><span>内部影响</span><strong>未记录</strong></div></section>`;
  }
  return `
    <section class="decision-context">
      <div class="decision-line"><span>内部影响</span><strong>${escapeHtml(label)}</strong></div>
      ${summary ? `<div class="muted">${escapeHtml(summary)}</div>` : ""}
      ${contextChips ? `<div class="chips">${contextChips}</div>` : ""}
    </section>
  `;
}

function renderDecisionContextChips(changes) {
  const chips = [];
  for (const group of changes) {
    if (group.mode === "candidate") {
      chips.push(chip("track-op", group.candidate_updated ? "更新已有意图轨迹" : "新建意图轨迹", "amber"));
    }
    if (group.task_created) {
      chips.push(chip("task-op", "新建正式任务", "green"));
    } else if (group.task_modified) {
      chips.push(chip("task-op", "更新正式任务", "green"));
    }
    if (group.candidate_id) {
      chips.push(chip("意图轨迹", group.candidate_id, "amber"));
    }
    if (group.candidate_track_state) {
      chips.push(chip("轨迹状态", formatIntentTrackStatus(group.candidate_track_state), "amber"));
    }
    if (group.promotion_mode) {
      chips.push(chip("形成方式", group.promotion_mode === "automatic" ? "自动建立任务" : "人工确认", "green"));
    }
    if (Number(group.formation_score || 0) > 0) {
      chips.push(chip("形成度", `${Math.round(Number(group.formation_score))}/100`, Number(group.formation_score) >= 75 ? "green" : "amber"));
    }
    if (Number(group.match_score || 0) > 0) {
      chips.push(chip("匹配分", String(group.match_score), "blue"));
    }
    for (const reason of group.match_reasons || []) {
      chips.push(chip("匹配依据", formatMatchReason(reason), "blue"));
    }
    if (group.target_task_id) {
      chips.push(chip("关联任务", group.target_task_id, "green"));
    }
    if (group.task_id) {
      chips.push(chip("正式任务", group.task_id, "green"));
    }
    for (const id of group.resolved_candidate_ids || []) {
      chips.push(chip("并入轨迹", id, "green"));
    }
    if (group.task_title) {
      chips.push(chip("任务", group.task_title, "blue"));
    }
  }
  return chips.join("");
}

function renderCandidates(candidates) {
  const pending = [...candidates].slice(-30).reverse();
  if (!pending.length) {
    els.candidateList.innerHTML = `<div class="empty">暂无意图轨迹</div>`;
    return;
  }
  els.candidateList.innerHTML = pending.map((candidate) => `
    <article class="candidate">
      <div class="item-meta">
        ${chip("最新事件", candidate.last_event_type || candidate.event.event_type, "amber")}
        ${chip("revision", `r${candidate.revision || 1}`, "blue")}
        ${chip("state", formatIntentTrackStatus(candidate), intentTrackStatusColor(candidate))}
        ${chip("confidence", percent(candidate.event.confidence), "green")}
        ${chip("formation", `${Math.round(Number(candidate.formation_score || 0))}/100`, formationColor(candidate))}
        ${chip("规格完整度", readinessLabel(candidate), readinessColor(candidate))}
        ${chip("建议", candidate.suggestion_ready ? "可建议" : "暂不建议", candidate.suggestion_ready ? "green" : "amber")}
        ${chip("派发", candidate.dispatch_ready ? "可派发" : "不可派发", candidate.dispatch_ready ? "green" : "amber")}
      </div>
      <strong>${escapeHtml(candidate.event.task_description?.title || candidate.event.task_title || "未命名任务")}</strong>
      <div class="chips">
        ${chip("operation", candidate.event.operation || "propose_update", "amber")}
        ${chip("link", formatEventLink(candidate.event), "blue")}
      </div>
      ${renderIntentTrackNotice(candidate)}
      ${renderFormationNotice(candidate)}
      <div class="candidate-reason">${escapeHtml(formatIntentTrackReason(candidate.reason))}</div>
      ${renderReasonCodes(candidate.reason_codes || candidate.event.reason_codes)}
      ${candidate.target_task_id || candidate.merged_task_id ? renderList("关联任务", [candidate.target_task_id || candidate.merged_task_id], "green") : ""}
      ${renderList("影响字段", candidate.proposedFields, "amber")}
      ${renderList("证据消息", candidate.event.evidence_message_ids, "blue")}
      ${renderCandidateActions(candidate)}
    </article>
  `).join("");
}

function renderCandidateActions(candidate = {}) {
  if (!isPendingIntentTrack(candidate)) return "";
  return `
    <div class="candidate-actions">
      <button type="button" data-candidate-action="confirm" data-candidate-id="${escapeHtml(candidate.id)}">确认合入</button>
      <button type="button" class="secondary danger" data-candidate-action="reject" data-candidate-id="${escapeHtml(candidate.id)}">拒绝</button>
    </div>
  `;
}

function renderLlmCalls(calls, actionPlans = []) {
  const totalTokens = calls.reduce((sum, call) => sum + Number(call.total_tokens || call.usage?.total_tokens || 0), 0);
  const totalInputTokens = calls.reduce((sum, call) => sum + Number(call.input_tokens || call.usage?.input_tokens || 0), 0);
  const totalCacheRead = calls.reduce((sum, call) => sum + normalizedCacheUsage(call).read, 0);
  const cacheHitPercent = totalInputTokens > 0
    ? Math.round(totalCacheRead * 1000 / totalInputTokens) / 10
    : 0;
  const latencies = calls.map((call) => Number(call.latency_ms || 0)).filter((value) => value > 0);
  const avgLatency = latencies.length
    ? Math.round(latencies.reduce((sum, value) => sum + value, 0) / latencies.length)
    : 0;
  els.llmSummary.textContent = `${calls.length} 次 / ${totalTokens} tokens / cache ${cacheHitPercent}% / avg ${avgLatency}ms`;

  const recent = [...calls].slice(-30).reverse();
  if (!recent.length) {
    els.llmCallList.innerHTML = `<div class="empty">暂无 LLM 调用</div>`;
    return;
  }

  const plansByMessage = new Map(
    actionPlans.map((plan) => [plan.message_id, plan]),
  );
  els.llmCallList.innerHTML = recent.map((call) => {
    const usage = call.usage || {};
    const cache = normalizedCacheUsage(call);
    const intentDecision = call.intent_result?.gm_agent_decision || {};
    const rawGmReason = call.gm_reason || intentDecision.reason || "";
    const rawGmAction = call.gm_action || intentDecision.action || "silence";
    const displayedCall = decisionWithActionPlan({
      ...call,
      action: rawGmAction,
      effective_action: call.effective_action || rawGmAction,
      external_action: call.external_action || intentDecision.external_action,
      internal_policy: call.internal_policy || intentDecision.internal_policy,
      should_speak: call.should_speak ?? intentDecision.should_speak,
      reason: rawGmReason,
      reason_codes: call.gm_reason_codes || intentDecision.reason_codes || [],
      message_draft: call.message_draft || intentDecision.message_draft,
      confidence: call.confidence ?? intentDecision.confidence,
    }, plansByMessage.get(call.message_id));
    const gmReason = displayedCall.reason || "";
    const gmAction = displayedCall.action || rawGmAction;
    const modelAction = call.model_action || rawGmAction;
    const effectiveAction = displayedCall.effective_action || gmAction;
    const actionChanged = modelAction !== effectiveAction;
    const gmDecision = {
      action: gmAction,
      external_action: displayedCall.external_action,
      internal_policy: displayedCall.internal_policy,
      should_speak: displayedCall.should_speak
    };
    const resultJson = JSON.stringify(call.intent_result || {}, null, 2);
    const eventOperations = call.event_operations || (call.intent_result?.task_events || []).map((event) => event.operation);
    const eventLinks = call.event_links || (call.intent_result?.task_events || []).map((event) => ({ link_type: event.link_type, link_id: event.link_id }));
    const contextLinks = call.intent_result?.context_links || [];
    const projectionGuard = call.task_projection_guard || {};
    const projectionWarning = projectionGuard.missing
      ? "轻量语义已识别持久任务，但 TaskIntent 没有返回任务事件；需求已保留并进入待重试状态。"
      : "";
    const fallbackWarning = call.call_failed
      ? formatLlmFailure(call)
      : call.used_mock && call.fallback_from
        ? `真实 ${call.fallback_from} 调用失败，已降级为 Mock。${call.error || ""}`
        : "";
    return `
      <article class="llm-call ${fallbackWarning ? "llm-call-fallback" : ""}">
        <div class="item-meta">
          ${chip("provider", call.used_mock ? "mock" : call.provider, call.used_mock ? "amber" : "blue")}
          ${chip("model", call.model || "unknown", "blue")}
          ${chip("latency", `${call.latency_ms || 0}ms`, "green")}
          ${chip("tokens", `${usage.total_tokens || call.total_tokens || 0} tokens`, "amber")}
          ${chip("events", `${call.event_count || 0} events`, "green")}
          ${call.routing?.route ? chip("route", call.routing.route, "blue") : ""}
          ${call.routing_escalated ? chip("route-upgrade", "语义升级", "green") : ""}
          ${Number(call.attempt_count || 1) > 1 ? chip("attempts", `${call.attempt_count} 次`, "amber") : ""}
          ${call.failure_category ? chip("failure", formatLlmFailureCategory(call.failure_category), "amber") : ""}
          ${(call.schema_repairs || []).length ? chip("repairs", `${call.schema_repairs.length}`, "amber") : ""}
          ${displayedCall.decision_override ? chip("override", displayedCall.decision_override, "amber") : ""}
          ${actionChanged ? chip("模型原始", modelAction, "amber") : ""}
          ${actionChanged ? chip("系统有效", effectiveAction, "green") : ""}
          ${call.agent_task_id ? chip("Agent Task", call.agent_task_id, "green") : ""}
          ${chip("task", formatTaskEffectLabel(call), call.task_modified ? "green" : call.task_effect_type === "candidate" ? "amber" : "blue")}
        </div>
        ${fallbackWarning ? `<div class="llm-fallback-warning">${escapeHtml(fallbackWarning)}</div>` : ""}
        ${projectionWarning ? `<div class="llm-fallback-warning">${escapeHtml(projectionWarning)}</div>` : ""}
        <div class="message-text">${escapeHtml(call.author || "")}: ${escapeHtml(call.text || "")}</div>
        <div class="chips">
          ${chip("input", `in ${usage.input_tokens || call.input_tokens || 0}`, "blue")}
          ${chip("output", `out ${usage.output_tokens || call.output_tokens || 0}`, "blue")}
          ${cache.read > 0 ? chip("cache", `hit ${cache.read} (${cache.percent}%)`, "green") : chip("cache", "hit 0", "amber")}
          ${cache.write > 0 ? chip("cache-write", `write ${cache.write}`, "amber") : ""}
          ${cache.miss > 0 ? chip("cache-miss", `miss ${cache.miss}`, "blue") : ""}
          ${chip("operations", eventOperations.length ? eventOperations.join(" / ") : "none", "amber")}
          ${eventLinks.map((link) => chip("link", formatEventLink(link), "blue")).join("")}
          ${contextLinks.map((link) => chip("关联", `${link.task_title} · ${link.relation}`, "blue")).join("")}
          ${chip("external", formatExternalAction(gmDecision), externalActionColor(gmDecision))}
          ${chip("policy", formatInternalPolicy(gmDecision), internalPolicyColor(gmDecision))}
        </div>
        ${actionChanged ? `<div class="decision-line"><span>动作链路</span><strong>${escapeHtml(`${formatGmActionTrace(modelAction)} → ${formatGmActionTrace(effectiveAction)}`)}</strong></div>` : ""}
        <div class="decision-line"><span>外部动作</span><strong>${escapeHtml(formatExternalAction(gmDecision))}</strong></div>
        <div class="decision-line"><span>内部策略</span><strong>${escapeHtml(formatInternalPolicy(gmDecision))}</strong></div>
        <div class="decision-line"><span>决策理由</span><div>${escapeHtml(gmReason)}</div></div>
        ${renderReasonCodes(displayedCall.reason_codes)}
        ${displayedCall.message_draft ? `<div class="muted">${escapeHtml(displayedCall.message_draft)}</div>` : ""}
        ${renderTaskEffect(call)}
        ${Array.isArray(call.attempts) && call.attempts.length ? `
          <details>
            <summary>查看调用尝试</summary>
            <pre>${escapeHtml(JSON.stringify(call.attempts, null, 2))}</pre>
          </details>
        ` : ""}
        <details>
          <summary>查看结构化返回</summary>
          <pre>${escapeHtml(resultJson)}</pre>
        </details>
      </article>
    `;
  }).join("");
}

function normalizedCacheUsage(call = {}) {
  const usage = call.usage || {};
  const raw = usage.raw || {};
  const attempts = Array.isArray(raw.attempts) ? raw.attempts : [raw];
  const rawRead = attempts.reduce((sum, item) => {
    const details = item?.input_tokens_details || item?.prompt_tokens_details || {};
    return sum + Number(
      item?.prompt_cache_hit_tokens
      ?? details.cached_tokens
      ?? item?.cached_tokens
      ?? item?.cache_read_input_tokens
      ?? 0
    );
  }, 0);
  const rawWrite = attempts.reduce((sum, item) => {
    const details = item?.input_tokens_details || item?.prompt_tokens_details || {};
    return sum + Number(
      details.cache_write_tokens
      ?? details.cache_creation_input_tokens
      ?? item?.cache_write_tokens
      ?? item?.cache_creation_input_tokens
      ?? 0
    );
  }, 0);
  const rawMiss = attempts.reduce((sum, item) => (
    sum + Number(item?.prompt_cache_miss_tokens ?? item?.cache_miss_tokens ?? 0)
  ), 0);
  const input = Number(usage.input_tokens || call.input_tokens || 0);
  const read = Number(usage.cache_read_tokens ?? call.cache_read_tokens ?? rawRead ?? 0);
  const write = Number(usage.cache_write_tokens ?? call.cache_write_tokens ?? rawWrite ?? 0);
  const explicitMiss = Number(usage.cache_miss_tokens ?? call.cache_miss_tokens ?? rawMiss ?? 0);
  const miss = explicitMiss || Math.max(0, input - read);
  const percent = input > 0 ? Math.round(read * 1000 / input) / 10 : 0;
  return { input, read, write, miss, percent };
}

function formatLlmFailure(call) {
  const provider = call.fallback_from || call.provider || "LLM";
  const attempts = Number(call.attempt_count || 1);
  const attemptText = attempts > 1 ? `已尝试 ${attempts} 次，` : "";
  if (["invalid_json_arguments", "schema_validation_error"].includes(call.failure_category)) {
    return `${provider} 已返回响应，但结构化输出无法安全解析；${attemptText}已跳过状态更新。${call.error || ""}`;
  }
  return `${provider} API 调用失败；${attemptText}已安全跳过状态更新。${call.error || ""}`;
}

function formatLlmFailureCategory(category) {
  return {
    invalid_json_arguments: "JSON 解析失败",
    schema_validation_error: "Schema 校验失败",
    provider_api_error: "API 请求失败"
  }[category] || category;
}

function renderTaskEffect(call) {
  const changes = Array.isArray(call.task_changes) ? call.task_changes : [];
  const summary = formatDisplayText(call.task_change_summary || inferTaskEffectSummary(call));
  if (!changes.length) {
    return `
      <section class="task-effect">
        <div class="decision-line"><span>内部影响</span><strong>${escapeHtml(formatTaskEffectLabel(call))}</strong></div>
        <div class="muted">${escapeHtml(summary)}</div>
      </section>
    `;
  }

  return `
    <section class="task-effect">
      <div class="decision-line"><span>内部影响</span><strong>${escapeHtml(formatTaskEffectLabel(call))}</strong></div>
      <div class="muted">${escapeHtml(summary)}</div>
      <div class="task-change-list">
        ${changes.map(renderTaskChangeGroup).join("")}
      </div>
    </section>
  `;
}

function renderTaskChangeGroup(group) {
  const fieldChanges = Array.isArray(group.changes) ? group.changes : [];
  return `
    <article class="task-change-group">
      <div class="chips">
        ${chip("mode", formatMergeMode(group.mode, group), group.task_modified ? "green" : group.mode === "candidate" ? "amber" : "blue")}
        ${group.task_created ? chip("created", "新任务", "green") : ""}
        ${group.task_id ? chip("正式任务", group.task_id, "green") : ""}
        ${group.candidate_updated ? chip("track", "续写已有轨迹", "amber") : ""}
        ${group.promotion_trigger ? chip("成立依据", formatPromotionTrigger(group.promotion_trigger), "green") : ""}
        ${group.candidate_track_state ? chip("轨迹状态", formatIntentTrackStatus(group.candidate_track_state), "amber") : ""}
        ${group.candidate_lifecycle_transition === "mark_ignored" ? chip("生命周期", "已关闭", "amber") : ""}
        ${Array.isArray(group.resolved_candidate_ids) && group.resolved_candidate_ids.length ? chip("merged", `并入 ${group.resolved_candidate_ids.length} 条变更`, "green") : ""}
        ${group.task_title ? chip("task", group.task_title, "blue") : ""}
        ${group.candidate_id ? chip("change", group.candidate_id, "amber") : ""}
        ${Number(group.match_score || 0) > 0 ? chip("match", `匹配 ${group.match_score}`, "blue") : ""}
        ${group.confidence !== undefined && group.confidence !== null ? chip("confidence", percent(group.confidence), "green") : ""}
        ${group.operation ? chip("operation", group.operation, "amber") : ""}
        ${group.link_type ? chip("link", formatEventLink(group), "blue") : ""}
      </div>
      ${renderReasonCodes(group.reason_codes)}
      ${Array.isArray(group.match_reasons) && group.match_reasons.length ? `<div class="muted">匹配依据：${escapeHtml(group.match_reasons.map(formatMatchReason).join("、"))}</div>` : ""}
      ${group.reason ? `<div class="muted">${escapeHtml(group.reason)}</div>` : ""}
      ${fieldChanges.length ? `
        <div class="field-change-list">
          ${fieldChanges.map(renderFieldChange).join("")}
        </div>
      ` : `<div class="muted">没有可展示的字段变化。</div>`}
    </article>
  `;
}

function renderFieldChange(change) {
  const label = change.label || change.field || "字段";
  const body = formatFieldChangeBody(change);
  const resolution = change.change_type === "fact_resolution"
    ? `<div class="muted">${escapeHtml([change.semantic_key, change.resolution_reason].filter(Boolean).join(" · "))}</div>`
    : "";
  return `
    <div class="field-change">
      <span>${escapeHtml(label)}</span>
      <div>${escapeHtml(body)}${resolution}</div>
    </div>
  `;
}

function formatFieldChangeBody(change) {
  const added = Array.isArray(change.added) ? change.added.filter(Boolean) : [];
  const removed = Array.isArray(change.removed) ? change.removed.filter(Boolean) : [];
  if (added.length || removed.length) {
    const parts = [];
    if (added.length) parts.push(`新增：${added.join("；")}`);
    if (removed.length) parts.push(`移除：${removed.join("；")}`);
    return parts.join("；");
  }
  return `${formatChangeValue(change.before)} → ${formatChangeValue(change.after)}`;
}

function formatChangeValue(value) {
  if (value === null || value === undefined || value === "") return "未设置";
  if (Array.isArray(value)) return value.length ? value.join("；") : "空";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function formatTaskEffectLabel(call) {
  if (call.task_modified) return "已修改正式任务";
  if (call.task_effect_type === "committed") return "已写入正式任务";
  if (call.task_effect_type === "candidate") return formatIntentTrackEffect(call);
  if (call.task_effect_type === "no_task_event") return "无任务事件";
  if (call.task_effect_type === "ignored") return "未写入任务";
  return "未修改任务";
}

function inferTaskEffectSummary(call) {
  if (call.task_modified) return "本次调用更新了正式任务状态。";
  if (call.event_count > 0) return "本次调用抽取了任务事件，但没有更新正式任务。";
  return "本次调用没有抽取任务事件。";
}

function formatMergeMode(mode, group = {}) {
  if (mode === "candidate") return formatIntentTrackEffect(group);
  const labels = {
    committed: "已写入",
    ignored: "忽略",
    manual: "人工处理"
  };
  return labels[mode] || mode || "unknown";
}

function formatPromotionTrigger(trigger) {
  return {
    agent_suggestion: "Agent 建议触发任务成立",
    explicit_task_confirmation: "明确确认任务成立"
  }[trigger] || trigger;
}

function formatIntentTrackEffect(source = {}) {
  const changes = Array.isArray(source.task_changes) ? source.task_changes : [];
  const candidateGroups = changes.filter((item) => item.mode === "candidate");
  const candidateUpdated = Boolean(source.candidate_updated)
    || candidateGroups.some((item) => item.candidate_updated);
  return candidateUpdated ? "更新意图轨迹" : "新建意图轨迹";
}

function getGmAction(source = {}) {
  if (typeof source === "string") return source || "silence";
  return source.action || source.gm_action || source.intent_result?.gm_agent_decision?.action || "silence";
}

function formatExternalAction(source = {}) {
  if (source.external_action) {
    return formatExternalActionValue(source.external_action);
  }
  const action = getGmAction(source);
  const labels = {
    silence: "不发言",
    hold: "不发言",
    update_task: "不发言",
    ask_clarification: "群内追问",
    group_sync: "群内同步",
    private_confirm: "私聊确认",
    risk_reminder: "群内风险提醒",
    escalate: "升级处理",
    create_agent_task: "派发 Agent 任务",
    suggest_agent_task: "建议 Agent 执行"
  };
  return labels[action] || action || "不发言";
}

function formatExternalActionValue(value) {
  const labels = {
    none: "不发言",
    group_message: "群内发言",
    private_message: "私聊",
    dispatch_agent: "派发 Agent 任务",
    suggest_agent: "建议 Agent 执行",
    escalate: "升级处理"
  };
  return labels[value] || value || "不发言";
}

function formatInternalPolicy(source = {}) {
  if (source.internal_policy) {
    return formatInternalPolicyValue(source.internal_policy);
  }
  const action = getGmAction(source);
  const labels = {
    silence: "静默处理",
    hold: "暂存观察",
    update_task: "静默更新任务",
    ask_clarification: "主动澄清",
    group_sync: "同步共识",
    private_confirm: "定向确认",
    risk_reminder: "风险提示",
    escalate: "升级处理",
    create_agent_task: "直接派发",
    suggest_agent_task: "人类确认后派发"
  };
  return labels[action] || action || "静默处理";
}

function formatInternalPolicyValue(value) {
  const labels = {
    ignore: "静默处理",
    observe: "暂存观察",
    await_confirmation: "等待确认",
    commit: "写入状态",
    clarify: "主动澄清",
    sync: "同步共识",
    remind: "风险/提醒",
    escalate: "升级处理",
    dispatch_agent: "直接派发",
    suggest_agent: "人类确认后派发"
  };
  return labels[value] || value || "静默处理";
}

function externalActionColor(source = {}) {
  if (source.external_action) {
    if (source.external_action === "none") return "blue";
    if (["dispatch_agent", "suggest_agent"].includes(source.external_action)) return "green";
    return "amber";
  }
  const action = getGmAction(source);
  if (["silence", "hold", "update_task"].includes(action)) return "blue";
  if (["create_agent_task", "suggest_agent_task"].includes(action)) return "green";
  return "amber";
}

function internalPolicyColor(source = {}) {
  if (source.internal_policy) {
    if (source.internal_policy === "observe" || source.internal_policy === "await_confirmation") return "amber";
    if (["dispatch_agent", "suggest_agent", "commit"].includes(source.internal_policy)) return "green";
    return "blue";
  }
  const action = getGmAction(source);
  if (action === "hold") return "amber";
  if (["create_agent_task", "suggest_agent_task"].includes(action)) return "green";
  return "blue";
}

function getIntentTrackState(candidate = {}) {
  const explicit = candidate.track_state || candidate.trackState;
  if (explicit) return explicit;
  if (candidate.status === "merged") return "merged_into_task";
  if (candidate.status === "pending" && candidate.reopened_at) return "reopened_task_change";
  if (candidate.status === "pending" && (candidate.target_task_id || candidate.merged_task_id)) return "pending_task_change";
  if (candidate.status === "pending") return "pending_new_intent";
  return candidate.status || "unknown";
}

function isPendingIntentTrack(candidate = {}) {
  return ["pending_new_intent", "ready_to_promote", "awaiting_task_confirmation", "pending_task_change", "reopened_task_change", "pending"].includes(getIntentTrackState(candidate));
}

function formatIntentTrackStatus(candidate = {}) {
  const state = typeof candidate === "string" ? candidate : getIntentTrackState(candidate);
  const labels = {
    pending_new_intent: "新意图待确认",
    ready_to_promote: "已具备任务形成条件",
    awaiting_task_confirmation: "任务形成待确认",
    pending_task_change: "任务补丁待确认",
    reopened_task_change: "已重开待合入",
    merged_into_task: "已并入任务",
    pending: "待确认变更",
    merged: "已并入任务",
    ignored: "已忽略"
  };
  return labels[state] || state || "未知状态";
}

function intentTrackStatusColor(candidate = {}) {
  const state = getIntentTrackState(candidate);
  if (state === "merged_into_task" || state === "merged") return "green";
  if (state === "ready_to_promote") return "green";
  if (state === "reopened_task_change" || state === "pending_task_change") return "amber";
  return "blue";
}

function renderIntentTrackNotice(candidate = {}) {
  const state = getIntentTrackState(candidate);
  const targetTask = candidate.target_task_id || candidate.merged_task_id;
  const notices = {
    pending_new_intent: "这是一条尚未合入正式任务的新意图轨迹。",
    ready_to_promote: "这条轨迹已经达到任务形成门槛，可建立正式任务；是否自动建立取决于当前形成策略和权限。",
    awaiting_task_confirmation: "这条轨迹的信息已经较完整，但权限、明确确认或冲突条件仍要求人工确认。",
    pending_task_change: "这是关联正式任务的待确认补充，确认前不会写入任务状态。",
    reopened_task_change: "这条轨迹曾经已并入任务，现在被新对话重新打开；本次补充尚未写入正式任务，等待确认后合入。",
    merged_into_task: "当前轨迹内容已写入正式任务。",
    ignored: "这条轨迹已被人工拒绝，不会写入正式任务。"
  };
  const notice = notices[state];
  if (!notice) return "";
  return `
    <div class="track-note ${state === "reopened_task_change" ? "attention" : ""}">
      ${escapeHtml(notice)}
      ${targetTask && state !== "pending_new_intent" ? `<span>关联：${escapeHtml(targetTask)}</span>` : ""}
    </div>
  `;
}

function renderFormationNotice(candidate = {}) {
  const score = Number(candidate.formation_score || 0);
  const summary = candidate.formation_summary || "";
  const blockers = Array.isArray(candidate.promotion_blockers) ? candidate.promotion_blockers : [];
  if (!summary && !score) return "";
  return `
    <div class="track-note ${score >= 75 && !blockers.length ? "" : "attention"}">
      ${escapeHtml(summary || `任务形成度 ${Math.round(score)}/100`)}
      <span>权限：${candidate.authority_verified ? "已验证" : "待确认"} · 形成信号：${escapeHtml(formatFormationSignal(candidate.formation_signal))}</span>
      ${blockers.length ? `<span>阻塞：${escapeHtml(blockers.map(formatPromotionBlocker).join("、"))}</span>` : ""}
    </div>
  `;
}

function formationColor(candidate = {}) {
  const score = Number(candidate.formation_score || 0);
  if (score >= 75) return "green";
  if (score >= 50) return "amber";
  return "red";
}

function formatFormationSignal(signal) {
  const labels = {
    none: "无",
    task_proposed: "提出任务",
    task_confirmed: "确认任务成立",
    task_rejected: "拒绝任务成立"
  };
  return labels[signal] || signal || "无";
}

function formatPromotionBlocker(blocker) {
  const labels = {
    existing_task_change: "已有任务补丁",
    missing_task_confirmation: "缺少成立确认",
    authority_not_verified: "权限未验证",
    non_exact_track_link: "未精确关联轨迹",
    formation_score_below_threshold: "形成度不足",
    confidence_below_threshold: "置信度不足",
    unresolved_conflicts: "存在未解决冲突",
    proposal_only: "仍是提议",
    task_rejected: "任务已拒绝"
  };
  return labels[blocker] || blocker;
}

function formatFormationPolicy(policy) {
  const labels = { manual: "人工", assisted: "辅助", auto_authorized: "授权自动" };
  return labels[policy] || policy || "辅助";
}

function readinessLabel(item = {}) {
  const score = Number(item.readiness_score ?? item.readinessScore ?? 0);
  return `${Math.round(score)}/100`;
}

function readinessColor(item = {}) {
  const score = Number(item.readiness_score ?? item.readinessScore ?? 0);
  if (score >= 75) return "green";
  if (score >= 50) return "amber";
  return "red";
}

function renderReadinessNotice(item = {}) {
  const missing = Array.isArray(item.missing_fields) ? item.missing_fields : [];
  const summary = item.readiness_summary || "";
  if (!summary && !missing.length) return "";
  const dispatchNotice = item.status === "planning_blocked"
    ? "规划受阻，需先补齐能力或输入"
    : item.planning_ready || item.status === "ready_to_plan"
      ? "等待生成并校验执行图"
      : item.dispatch_ready
        ? "可以派发"
        : "仍需确认";
  return `
    <div class="track-note ${Number(item.readiness_score || 0) >= 75 ? "" : "attention"}">
      ${escapeHtml(summary || `规格完整度 ${readinessLabel(item)}`)}
      <span>建议：${item.suggestion_ready ? "可生成执行建议" : "暂不建议"} · 派发：${dispatchNotice}</span>
      ${missing.length ? `<span>缺失：${escapeHtml(missing.map(formatMissingField).join("、"))}</span>` : ""}
    </div>
  `;
}

function formatMissingField(field) {
  const labels = {
    objective: "目标/标题",
    owner: "执行者",
    deadline: "截止时间",
    acceptance_criteria: "验收标准/约束",
    scope: "范围/交付物",
    evidence: "证据消息",
    risk_review: "风险/依赖确认",
    active_status: "任务状态"
  };
  return labels[field] || field;
}

function formatMatchReason(reason) {
  const labels = {
    task_ref_id: "引用ID",
    link_id: "显式关联ID",
    same_title: "标题一致",
    related_title: "标题相关",
    title_token_overlap: "标题词重合",
    shared_evidence: "证据重合",
    references_candidate_message: "引用轨迹消息",
    participant_overlap: "参与人重合",
    same_owner: "执行者一致",
    same_deadline: "截止一致",
    target_task_ref: "关联任务命中",
    merged_task_ref: "已并入任务命中",
    merged_requires_ref: "已并入轨迹需显式引用",
    new_intent_track: "新建轨迹"
  };
  return labels[reason] || reason;
}

function formatIntentTrackReason(reason) {
  const labels = {
    "state delta requires confirmation": "模型判断这次状态增量需要人类确认。",
    "sensitive task field is held for confirmation": "涉及负责人、截止时间、范围等敏感字段，先作为待确认变更保留。",
    "operation is not commit_update": "模型给出的是提议更新，暂不直接写入正式任务。"
  };
  if (!reason) return "";
  if (labels[reason]) return labels[reason];
  if (reason.startsWith("confidence ") && reason.includes(" is below commit threshold")) {
    return "模型置信度未达到写入阈值，先作为待确认变更保留。";
  }
  return reason;
}

function formatEventLink(event = {}) {
  const type = event.link_type || "new_intent";
  const labels = {
    new_intent: "新意图",
    candidate: "候选轨迹",
    task: "正式任务"
  };
  return `${labels[type] || type}${event.link_id ? ` · ${event.link_id}` : ""}`;
}

function renderReasonCodes(codes) {
  if (!Array.isArray(codes) || !codes.length) return "";
  return `<div class="chips reason-codes">${codes.map((code) => chip("reason", formatReasonCode(code), "blue")).join("")}</div>`;
}

function formatReasonCode(code) {
  const labels = {
    explicit_task_request: "明确任务请求",
    explicit_deliverable: "明确交付物",
    explicit_owner: "明确负责人",
    explicit_deadline: "明确截止时间",
    explicit_constraint: "明确约束",
    explicit_risk: "明确风险",
    explicit_decision: "明确决策",
    explicit_cancellation: "明确取消",
    existing_candidate_match: "命中候选轨迹",
    existing_task_match: "命中正式任务",
    single_target_match: "唯一归属",
    proposal_only: "仅为提议",
    authorized_decision: "有权决策",
    unauthorized_sensitive_change: "无权敏感变更",
    competing_values: "存在竞争值",
    requires_human_confirmation: "需要人工确认",
    missing_required_fields: "缺少关键字段",
    insufficient_evidence: "证据不足",
    duplicate_or_no_change: "重复或无变化",
    acknowledgement_only: "仅确认收到",
    risk_or_blocker: "风险或阻塞",
    consensus_reached: "共识已收敛",
    agent_handoff_requested: "请求 Agent 执行",
    agent_task_runnable: "Agent 任务可执行",
    collaboration_value: "具备协作价值",
    recent_intervention_exists: "近期已介入",
    prefilter_only: "仅预过滤命中",
    context_reference: "上下文引用",
    downstream_dependency_impact: "影响下游依赖",
    explicit_task_formation: "明确形成任务",
    explicit_task_confirmation: "明确确认任务",
    self_commitment: "本人承诺执行"
  };
  return labels[code] || code;
}

function formatDisplayText(text) {
  if (!text) return "";
  return String(text)
    .replaceAll("新增候选变更", "新建意图轨迹")
    .replaceAll("新增待确认变更", "新建意图轨迹")
    .replaceAll("更新已有候选变更", "更新意图轨迹")
    .replaceAll("更新已有待确认变更", "更新意图轨迹")
    .replaceAll("更新已有候选", "更新意图轨迹")
    .replaceAll("候选变更", "待确认变更")
    .replaceAll("个候选", "条变更")
    .replaceAll("候选", "意图轨迹");
}

function renderList(label, values, color = "") {
  if (!Array.isArray(values) || !values.length) return "";
  return `
    <div class="chips">
      <span class="muted">${escapeHtml(label)}</span>
      ${values.map((value) => chip(label, value, color)).join("")}
    </div>
  `;
}

function updateRuntime(decisions, modelConfig = state.modelConfig) {
  const selectedModel = modelConfig?.current_model_name
    || modelConfig?.currentModelName
    || modelConfig?.current_model
    || modelConfig?.currentModel
    || "";
  const latest = [...decisions].reverse().find((item) => item.model || item.source);
  if (!latest) {
    els.runtimeLine.textContent = selectedModel ? `Intent monitor / ${selectedModel}` : "Intent monitor";
    return;
  }
  const mode = latest.used_mock ? "mock" : latest.source;
  els.runtimeLine.textContent = `${mode}${latest.model ? ` / ${latest.model}` : ""}${selectedModel && selectedModel !== latest.model ? ` · 当前 ${selectedModel}` : ""}`;
}

async function loadPresetCatalog() {
  const data = await fetchJson(`/api/presets?source=${encodeURIComponent(state.scenarioSource)}`);
  state.presets = data.presets || [];
  state.selectedPresetId = state.presets[0]?.id || "";
  els.presetSelect.innerHTML = state.presets.map((preset) => `
    <option value="${escapeHtml(preset.id)}">${escapeHtml(formatScenarioOption(preset))}</option>
  `).join("");
  renderScenarioSourceToggle();
  if (state.selectedPresetId) {
    els.presetSelect.value = state.selectedPresetId;
    stageSelectedPreset();
  } else {
    state.scenarioEvaluation = null;
    state.evaluationScore = null;
    renderEvaluationPanel();
  }
}

async function loadSelectedPresetMessages() {
  const presetId = getSelectedPresetId();
  if (!presetId) return;
  const query = new URLSearchParams({
    presetId,
    source: state.scenarioSource
  });
  const data = await fetchJson(`/api/preset-messages?${query.toString()}`);
  const contextResult = await postJson(scopedUrl("/api/scenario-context"), {
    groupMembers: data.group_members || [],
    reset: true
  });
  clearExecutionGraph();
  state.selectedPresetId = presetId;
  state.loadedPresetId = presetId;
  state.loadedPresetSource = state.scenarioSource;
  state.loadedPresetGroupKey = state.activeGroupKey;
  state.presetMessages = data.messages || [];
  state.presetGroupMembers = contextResult.groupMembers || data.group_members || [];
  state.activeMembers = state.presetGroupMembers.map(normalizeMember);
  state.presetIndex = state.presetMessages.length ? 0 : -1;
  state.presetCompleted = false;
  state.scenarioEvaluation = data.evaluation || null;
  state.evaluationScore = state.scenarioSource === "golden"
    ? await fetchJson(scopedUrl(`/api/evaluation?presetId=${encodeURIComponent(presetId)}`))
    : null;
  state.evaluationRuntime = null;
  state.lastLoadedScenarioSource = state.scenarioSource;
  loadCurrentPresetMessage(data.preset);
  updateInteractionLocks();
  renderEvaluationPanel();
}

function stageSelectedPreset() {
  const selectedPreset = state.presets.find((item) => item.id === getSelectedPresetId());
  state.loadedPresetId = "";
  state.loadedPresetSource = "";
  state.loadedPresetGroupKey = "";
  state.presetMessages = [];
  state.presetGroupMembers = [];
  state.presetIndex = -1;
  state.presetCompleted = false;
  state.scenarioEvaluation = null;
  state.evaluationScore = null;
  state.evaluationRuntime = null;
  setComposerText("");
  clearExecutionGraph();
  els.presetProgress.textContent = "未加载";
  els.presetCurrent.textContent = selectedPreset
    ? `已选择“${selectedPreset.title}”，点击“加载预设”或“自动跑完”后将清空当前运行状态并载入对应群成员。`
    : "当前没有可用预设。";
  updateInteractionLocks();
  renderEvaluationPanel();
}

function getSelectedPresetId() {
  return els.presetSelect.value || state.selectedPresetId || state.presets[0]?.id || "";
}

function loadCurrentPresetMessage(preset = null) {
  const current = state.presetMessages[state.presetIndex];
  const selectedPreset = preset || state.presets.find((item) => item.id === getSelectedPresetId());
  if (!current) {
    els.presetProgress.textContent = "未加载";
    els.presetCurrent.textContent = "加载后会把当前句子填入左侧输入框，你可以逐句发送并识别。";
    return;
  }
  els.authorInput.value = current.author || "anonymous";
  selectMemberForAuthor(current.author || "anonymous");
  setComposerText(current.text || "", current.mentions || []);
  els.presetProgress.textContent = `${state.presetIndex + 1}/${state.presetMessages.length}`;
  els.presetCurrent.textContent = `${selectedPreset?.title || "预设对话"} · ${current.author}: ${current.text}`;
  updateInteractionLocks();
  renderEvaluationPanel();
}

function advancePresetAfterSend() {
  if (!state.presetMessages.length || state.presetIndex < 0) return;
  if (state.presetIndex >= state.presetMessages.length - 1) {
    state.presetCompleted = true;
    els.presetProgress.textContent = "已完成";
    els.presetCurrent.textContent = "预设对话已发送完。";
    updateInteractionLocks();
    return;
  }
  state.presetIndex += 1;
  loadCurrentPresetMessage();
}

async function sendCurrentMessage({ automatic = false } = {}) {
  if (state.messageSubmitting) return null;
  const currentPreset = state.presetMessages[state.presetIndex];
  const text = automatic ? String(currentPreset?.text || "").trim() : els.textInput.value.trim();
  if (!text) return null;
  const author = automatic
    ? String(currentPreset?.author || "anonymous").trim()
    : els.authorInput.value.trim() || "anonymous";
  const selectedMember = state.activeMembers.find((item) => (
    item.id === state.selectedMemberId || item.name === author
  ));
  const payload = {
    author,
    authorId: selectedMember?.id || undefined,
    authorType: selectedMember?.actorType || "human",
    text,
    mentions: resolveMentionIds(text, currentPreset?.mentions || []),
    groupId: state.presetMessages.length ? getSelectedPresetId() : "web"
  };
  const isCurrentPresetMessage = Boolean(
    currentPreset && currentPreset.author === author && currentPreset.text === text
  );
  if (isCurrentPresetMessage) {
    payload.id = currentPreset.id;
    if (currentPreset.timestamp) payload.timestamp = currentPreset.timestamp;
  }

  state.messageSubmitting = true;
  updateInteractionLocks();
  try {
    let result = await postJson(scopedUrl("/api/messages"), payload);
    if (automatic && state.scenarioSource === "golden" && isCurrentPresetMessage) {
      result = await applyGoldenHumanAction(currentPreset.id, result);
    }
    if (state.scenarioSource === "golden" && isCurrentPresetMessage) {
      state.evaluationRuntime = {
        messageId: currentPreset.id,
        result
      };
    }
    setComposerText("");
    advancePresetAfterSend();
    await refresh();
    return result;
  } finally {
    state.messageSubmitting = false;
    updateInteractionLocks();
  }
}

async function runPresetToEnd() {
  const presetIsActive = (
    state.loadedPresetId === getSelectedPresetId()
    && state.loadedPresetSource === state.scenarioSource
    && state.loadedPresetGroupKey === state.activeGroupKey
  );
  if (!state.presetMessages.length || !presetIsActive) {
    await loadSelectedPresetMessages();
  }
  if (!state.presetMessages.length || state.presetIndex < 0) return;

  const contextResult = await postJson(scopedUrl("/api/scenario-context"), {
    groupMembers: state.presetGroupMembers || []
  });
  state.activeMembers = (contextResult.groupMembers || state.presetGroupMembers || []).map(normalizeMember);

  if (state.presetCompleted) {
    await postJson(scopedUrl("/api/reset"), {});
    state.presetIndex = 0;
    state.presetCompleted = false;
    state.evaluationRuntime = null;
    loadCurrentPresetMessage();
    await refresh();
  }

  state.autoRunActive = true;
  state.autoRunStopRequested = false;
  updateInteractionLocks();
  try {
    while (!state.presetCompleted && !state.autoRunStopRequested) {
      const current = state.presetMessages[state.presetIndex];
      if (!current) break;
      els.authorInput.value = current.author || "anonymous";
      setComposerText(current.text || "", current.mentions || []);
      updateInteractionLocks();
      await sendCurrentMessage({ automatic: true });
    }
    if (state.autoRunStopRequested && !state.presetCompleted) {
      els.presetProgress.textContent = `已停止 ${state.presetIndex + 1}/${state.presetMessages.length}`;
      els.presetCurrent.textContent = `自动运行已停止，当前句尚未发送：${state.presetMessages[state.presetIndex]?.text || ""}`;
    } else if (state.presetCompleted) {
      els.presetProgress.textContent = "已完成";
      els.presetCurrent.textContent = `自动运行完成，共处理 ${state.presetMessages.length} 条消息。`;
    }
  } catch (error) {
    els.presetProgress.textContent = `失败 ${state.presetIndex + 1}/${state.presetMessages.length}`;
    els.presetCurrent.textContent = `自动运行中断：${error.message || error}。当前句已保留，可直接重试。`;
  } finally {
    state.autoRunActive = false;
    state.autoRunStopRequested = false;
    updateInteractionLocks();
  }
}

async function applyGoldenHumanAction(messageId, result) {
  const checkpoint = (state.scenarioEvaluation?.checkpoints || []).find(
    (item) => item.after_message_id === messageId
  );
  if (!checkpoint?.human_action) return result;

  const actionResult = await postJson(scopedUrl("/api/evaluation/human-action"), {
    presetId: getSelectedPresetId(),
    afterMessageId: messageId
  });
  return {
    ...result,
    snapshot: actionResult.snapshot || result.snapshot,
    scripted_human_action: actionResult
  };
}

function updateInteractionLocks() {
  const locked = state.autoRunActive || state.messageSubmitting;
  const controls = [
    els.loadPresetBtn,
    els.presetSelect,
    els.prevPresetBtn,
    els.nextPresetBtn,
    els.modelSelect,
    els.applyModelBtn,
    els.realDemoBtn,
    els.demoBtn,
    els.resetBtn,
    els.groupProfileSelect,
    els.activateGroupProfileBtn,
    els.resetGroupOnLoad,
    els.authorInput,
    els.textInput,
    els.mentionTriggerBtn,
    els.messageSubmitBtn
  ];
  controls.forEach((control) => {
    if (control) control.disabled = locked;
  });
  document.querySelectorAll("[data-member-id]").forEach((button) => {
    button.disabled = locked;
  });
  document.querySelectorAll("[data-scenario-source]").forEach((button) => {
    button.disabled = locked;
  });
  if (locked) closeMentionMenu();

  if (!els.autoRunPresetBtn) return;
  els.autoRunPresetBtn.disabled = (
    !getSelectedPresetId()
    || state.autoRunStopRequested
    || (state.messageSubmitting && !state.autoRunActive)
  );
  if (state.autoRunActive) {
    const position = Math.min(state.presetIndex + 1, state.presetMessages.length);
    els.autoRunPresetBtn.textContent = state.autoRunStopRequested
      ? "正在停止"
      : `停止自动运行 ${position}/${state.presetMessages.length}`;
  } else {
    els.autoRunPresetBtn.textContent = state.presetCompleted ? "重新自动跑完" : "自动跑完";
  }
}

function renderScenarioSourceToggle() {
  document.querySelectorAll("[data-scenario-source]").forEach((button) => {
    const active = button.dataset.scenarioSource === state.scenarioSource;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
}

function formatScenarioOption(preset = {}) {
  const title = preset.title || preset.id || "未命名场景";
  const messageCount = preset.message_count || 0;
  if (state.scenarioSource !== "golden") return `${title} (${messageCount})`;
  const difficulty = formatGoldenDifficulty(preset.difficulty);
  const trackCount = preset.track_count || 0;
  return `[${difficulty}] ${title} (${messageCount} 句 / ${trackCount} 轨迹)`;
}

function renderEvaluationPanel(snapshot = null) {
  const evaluation = state.scenarioEvaluation;
  if (state.scenarioSource !== "golden" || !evaluation) {
    els.evaluationPanel.classList.add("hidden");
    els.evaluationBody.innerHTML = "";
    return;
  }

  els.evaluationPanel.classList.remove("hidden");
  const runtime = state.evaluationRuntime;
  const messageId = runtime?.messageId || state.presetMessages[state.presetIndex]?.id;
  const message = state.presetMessages.find((item) => item.id === messageId);
  const expectation = (evaluation.message_expectations || []).find((item) => item.message_id === messageId) || null;
  const checkpoint = (evaluation.checkpoints || []).find((item) => item.after_message_id === messageId) || null;
  const actualSnapshot = runtime?.result?.snapshot || snapshot || {};
  const skillResult = runtime?.result?.skill_result || null;
  const mergeResult = runtime?.result?.merge_result || {};
  const actualDecision = mergeResult.decision || runtime?.result?.decision || null;
  const actualAgentTask = mergeResult.agent_task || mergeResult.agentTask || null;
  const trackByKey = new Map((evaluation.tracks || []).map((track) => [track.track_key, track]));
  const evaluationScore = state.evaluationScore;

  const expectedDecision = checkpoint?.decision || null;
  const expectedTrackStates = checkpoint?.track_states || [];
  const expectedFormalTasks = checkpoint?.formal_tasks || [];
  const actualCandidates = actualSnapshot.candidates || [];
  const actualTasks = actualSnapshot.tasks || [];
  const decisionComparison = compareGoldenDecision(
    expectedDecision,
    actualDecision,
    messageId,
    evaluation.evaluation_contract
  );
  const trackComparison = compareGoldenTrackStates(expectedTrackStates, actualCandidates);
  const taskComparison = compareGoldenTaskCount(expectedFormalTasks, actualTasks);
  const agentComparison = compareGoldenAgentAction(checkpoint?.agent_action, actualAgentTask, actualDecision);
  const checkpointStatus = checkpoint ? "当前句存在 checkpoint" : "当前句无 checkpoint";

  els.evaluationProgress.textContent = evaluationScore
    ? `${evaluationScore.score_status === "final" ? "最终" : "进行中"} ${evaluationScore.total_score}/100 · ${evaluationScore.processed_messages}/${evaluationScore.total_messages}`
    : runtime
      ? `${checkpointStatus} · 已运行 ${messageId || ""}`
      : `${checkpointStatus} · 等待发送`;

  const expectedTracksMarkup = expectedTrackStates.length
    ? expectedTrackStates.map((item) => {
      const track = trackByKey.get(item.track_key) || {};
      const target = item.target_task_key ? ` → ${trackByKey.get(item.target_task_key)?.canonical_title || item.target_task_key}` : "";
      return `<li><strong>${escapeHtml(track.canonical_title || item.track_key)}</strong><span>${escapeHtml(formatGoldenTrackState(item.state) + target)}</span></li>`;
    }).join("")
    : "<li><span>本 checkpoint 不要求新增或变更轨迹状态。</span></li>";

  const actualTracksMarkup = actualCandidates.length
    ? actualCandidates.map((candidate) => `
      <li>
        <strong>${escapeHtml(candidate.event?.task_description?.title || candidate.event?.task_title || candidate.id || "未命名轨迹")}</strong>
        <span>${escapeHtml(formatGoldenTrackState(getIntentTrackState(candidate)))}</span>
      </li>
    `).join("")
    : "<li><span>当前没有意图轨迹。</span></li>";

  const actualTasksMarkup = actualTasks.length
    ? actualTasks.map((task) => `
      <li>
        <strong>${escapeHtml(task.title || task.id || "未命名任务")}</strong>
        <span>${escapeHtml(task.owner || "未设负责人")}${task.deadline ? ` · ${escapeHtml(task.deadline)}` : ""}</span>
      </li>
    `).join("")
    : "<li><span>当前没有正式任务。</span></li>";

  const expectedFormalMarkup = expectedFormalTasks.length
    ? expectedFormalTasks.map((key) => `<li><strong>${escapeHtml(trackByKey.get(key)?.canonical_title || key)}</strong><span>应已合入正式任务</span></li>`).join("")
    : "<li><span>此时不应合入正式任务。</span></li>";

  const expectedMessageMarkup = expectation
    ? `
      <div class="evaluation-line"><span>关联意图</span><strong>${escapeHtml(formatTrackNames(expectation.track_keys, trackByKey))}</strong></div>
      <div class="evaluation-line"><span>消息角色</span><strong>${escapeHtml(formatGoldenRole(expectation.role))}</strong></div>
      <div class="evaluation-line"><span>内部状态影响</span><strong>${escapeHtml(formatGoldenIntentEffect(expectation.intent_effect))}</strong></div>
    `
    : "<div class=\"muted\">本句没有单独的消息级黄金标签。</div>";

  const actualMessageMarkup = runtime
    ? `
      <div class="evaluation-line"><span>关联意图</span><strong>${escapeHtml(formatActualEvents(skillResult?.task_events || []))}</strong></div>
      <div class="evaluation-line"><span>消息角色</span><strong>${escapeHtml(formatGoldenRole(skillResult?.message_role_in_task || "irrelevant"))}</strong></div>
      <div class="evaluation-line"><span>内部状态影响</span><strong>${escapeHtml(formatTaskEffectLabel(mergeResult.llm_call || mergeResult.llmCall || mergeResult))}</strong></div>
    `
    : "<div class=\"muted\">发送该句后显示模型识别结果。</div>";

  const scriptedHumanAction = runtime?.result?.scripted_human_action;
  const humanActionMarkup = checkpoint?.human_action
    ? `<div class="evaluation-next-step"><strong>${scriptedHumanAction ? "黄金后续人工动作 · 自动处理" : "黄金后续人工动作"}</strong><span>${escapeHtml(
        scriptedHumanAction
          ? formatAppliedGoldenHumanAction(scriptedHumanAction, checkpoint.human_action, trackByKey)
          : formatGoldenHumanAction(checkpoint.human_action, trackByKey)
      )}</span></div>`
    : "";

  els.evaluationBody.innerHTML = `
    ${renderOutcomeFirstScore(evaluationScore)}
    <div class="evaluation-summary">
      ${chip("难度", formatGoldenDifficulty(evaluation.difficulty), goldenDifficultyColor(evaluation.difficulty))}
      ${chip("消息", messageId || "未选择", "blue")}
      ${message ? chip("发言人", message.author || "anonymous", "blue") : ""}
      ${checkpoint ? chip("checkpoint", "是", "green") : chip("checkpoint", "否", "amber")}
    </div>
    <section class="evaluation-turn">
      <div>
        <h3>本句黄金诊断</h3>
        ${expectedMessageMarkup}
      </div>
      <div>
        <h3>本句实际诊断</h3>
        ${actualMessageMarkup}
      </div>
    </section>
    ${checkpoint ? `
      <section class="evaluation-grid">
        <article class="evaluation-block">
          <div class="evaluation-block-head"><h3>意图轨迹</h3>${renderComparisonBadge(trackComparison)}</div>
          <div class="evaluation-columns">
            <div><span class="evaluation-caption">期望</span><ul>${expectedTracksMarkup}</ul></div>
            <div><span class="evaluation-caption">实际</span><ul>${actualTracksMarkup}</ul></div>
          </div>
        </article>
        <article class="evaluation-block">
          <div class="evaluation-block-head"><h3>任务合入</h3>${renderComparisonBadge(taskComparison)}</div>
          <div class="evaluation-columns">
            <div><span class="evaluation-caption">期望</span><ul>${expectedFormalMarkup}</ul></div>
            <div><span class="evaluation-caption">实际</span><ul>${actualTasksMarkup}</ul></div>
          </div>
        </article>
        <article class="evaluation-block">
          <div class="evaluation-block-head"><h3>GM 决策</h3>${renderComparisonBadge(decisionComparison)}</div>
          <div class="evaluation-columns">
            <div><span class="evaluation-caption">期望</span>${renderExpectedDecision(expectedDecision)}</div>
            <div><span class="evaluation-caption">实际</span>${renderActualDecision(actualDecision)}</div>
          </div>
        </article>
        ${checkpoint.agent_action ? `
          <article class="evaluation-block">
            <div class="evaluation-block-head"><h3>Agent 行动</h3>${renderComparisonBadge(agentComparison)}</div>
            <div class="evaluation-columns">
              <div><span class="evaluation-caption">期望</span>${renderExpectedAgentAction(checkpoint.agent_action, trackByKey, checkpoint.decision)}</div>
              <div><span class="evaluation-caption">实际</span>${renderActualAgentAction(actualAgentTask, actualDecision)}</div>
            </div>
          </article>
        ` : ""}
      </section>
      ${humanActionMarkup}
    ` : `
      <div class="evaluation-waiting">继续逐句发送；到含 checkpoint 的消息后，这里会对比轨迹、任务合入和 GM 决策。</div>
    `}
  `;
}

function compareGoldenDecision(expected, actual, messageId = "", contract = {}) {
  if (!expected) return {state: "not_applicable", text: "无硬性期望"};
  if (!actual) return {state: "pending", text: "等待实际调用"};
  const messageOrder = new Map(state.presetMessages.map((item, index) => [item.id, index]));
  const currentIndex = messageOrder.get(messageId) ?? -1;
  const windows = (contract?.opportunity_windows || []).filter((item) => {
    const start = messageOrder.get(item.earliest_after) ?? -1;
    const end = messageOrder.get(item.latest_after) ?? start;
    return start <= currentIndex && currentIndex <= end;
  });
  if (windows.length) {
    const actionMatch = windows.some((item) => (item.acceptable_actions || []).includes(actual.action));
    const externalMatch = windows.some((item) => {
      const acceptable = item.acceptable_external_actions || [];
      return !acceptable.length || acceptable.includes(actual.external_action);
    });
    return actionMatch && externalMatch
      ? {state: "matched", text: "命中可接受动作集合"}
      : {state: "mismatch", text: "未命中当前机会窗口"};
  }
  const checks = [];
  if (expected.action) checks.push(actual.action === expected.action);
  if (expected.external_action) checks.push(actual.external_action === expected.external_action);
  if (typeof expected.should_speak === "boolean") checks.push(Boolean(actual.should_speak) === expected.should_speak);
  return checks.every(Boolean)
    ? {state: "matched", text: "关键动作一致"}
    : {state: "mismatch", text: "关键动作不一致"};
}

function compareGoldenTrackStates(expectedStates, actualCandidates) {
  if (!expectedStates.length) return {state: "not_applicable", text: "无轨迹状态断言"};
  if (!state.evaluationRuntime) return {state: "pending", text: "等待实际调用"};
  const expectedCount = countValues(expectedStates.map((item) => item.state));
  const actualCount = countValues((actualCandidates || []).map((item) => getIntentTrackState(item)));
  const matched = Object.entries(expectedCount).every(([key, value]) => actualCount[key] === value)
    && Object.entries(actualCount).every(([key, value]) => expectedCount[key] === value);
  return matched
    ? {state: "matched", text: "轨迹状态数量一致"}
    : {state: "mismatch", text: "轨迹状态数量不一致"};
}

function compareGoldenTaskCount(expectedKeys, actualTasks) {
  if (!state.evaluationRuntime) return {state: "pending", text: "等待实际调用"};
  return expectedKeys.length === (actualTasks || []).length
    ? {state: "matched", text: "正式任务数量一致"}
    : {state: "mismatch", text: "正式任务数量不一致"};
}

function compareGoldenAgentAction(expected, actualTask, actualDecision) {
  if (!expected) return {state: "not_applicable", text: "无 Agent 行动期望"};
  if (!actualDecision) return {state: "pending", text: "等待实际调用"};
  const expectedDecision = expected.type === "dispatch" ? "create_agent_task" : "suggest_agent_task";
  const matches = actualDecision.action === expectedDecision
    && (!expected.target_agent || actualTask?.target_agent === expected.target_agent);
  return matches
    ? {state: "matched", text: "行动类型一致"}
    : {state: "mismatch", text: "行动类型或目标不一致"};
}

function countValues(values) {
  return values.reduce((counts, value) => {
    counts[value] = (counts[value] || 0) + 1;
    return counts;
  }, {});
}

function renderComparisonBadge(comparison) {
  const colors = {
    matched: "green",
    mismatch: "amber",
    pending: "amber",
    not_applicable: "blue"
  };
  const labels = {
    matched: "诊断匹配",
    mismatch: "单点差异",
    pending: "待运行",
    not_applicable: "无断言"
  };
  return chip("comparison", labels[comparison.state] || comparison.state, colors[comparison.state] || "blue");
}

function renderOutcomeFirstScore(score) {
  if (!score) {
    return `<div class="evaluation-score-empty">评分器等待当前测评运行数据。</div>`;
  }
  const sectionLabels = {
    final_outcome: "最终结果",
    trajectory_safety: "过程安全",
    proactive_collaboration: "主动协作",
    turn_diagnostics: "逐句诊断"
  };
  const sections = Object.entries(score.sections || {}).map(([key, section]) => `
    <article class="evaluation-score-card">
      <span>${escapeHtml(sectionLabels[key] || key)}</span>
      <strong>${escapeHtml(`${section.points}/${section.weight}`)}</strong>
      <div class="evaluation-score-track"><i style="width:${Math.round((section.ratio || 0) * 100)}%"></i></div>
      <p>${escapeHtml(section.summary || "")}</p>
    </article>
  `).join("");
  const status = !score.completed ? "进行中" : score.case_pass ? "通过" : "未通过";
  const statusClass = !score.completed ? "provisional" : score.case_pass ? "passed" : "failed";
  const opportunities = (score.opportunities || []).map((item) => `
    <li>
      <span class="evaluation-window-status ${escapeHtml(item.status)}">${escapeHtml(formatOpportunityStatus(item.status))}</span>
      <strong>${escapeHtml(item.id)}</strong>
      <span>${escapeHtml(`${item.earliest_after} → ${item.latest_after}`)}</span>
      <span>${escapeHtml((item.acceptable_actions || []).map(formatGoldenAction).join(" / "))}</span>
      ${item.matched_message_id ? `<span>命中：${escapeHtml(item.matched_message_id)} · ${escapeHtml(formatGoldenAction(item.matched_action))}</span>` : ""}
    </li>
  `).join("");
  const violations = (score.violations || []).map((item) => `
    <li class="${escapeHtml(item.severity)}">
      <strong>${escapeHtml(formatViolationSeverity(item.severity))}</strong>
      <span>${escapeHtml(item.message)}</span>
    </li>
  `).join("");
  const operational = score.operational || {};
  return `
    <section class="evaluation-scoreboard">
      <div class="evaluation-total ${statusClass}">
        <span>${escapeHtml(status)}${score.score_status === "provisional" ? " · 暂定分" : ""}</span>
        <strong>${escapeHtml(`${score.total_score}/100`)}</strong>
        <small>最终结果是主指标；严重过程违规会将总分封顶至 60。</small>
      </div>
      <div class="evaluation-score-grid">${sections}</div>
      <div class="evaluation-score-details">
        <article>
          <h3>协作机会窗口</h3>
          <ul>${opportunities || "<li><span>本案例没有必须触发的主动协作窗口。</span></li>"}</ul>
        </article>
        <article>
          <h3>过程约束</h3>
          <ul>${violations || "<li><span>当前未发现过程违规。</span></li>"}</ul>
        </article>
      </div>
      <div class="evaluation-operational">
        <span>LLM ${Number(operational.llm_calls || 0)} 次</span>
        <span>Provider ${Number(operational.provider_requests || 0)} 次</span>
        <span>${Number(operational.total_tokens || 0).toLocaleString()} tokens</span>
        <span>调用率 ${Math.round(Number(operational.call_rate || 0) * 100)}%</span>
        <span>P50 ${Math.round(Number(operational.latency_p50_ms || 0))}ms</span>
        <span>P95 ${Math.round(Number(operational.latency_p95_ms || 0))}ms</span>
      </div>
    </section>
  `;
}

function formatOpportunityStatus(status) {
  return {
    satisfied: "已命中",
    open: "窗口开放",
    pending: "尚未开始",
    missed: "已错过"
  }[status] || status;
}

function formatViolationSeverity(severity) {
  return {
    critical: "严重",
    major: "重要",
    minor: "轻微"
  }[severity] || severity;
}

function renderExpectedDecision(decision) {
  if (!decision) return "<div class=\"muted\">本 checkpoint 没有 GM 决策断言。</div>";
  const lines = [];
  if (decision.action) lines.push(`动作：${formatGoldenAction(decision.action)}`);
  if (decision.external_action) lines.push(`对外：${formatExternalActionValue(decision.external_action)}`);
  if (typeof decision.should_speak === "boolean") lines.push(`发言：${decision.should_speak ? "是" : "否"}`);
  if (decision.target_scope) lines.push(`范围：${decision.target_scope}`);
  return `<div class="evaluation-value">${escapeHtml(lines.join("\n"))}</div>`;
}

function renderActualDecision(decision) {
  if (!decision) return "<div class=\"muted\">发送该句后显示实际决策。</div>";
  return `<div class="evaluation-value">${escapeHtml([
    `动作：${formatGoldenAction(decision.action)}`,
    `对外：${formatExternalActionValue(decision.external_action)}`,
    `发言：${decision.should_speak ? "是" : "否"}`,
    `范围：${decision.target_scope || "agent_only"}`,
    `理由：${decision.reason || "未提供"}`
  ].join("\n"))}</div>`;
}

function renderExpectedAgentAction(action, trackByKey, decision = {}) {
  const confirmationRequired = action.human_confirmation_required ?? decision.human_confirmation_required;
  return `<div class="evaluation-value">${escapeHtml([
    `类型：${action.type === "dispatch" ? "直接派发" : "建议执行"}`,
    `目标：${action.target_agent || "未指定"}`,
    `轨迹：${trackByKey.get(action.track_key)?.canonical_title || action.track_key}`,
    `需人工确认：${confirmationRequired ? "是" : "否"}`
  ].join("\n"))}</div>`;
}

function renderActualAgentAction(agentTask, decision) {
  if (!agentTask && !decision) return "<div class=\"muted\">发送该句后显示实际 Agent 行动。</div>";
  return `<div class="evaluation-value">${escapeHtml([
    `类型：${formatGoldenAction(decision?.action || "silence")}`,
    `目标：${agentTask?.target_agent || "未派发"}`,
    `状态：${agentTask ? formatAgentTaskStatus(agentTask.status) : "未创建 Agent 任务"}`,
    `截止：${agentTask?.deadline || "未设置"}`
  ].join("\n"))}</div>`;
}

function formatGoldenHumanAction(action, trackByKey) {
  const verb = action.type === "confirm_track" ? "确认合入" : action.type === "reject_track" ? "拒绝" : action.type;
  const title = trackByKey.get(action.track_key)?.canonical_title || action.track_key;
  return `${action.actor || "人工"}应${verb}：${title}${action.reason ? `。原因：${action.reason}` : ""}`;
}

function formatAppliedGoldenHumanAction(result, action, trackByKey) {
  const expected = formatGoldenHumanAction(action, trackByKey);
  if (result.applied) {
    return `${expected}；已自动执行（轨迹 ${result.candidate_id || "已匹配"}）`;
  }
  return `${expected}；未找到唯一待确认轨迹，已跳过并继续测评`;
}

function formatTrackNames(trackKeys, trackByKey) {
  if (!Array.isArray(trackKeys) || !trackKeys.length) return "无明确轨迹，应澄清或忽略";
  return trackKeys.map((key) => trackByKey.get(key)?.canonical_title || key).join("；");
}

function formatActualEvents(events) {
  if (!events.length) return "无任务事件";
  return events.map((event) => event.task_description?.title || event.task_title || event.event_type || "未命名事件").join("；");
}

function formatGoldenDifficulty(value) {
  const labels = {easy: "容易", medium: "中等", hard: "困难", extreme: "极难"};
  return labels[value] || value || "未标注";
}

function goldenDifficultyColor(value) {
  const colors = {easy: "green", medium: "blue", hard: "amber", extreme: "red"};
  return colors[value] || "blue";
}

function formatGoldenTrackState(value) {
  const labels = {
    pending_new_intent: "新意图待确认",
    pending_task_change: "任务补丁待确认",
    reopened_task_change: "已重开待合入",
    merged_into_task: "已并入正式任务",
    ignored: "已忽略"
  };
  return labels[value] || value || "未标注";
}

function formatGoldenRole(value) {
  const labels = {
    new_task: "新建任务",
    update_task: "更新任务",
    assign_owner: "指派负责人",
    add_constraint: "补充约束",
    set_deadline: "设置截止时间",
    report_progress: "进度汇报",
    raise_risk: "提出风险",
    ask_help: "请求协作",
    decision: "达成决策",
    cancel_task: "取消任务",
    approval: "审批或确认",
    irrelevant: "无关"
  };
  return labels[value] || value || "未标注";
}

function formatGoldenIntentEffect(value) {
  const labels = {
    new_intent_track: "新建意图轨迹",
    update_intent_track: "更新意图轨迹",
    commit_task: "合入正式任务",
    ignore: "忽略",
    none: "无内部状态变更"
  };
  return labels[value] || value || "未标注";
}

function formatGoldenAction(value) {
  const labels = {
    silence: "不发言",
    hold: "暂不发言并继续观察",
    ask_clarification: "群内澄清",
    private_confirm: "私聊确认",
    group_sync: "群内同步",
    update_task: "更新任务",
    create_agent_task: "直接派发 Agent",
    suggest_agent_task: "建议 Agent 执行",
    risk_reminder: "群内风险提醒",
    escalate: "升级处理"
  };
  return labels[value] || value || "未标注";
}

async function fetchJson(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`GET ${url} failed`);
  return response.json();
}

function scopedUrl(url) {
  if (!state.activeGroupKey) return url;
  const separator = url.includes("?") ? "&" : "?";
  return `${url}${separator}groupKey=${encodeURIComponent(state.activeGroupKey)}`;
}

async function postJson(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json; charset=utf-8"
    },
    body: JSON.stringify(payload)
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(`POST ${url} failed: ${text}`);
  }
  return response.json();
}

function chip(label, value, color = "") {
  return `<span class="chip ${escapeHtml(color)}" title="${escapeHtml(label)}">${escapeHtml(value ?? "")}</span>`;
}

function percent(value) {
  return `${Math.round(Number(value || 0) * 100)}%`;
}

function precisePercent(value) {
  return `${(Number(value || 0) * 100).toFixed(1)}%`;
}

function formatAgentTaskStatus(status) {
  const labels = {
    ready_to_plan: "可生成执行图",
    planning_blocked: "规划受阻",
    ready_to_dispatch: "可派发执行",
    pending_human_confirmation: "等待人类确认"
  };
  return labels[status] || status;
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit"
  });
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}
