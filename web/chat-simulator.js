const { mountReplyAssistant } = await import("/reply-assist/assets/widget.js").catch(() => ({
  mountReplyAssistant: () => ({ update() {}, messageAccepted() {} }),
}));

const appState = {
  source: "regular",
  catalogs: { regular: [], golden: [] },
  selectedPresetId: "",
  selectedPreset: null,
  presetMessages: [],
  presetMembers: [],
  loadedPreset: null,
  scriptIndex: 0,
  snapshot: null,
  outboxItems: [],
  optimisticMessages: [],
  asyncFormationReceipts: [],
  modelConfig: null,
  groupKey: "",
  groupId: "",
  selectedMemberId: "",
  submitting: false,
  autoRunning: false,
  stopAutoRun: false,
  autoRunStatus: "",
  autoRunFailure: null,
  runMode: "async",
  refreshing: false,
  search: "",
  messageAutoFollow: true,
  messageFeedSignature: "",
  messageRenderVersion: 0,
  formationSession: null,
  provisioningPlan: null,
  replyContext: null,
  workflowRequesting: false,
  directGroupNavigation: false,
};

const MESSAGE_BOTTOM_THRESHOLD_PX = 72;
const FORMATION_RECEIPT_STORAGE_KEY = "gmagent-chat-simulator-formation-receipts";
const FORMATION_RECEIPT_TIMEOUT_MS = 10 * 60 * 1000;
const formationReceiptMonitors = new Set();

const elements = {
  railConnection: document.querySelector("#railConnection"),
  catalogCount: document.querySelector("#catalogCount"),
  refreshCatalogBtn: document.querySelector("#refreshCatalogBtn"),
  presetSearch: document.querySelector("#presetSearch"),
  sourceTabs: [...document.querySelectorAll("[data-source]")],
  conversationList: document.querySelector("#conversationList"),
  groupTitle: document.querySelector("#groupTitle"),
  groupSubtitle: document.querySelector("#groupSubtitle"),
  agentTaskCenterRailLink: document.querySelector("#agentTaskCenterRailLink"),
  agentTaskCenterHeaderLink: document.querySelector("#agentTaskCenterHeaderLink"),
  modelSelect: document.querySelector("#modelSelect"),
  applyModelBtn: document.querySelector("#applyModelBtn"),
  loadConversationBtn: document.querySelector("#loadConversationBtn"),
  resetConversationBtn: document.querySelector("#resetConversationBtn"),
  toggleContextBtn: document.querySelector("#toggleContextBtn"),
  contextSidebar: document.querySelector("#contextSidebar"),
  closeContextBtn: document.querySelector("#closeContextBtn"),
  scenarioBanner: document.querySelector("#scenarioBanner"),
  scenarioBannerTitle: document.querySelector("#scenarioBannerTitle"),
  scenarioBannerDescription: document.querySelector("#scenarioBannerDescription"),
  messageTimeline: document.querySelector("#messageTimeline"),
  scriptController: document.querySelector("#scriptController"),
  scriptProgress: document.querySelector("#scriptProgress"),
  scriptProgressBar: document.querySelector("#scriptProgressBar"),
  nextScriptPreview: document.querySelector("#nextScriptPreview"),
  previousScriptBtn: document.querySelector("#previousScriptBtn"),
  nextScriptBtn: document.querySelector("#nextScriptBtn"),
  sendNextScriptBtn: document.querySelector("#sendNextScriptBtn"),
  autoRunBtn: document.querySelector("#autoRunBtn"),
  runModeSelect: document.querySelector("#runModeSelect"),
  messageForm: document.querySelector("#messageForm"),
  replyContext: document.querySelector("#replyContext"),
  replyContextLabel: document.querySelector("#replyContextLabel"),
  clearReplyContextBtn: document.querySelector("#clearReplyContextBtn"),
  speakerSelect: document.querySelector("#speakerSelect"),
  mentionBtn: document.querySelector("#mentionBtn"),
  emojiBtn: document.querySelector("#emojiBtn"),
  messageInput: document.querySelector("#messageInput"),
  sendMessageBtn: document.querySelector("#sendMessageBtn"),
  memberMentionMenu: document.querySelector("#memberMentionMenu"),
  contextTabs: [...document.querySelectorAll("[data-panel]")],
  groupContextPanel: document.querySelector("#groupContextPanel"),
  gmContextPanel: document.querySelector("#gmContextPanel"),
  contextGroupTitle: document.querySelector("#contextGroupTitle"),
  contextGroupDescription: document.querySelector("#contextGroupDescription"),
  contextGroupAvatar: document.querySelector("#contextGroupAvatar"),
  contextTags: document.querySelector("#contextTags"),
  memberCount: document.querySelector("#memberCount"),
  memberList: document.querySelector("#memberList"),
  refreshStateBtn: document.querySelector("#refreshStateBtn"),
  runtimeMetrics: document.querySelector("#runtimeMetrics"),
  intentCount: document.querySelector("#intentCount"),
  intentSummary: document.querySelector("#intentSummary"),
  latestDecisionTime: document.querySelector("#latestDecisionTime"),
  latestDecision: document.querySelector("#latestDecision"),
  llmCallCount: document.querySelector("#llmCallCount"),
  llmSummary: document.querySelector("#llmSummary"),
  toastRegion: document.querySelector("#toastRegion"),
};

const replyAssistant = mountReplyAssistant({
  composer: elements.messageForm,
  input: elements.messageInput,
  timeline: elements.messageTimeline,
  getContext: () => ({ groupId: appState.groupKey, actorId: elements.speakerSelect.value,
    messages: appState.snapshot?.messages || [] }),
  locateMessage: (id) => {
    const message = (appState.snapshot?.messages || []).find((item) => item.id === id);
    if (!message) return false;
    const key = messageScrollKey(message);
    const row = [...elements.messageTimeline.querySelectorAll("[data-message-key]")]
      .find((item) => item.dataset.messageKey === key);
    if (!row) return false;
    row.scrollIntoView({ block: "center", behavior: "smooth" });
    row.classList.add("ra-source-highlight");
    window.setTimeout(() => row.classList.remove("ra-source-highlight"), 2000);
    return true;
  },
});

bindEvents();
await initialize();

async function initialize() {
  setConnection("loading");
  try {
    const [regular, golden, modelConfig] = await Promise.all([
      fetchJson("/api/presets?source=regular"),
      fetchJson("/api/presets?source=golden"),
      fetchJson("/api/models"),
    ]);
    appState.catalogs.regular = regular.presets || [];
    appState.catalogs.golden = golden.presets || [];
    appState.modelConfig = modelConfig;
    await ensureSimulatorRuntime();
    restorePendingFormationReceipts();
    // Load durable GM replies before the first timeline paint. Rendering the
    // snapshot first and Outbox second makes every GM bubble briefly disappear
    // whenever the page is opened or reloaded.
    await refreshOutbox();
    renderModelSelect();
    renderRuntime();
    const restoredPreset = await restoreLoadedPresetFromRuntime();
    if (!restoredPreset && !appState.directGroupNavigation) {
      selectInitialPreset();
    } else if (!restoredPreset) {
      renderSourceTabs();
      renderConversationList();
    }
    setConnection("online");
    resumePendingFormationReceipts();
  } catch (error) {
    setConnection("offline");
    showToast(`页面初始化失败：${error.message}`, "error");
  }
  window.setInterval(() => refreshRuntime({ quiet: true }), 3000);
}

function bindEvents() {
  elements.refreshCatalogBtn.addEventListener("click", async () => {
    await refreshCatalogs();
  });
  elements.presetSearch.addEventListener("input", () => {
    appState.search = elements.presetSearch.value.trim().toLocaleLowerCase();
    renderConversationList();
  });
  elements.sourceTabs.forEach((button) => {
    button.addEventListener("click", () => {
      if (button.dataset.source === appState.source) return;
      appState.source = button.dataset.source;
      appState.selectedPresetId = "";
      appState.selectedPreset = null;
      renderSourceTabs();
      renderConversationList();
      const first = filteredPresets()[0];
      if (first) selectPreset(first.id);
    });
  });
  elements.conversationList.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-preset-id]");
    if (!button) return;
    selectPreset(button.dataset.presetId);
  });
  elements.loadConversationBtn.addEventListener("click", loadSelectedConversation);
  elements.resetConversationBtn.addEventListener("click", resetConversation);
  elements.toggleContextBtn.addEventListener("click", () => {
    elements.contextSidebar.classList.toggle("open");
  });
  elements.closeContextBtn.addEventListener("click", () => elements.contextSidebar.classList.remove("open"));
  elements.applyModelBtn.addEventListener("click", applyModel);
  elements.refreshStateBtn.addEventListener("click", () => refreshRuntime());
  elements.contextTabs.forEach((button) => {
    button.addEventListener("click", () => showContextPanel(button.dataset.panel));
  });
  elements.speakerSelect.addEventListener("change", () => {
    appState.selectedMemberId = elements.speakerSelect.value;
    replyAssistant.update();
    renderMessages();
  });
  elements.messageTimeline.addEventListener("scroll", () => {
    appState.messageAutoFollow = isMessageTimelineNearBottom();
  }, { passive: true });
  elements.messageTimeline.addEventListener("click", async (event) => {
    const action = event.target.closest("[data-formation-action]");
    if (!action) return;
    event.preventDefault();
    await handleFormationAction(action);
  });
  elements.messageForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await sendManualMessage();
  });
  elements.messageInput.addEventListener("keydown", async (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    await sendManualMessage();
  });
  elements.mentionBtn.addEventListener("click", () => {
    elements.memberMentionMenu.classList.toggle("hidden");
    renderMentionMenu();
  });
  elements.emojiBtn.addEventListener("click", () => insertAtCursor("🙂"));
  elements.clearReplyContextBtn.addEventListener("click", clearReplyContext);
  elements.memberMentionMenu.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-mention-id]");
    if (!button) return;
    const member = activeMembers().find((item) => item.id === button.dataset.mentionId);
    if (member) insertAtCursor(`@${member.name} `);
    elements.memberMentionMenu.classList.add("hidden");
  });
  document.addEventListener("click", (event) => {
    if (elements.memberMentionMenu.classList.contains("hidden")) return;
    if (elements.memberMentionMenu.contains(event.target) || elements.mentionBtn.contains(event.target)) return;
    elements.memberMentionMenu.classList.add("hidden");
  });
  elements.previousScriptBtn.addEventListener("click", () => {
    if (!appState.presetMessages.length) return;
    appState.scriptIndex = Math.max(0, appState.scriptIndex - 1);
    stageNextScriptMessage();
    renderScriptController();
  });
  elements.nextScriptBtn.addEventListener("click", stageNextScriptMessage);
  elements.sendNextScriptBtn.addEventListener("click", sendNextScriptMessage);
  elements.autoRunBtn.addEventListener("click", () => {
    if (appState.autoRunning) {
      appState.stopAutoRun = true;
      elements.autoRunBtn.textContent = "正在停止…";
      return;
    }
    runPresetToEnd();
  });
  elements.runModeSelect.addEventListener("change", () => {
    appState.runMode = elements.runModeSelect.value === "serial" ? "serial" : "async";
    renderScriptController();
  });
}

async function restoreLoadedPresetFromRuntime() {
  const group = appState.snapshot?.group || {};
  const remembered = readRememberedScenario(appState.groupKey);
  const presetId = String(group.profileId || remembered?.presetId || "").trim();
  if (!presetId) return false;
  const preferredSource = String(group.profileSource || remembered?.source || "regular");
  const sources = preferredSource === "golden"
    ? ["golden", "regular"]
    : ["regular", "golden"];
  const source = sources.find((item) => (
    (appState.catalogs[item] || []).some((preset) => preset.id === presetId)
  ));
  if (!source) return false;
  appState.source = source;
  renderSourceTabs();
  await selectPreset(presetId);
  if (!appState.selectedPreset) return false;
  appState.loadedPreset = appState.selectedPreset;
  const committedIds = new Set(
    (appState.snapshot?.messages || []).map((message) => String(message.id || "")),
  );
  const firstMissing = appState.presetMessages.findIndex(
    (message) => !committedIds.has(String(message.id || "")),
  );
  appState.scriptIndex = firstMissing < 0
    ? appState.presetMessages.length
    : firstMissing;
  renderConversationList();
  renderRuntime();
  return true;
}

function rememberScenario(groupKey, source, presetId) {
  if (!groupKey || !presetId) return;
  const storageKey = "gmagent-chat-simulator-scenarios";
  let values = {};
  try {
    values = JSON.parse(window.sessionStorage.getItem(storageKey) || "{}") || {};
  } catch {
    values = {};
  }
  values[groupKey] = { source, presetId };
  window.sessionStorage.setItem(storageKey, JSON.stringify(values));
}

function readRememberedScenario(groupKey) {
  try {
    const values = JSON.parse(
      window.sessionStorage.getItem("gmagent-chat-simulator-scenarios") || "{}",
    );
    return values?.[groupKey] || null;
  } catch {
    return null;
  }
}

function selectInitialPreset() {
  renderSourceTabs();
  renderConversationList();
  const preferred = appState.catalogs.regular.find((preset) => (
    (preset.tags || []).includes("realistic-chat")
  )) || appState.catalogs.regular[0];
  if (preferred) selectPreset(preferred.id);
}

async function refreshCatalogs() {
  elements.refreshCatalogBtn.disabled = true;
  try {
    const [regular, golden] = await Promise.all([
      fetchJson("/api/presets?source=regular"),
      fetchJson("/api/presets?source=golden"),
    ]);
    appState.catalogs.regular = regular.presets || [];
    appState.catalogs.golden = golden.presets || [];
    renderConversationList();
    showToast("测试范例已刷新", "success");
  } catch (error) {
    showToast(`刷新失败：${error.message}`, "error");
  } finally {
    elements.refreshCatalogBtn.disabled = false;
  }
}

async function ensureSimulatorRuntime() {
  const storageKey = "gmagent-chat-simulator-instance";
  const requestedGroupKey = new URLSearchParams(window.location.search)
    .get("groupKey")?.trim();
  let instanceId = window.sessionStorage.getItem(storageKey);
  if (!instanceId) {
    instanceId = `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
    window.sessionStorage.setItem(storageKey, instanceId);
  }
  appState.groupId = `chat-simulator-${instanceId}`;

  const groupList = await fetchJson("/api/v1/groups");
  if (requestedGroupKey) {
    const requested = (groupList.groups || []).find((group) => (
      group.groupKey === requestedGroupKey
      && group.platform === "gm-chat-simulator"
    ));
    if (!requested) throw new Error("指定的群聊模拟运行不存在或不属于独立模拟器");
    appState.directGroupNavigation = true;
    appState.groupKey = requested.groupKey;
    appState.groupId = requested.groupId || appState.groupId;
    appState.snapshot = await fetchJson(
      `/api/v1/groups/${encodeURIComponent(appState.groupKey)}/state`,
    );
    return;
  }
  const existing = (groupList.groups || []).find((group) => (
    group.platform === "gm-chat-simulator" && group.groupId === appState.groupId
  ));
  if (existing?.groupKey) {
    appState.groupKey = existing.groupKey;
  } else {
    const created = await postJson("/api/v1/groups", {
      tenantId: "web-chat-simulator",
      platform: "gm-chat-simulator",
      groupId: appState.groupId,
      displayName: "独立群聊模拟器",
      members: [],
      metadata: { source: "chat-simulator-web" },
    });
    appState.groupKey = created.group?.groupKey || "";
  }
  if (!appState.groupKey) throw new Error("独立群运行时创建失败");
  appState.snapshot = await fetchJson(`/api/v1/groups/${encodeURIComponent(appState.groupKey)}/state`);
}

function filteredPresets() {
  const presets = appState.catalogs[appState.source] || [];
  if (!appState.search) return presets;
  return presets.filter((preset) => {
    const haystack = [
      preset.id,
      preset.title,
      preset.description,
      ...(preset.tags || []),
      preset.difficulty,
    ].join(" ").toLocaleLowerCase();
    return haystack.includes(appState.search);
  });
}

function renderSourceTabs() {
  elements.sourceTabs.forEach((button) => {
    const active = button.dataset.source === appState.source;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  });
}

function renderConversationList() {
  const presets = filteredPresets();
  const allCount = (appState.catalogs[appState.source] || []).length;
  elements.catalogCount.textContent = appState.search
    ? `${presets.length} / ${allCount} 个群`
    : `${allCount} 个测试群`;
  if (!presets.length) {
    elements.conversationList.innerHTML = '<div class="sidebar-empty">没有匹配的测试群。<br>可以换个关键词或切换范例来源。</div>';
    return;
  }
  elements.conversationList.innerHTML = presets.map((preset, index) => {
    const active = preset.id === appState.selectedPresetId;
    const colors = avatarColors(preset.id);
    const badge = appState.source === "golden"
      ? difficultyLabel(preset.difficulty)
      : ((preset.tags || []).includes("multi-agent") ? "多 Agent" : "普通群聊");
    return `
      <button class="conversation-item ${active ? "active" : ""}" type="button" data-preset-id="${escapeHtml(preset.id)}">
        <span class="conversation-item-avatar" style="--avatar-a:${colors[0]};--avatar-b:${colors[1]}">${escapeHtml(groupInitial(preset.title))}</span>
        <span class="conversation-item-copy">
          <span class="conversation-line">
            <strong>${escapeHtml(preset.title || preset.id)}</strong>
            <time>${escapeHtml(String(preset.message_count || 0))} 条</time>
          </span>
          <p>${escapeHtml(preset.description || "点击查看并载入该测试群设定")}</p>
          <span class="conversation-badges">
            <span class="tiny-badge ${badge.includes("Agent") ? "agent" : ""}">${escapeHtml(badge)}</span>
            ${index < 3 && (preset.tags || []).includes("realistic-chat") ? '<span class="tiny-badge">真实长群聊</span>' : ""}
          </span>
        </span>
      </button>
    `;
  }).join("");
}

async function selectPreset(presetId) {
  const summary = (appState.catalogs[appState.source] || []).find((item) => item.id === presetId);
  if (!summary) return;
  appState.selectedPresetId = presetId;
  renderConversationList();
  elements.loadConversationBtn.disabled = true;
  elements.loadConversationBtn.textContent = "读取群设定…";
  try {
    const params = new URLSearchParams({ presetId, source: appState.source });
    const detail = await fetchJson(`/api/preset-messages?${params.toString()}`);
    if (appState.selectedPresetId !== presetId) return;
    appState.selectedPreset = detail.preset || summary;
    appState.presetMessages = detail.messages || [];
    appState.presetMembers = (detail.group_members || []).map(normalizeMember);
    renderSelectedPreset();
  } catch (error) {
    showToast(`读取群设定失败：${error.message}`, "error");
  } finally {
    elements.loadConversationBtn.disabled = false;
    elements.loadConversationBtn.textContent = "载入测试群";
  }
}

function renderSelectedPreset() {
  const preset = appState.selectedPreset;
  if (!preset) return;
  elements.scenarioBannerTitle.textContent = `已选择：${preset.title}`;
  elements.scenarioBannerDescription.textContent = preset.description || "载入后会同步群成员与测试消息。";
  elements.loadConversationBtn.textContent = appState.loadedPreset?.id === preset.id ? "重新载入测试群" : "载入测试群";
  renderGroupContext();
}

async function loadSelectedConversation() {
  if (!appState.selectedPreset || appState.submitting || appState.autoRunning) return;
  setBusy(true, "正在载入群设定…");
  followLatestMessages();
  try {
    const response = await postJson(scopedUrl("/api/scenario-context"), {
      groupMembers: appState.presetMembers.map(memberToApi),
      reset: true,
      presetId: appState.selectedPreset.id,
      presetSource: appState.source,
      presetTitle: appState.selectedPreset.title,
      presetDescription: appState.selectedPreset.description,
      presetTags: appState.selectedPreset.tags || [],
    });
    appState.loadedPreset = appState.selectedPreset;
    appState.scriptIndex = 0;
    appState.autoRunStatus = "";
    appState.autoRunFailure = null;
    appState.formationSession = null;
    appState.provisioningPlan = null;
    clearReplyContext();
    await adoptMessageResponseSnapshot(response);
    appState.optimisticMessages = [];
    appState.outboxItems = [];
    rememberScenario(appState.groupKey, appState.source, appState.loadedPreset.id);
    appState.selectedMemberId = firstHumanMember(activeMembers())?.id || activeMembers()[0]?.id || "";
    elements.messageInput.value = "";
    await refreshOutbox();
    renderRuntime();
    renderScriptController();
    stageNextScriptMessage();
    showToast(`已载入“${appState.loadedPreset.title}”及 ${activeMembers().length} 位群成员`, "success");
  } catch (error) {
    showToast(`载入失败：${error.message}`, "error");
  } finally {
    setBusy(false);
  }
}

async function resetConversation() {
  if (!window.confirm("确认清空当前群聊的消息、意图轨迹和任务状态吗？群成员设定会保留。")) return;
  setBusy(true, "正在清空会话…");
  followLatestMessages();
  try {
    appState.snapshot = await postJson(scopedUrl("/api/reset"), {});
    appState.scriptIndex = 0;
    appState.autoRunStatus = "";
    appState.autoRunFailure = null;
    appState.outboxItems = [];
    appState.optimisticMessages = [];
    appState.formationSession = null;
    appState.provisioningPlan = null;
    clearReplyContext();
    renderRuntime();
    renderScriptController();
    showToast("当前会话已清空", "success");
  } catch (error) {
    showToast(`清空失败：${error.message}`, "error");
  } finally {
    setBusy(false);
  }
}

function renderModelSelect() {
  const config = appState.modelConfig || {};
  const options = config.model_options || config.modelOptions || [];
  const current = config.current_model || config.currentModel || "";
  const providerLabels = {
    deepseek: "DeepSeek 官方",
    modelarts: "华为 ModelArts",
    bailian: "阿里云百炼",
    volcengine: "火山方舟",
    openai: "OpenAI",
  };
  const grouped = new Map();
  options.forEach((option) => {
    const provider = option.provider || "other";
    if (!grouped.has(provider)) grouped.set(provider, []);
    grouped.get(provider).push(option);
  });
  elements.modelSelect.innerHTML = [...grouped.entries()].map(([provider, items]) => `
    <optgroup label="${escapeHtml(providerLabels[provider] || provider)}">
      ${items.map((option) => `
        <option value="${escapeHtml(option.id)}" ${option.id === current ? "selected" : ""} ${option.accessible === false ? "disabled" : ""}>
          ${escapeHtml(option.label || option.id)}${option.accessible === false ? " · 无权限" : ""}
        </option>
      `).join("")}
    </optgroup>
  `).join("");
}

async function applyModel() {
  const model = elements.modelSelect.value;
  if (!model) return;
  elements.applyModelBtn.disabled = true;
  try {
    appState.modelConfig = await postJson("/api/models", { model });
    renderModelSelect();
    await refreshRuntime({ quiet: true });
    showToast(`识别模型已切换为 ${apiModelName(model)}`, "success");
  } catch (error) {
    showToast(`模型切换失败：${error.message}`, "error");
  } finally {
    elements.applyModelBtn.disabled = false;
  }
}

async function sendManualMessage() {
  if (appState.submitting || appState.autoRunning) return;
  const text = elements.messageInput.value.trim();
  if (!text) return;
  const member = activeMembers().find((item) => item.id === elements.speakerSelect.value)
    || firstHumanMember(activeMembers());
  if (!member) {
    showToast("当前群没有可用发言人，请先载入群设定", "error");
    return;
  }
  const currentScript = appState.presetMessages[appState.scriptIndex];
  const isScriptMessage = Boolean(
    currentScript
    && String(currentScript.author || "") === member.name
    && String(currentScript.text || "").trim() === text
  );
  const replyContext = appState.replyContext;
  const payload = buildMessagePayload(
    member,
    text,
    isScriptMessage ? currentScript : null,
    { replyToMessageId: replyContext?.messageId || null },
  );
  const enqueueFormation = shouldEnqueueFormationMessage(text);
  followLatestMessages();
  appendOptimisticMessage(payload);
  elements.messageInput.value = "";
  setBusy(
    true,
    enqueueFormation ? "正在受理建群请求…" : "GM Agent 正在识别…",
  );
  try {
    if (enqueueFormation) {
      const receipt = await postJson(
        "/api/v1/im/events",
        buildManualAsyncEventPayload(member, payload),
      );
      registerPendingFormationReceipt(receipt, payload);
      markOptimisticMessageAccepted(payload.id, receipt.receiptId);
      replyAssistant.messageAccepted(payload.id);
      renderMessages({ forceFollow: true });
      updateLocks();
      showToast("建群请求已受理，Agent 推荐正在后台生成", "success");
      monitorFormationReceipt(receipt.receiptId);
      if (replyContext) clearReplyContext();
      return;
    }
    const response = await postJson(scopedUrl("/api/messages"), payload);
    if (isScriptMessage) appState.scriptIndex += 1;
    replyAssistant.messageAccepted(payload.id);
    await adoptMessageResponseSnapshot(response);
    reconcileOptimisticMessages();
    await refreshOutbox();
    renderRuntime();
    renderScriptController();
    if (replyContext) clearReplyContext();
  } catch (error) {
    markOptimisticMessageFailed(payload.id, error.message);
    showToast(`消息发送失败：${error.message}`, "error");
  } finally {
    setBusy(false);
  }
}

async function sendNextScriptMessage() {
  if (appState.submitting || appState.autoRunning) return;
  const message = appState.presetMessages[appState.scriptIndex];
  if (!message) {
    showToast("测试对话已经发送完毕", "success");
    return;
  }
  const member = activeMembers().find((item) => item.name === message.author)
    || normalizeMember({ id: message.authorId || message.author, displayName: message.author });
  elements.speakerSelect.value = member.id;
  appState.selectedMemberId = member.id;
  elements.messageInput.value = message.text || "";
  followLatestMessages();
  const payload = buildMessagePayload(member, message.text || "", message);
  appendOptimisticMessage(payload);
  elements.messageInput.value = "";
  setBusy(true, `正在发送第 ${appState.scriptIndex + 1} 条测试消息…`);
  try {
    const response = await postJson(scopedUrl("/api/messages"), payload);
    appState.scriptIndex += 1;
    await adoptMessageResponseSnapshot(response);
    reconcileOptimisticMessages();
    await refreshOutbox();
    renderRuntime();
    renderScriptController();
  } catch (error) {
    markOptimisticMessageFailed(payload.id, error.message);
    showToast(`第 ${appState.scriptIndex + 1} 条消息失败：${error.message}`, "error");
  } finally {
    setBusy(false);
  }
}

async function runPresetToEnd() {
  if (!appState.loadedPreset || !appState.presetMessages.length) {
    showToast("请先载入一个测试群", "error");
    return;
  }
  if (appState.scriptIndex >= appState.presetMessages.length) {
    showToast("测试对话已经发送完毕，可重新载入后再运行", "success");
    return;
  }
  followLatestMessages();
  if (appState.runMode === "async") {
    await runPresetAsAsyncQueue();
    return;
  }
  appState.autoRunning = true;
  appState.stopAutoRun = false;
  appState.autoRunFailure = null;
  appState.autoRunStatus = "";
  updateLocks();
  renderScriptController();
  try {
    while (appState.scriptIndex < appState.presetMessages.length && !appState.stopAutoRun) {
      const message = appState.presetMessages[appState.scriptIndex];
      const member = activeMembers().find((item) => item.name === message.author)
        || normalizeMember({ id: message.authorId || message.author, displayName: message.author });
      const response = await postScriptMessageWithRetry(member, message);
      appState.scriptIndex += 1;
      appState.autoRunStatus = "";
      appState.autoRunFailure = null;
      await adoptMessageResponseSnapshot(response);
      await refreshOutbox();
      renderRuntime();
      renderScriptController();
    }
    if (appState.stopAutoRun) {
      showToast(`已停止在 ${appState.scriptIndex}/${appState.presetMessages.length}`, "success");
    } else {
      showToast(`测试对话运行完成，共 ${appState.presetMessages.length} 条消息`, "success");
    }
  } catch (error) {
    appState.autoRunStatus = "";
    if (error?.autoRunStopped) {
      showToast(`已停止在 ${appState.scriptIndex}/${appState.presetMessages.length}`, "success");
    } else {
      appState.autoRunFailure = {
        index: appState.scriptIndex,
        message: error.message,
      };
      showToast(
        `自动运行已暂停在第 ${appState.scriptIndex + 1} 条：${error.message}。可从失败处继续。`,
        "error",
      );
    }
  } finally {
    appState.autoRunning = false;
    appState.stopAutoRun = false;
    updateLocks();
    renderScriptController();
    await refreshRuntime({ quiet: true });
  }
}

const ASYNC_TERMINAL_STATUSES = new Set([
  "completed",
  "failed",
  "superseded",
  "cancelled",
]);

async function runPresetAsAsyncQueue() {
  appState.autoRunning = true;
  appState.stopAutoRun = false;
  appState.autoRunFailure = null;
  const receipts = [];
  const runToken = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  updateLocks();
  renderScriptController();
  try {
    while (appState.scriptIndex < appState.presetMessages.length && !appState.stopAutoRun) {
      const index = appState.scriptIndex;
      const message = appState.presetMessages[index];
      const member = activeMembers().find((item) => item.name === message.author)
        || normalizeMember({ id: message.authorId || message.author, displayName: message.author });
      appState.autoRunStatus = `真实异步入队 ${index + 1}/${appState.presetMessages.length}`;
      renderScriptController();
      const receipt = await postJson(
        "/api/v1/im/events",
        buildAsyncEventPayload(member, message, index, runToken),
      );
      receipts.push({
        id: receipt.receiptId,
        status: receipt.status || "queued",
        messageId: message.id,
      });
      appState.scriptIndex += 1;
      renderScriptController();
      // Keep messages close enough for the server's quiet-window batching while
      // still preserving their queue order like a real IM burst.
      await delay(75);
    }
    if (appState.stopAutoRun) {
      showToast(`已停止入队，已发送 ${appState.scriptIndex} 条；已入队消息仍会继续处理`, "success");
      return;
    }
    await waitForAsyncReceipts(receipts);
    appState.snapshot = await fetchJson(scopedUrl("/api/state"));
    await refreshOutbox();
    renderRuntime();
    showToast(
      `异步运行完成：${receipts.length} 条消息已由 Worker 处理，可在 GM 观察中查看批次与 LLM 调用`,
      "success",
    );
  } catch (error) {
    appState.autoRunFailure = {
      index: appState.scriptIndex,
      message: error.message,
    };
    showToast(`异步运行失败：${error.message}`, "error");
  } finally {
    appState.autoRunStatus = "";
    appState.autoRunning = false;
    appState.stopAutoRun = false;
    updateLocks();
    renderScriptController();
    await refreshRuntime({ quiet: true });
  }
}

function buildAsyncEventPayload(member, message, index, runToken) {
  return {
    schemaVersion: "1.0",
    eventId: `chat-simulator:${runToken}:${index + 1}`,
    eventType: "message.created",
    tenantId: "web-chat-simulator",
    platform: "gm-chat-simulator",
    conversation: {
      id: appState.groupId,
      name: appState.loadedPreset?.title || "独立群聊模拟器",
      conversationType: "group",
      metadata: {
        simulatorPresetId: appState.loadedPreset?.id,
        simulatorPresetSource: appState.source,
      },
    },
    messageId: message.id || `chat-message:${runToken}:${index + 1}`,
    messageVersion: 1,
    sequence: index + 1,
    sender: memberToApi(member),
    content: {
      contentType: "text",
      text: String(message.text || ""),
      mentions: resolveMentions(message.text),
      replyToMessageId: message.replyToMessageId || message.reply_to_message_id || null,
      attachments: [],
      metadata: {
        simulatorPresetId: appState.loadedPreset?.id,
        simulatorSequence: index + 1,
      },
    },
    members: activeMembers().map(memberToApi),
    timestamp: message.timestamp || new Date().toISOString(),
    traceId: `chat-simulator:${runToken}`,
    forceMock: false,
  };
}

async function waitForAsyncReceipts(receipts) {
  const deadline = Date.now() + 10 * 60 * 1000;
  while (Date.now() < deadline) {
    if (appState.stopAutoRun) return;
    const pending = receipts.filter((receipt) => (
      receipt.id && !ASYNC_TERMINAL_STATUSES.has(receipt.status)
    ));
    if (!pending.length) break;
    const outcomes = await Promise.all(pending.map(async (receipt) => {
      const current = await fetchJson(
        `/api/v1/im/events/${encodeURIComponent(receipt.id)}`,
      );
      receipt.status = current.status || receipt.status;
      receipt.error = current.error || null;
      receipt.batchId = current.batchId || receipt.batchId;
      receipt.batchSize = current.batchSize ?? receipt.batchSize;
      return receipt;
    }));
    const failed = outcomes.find((receipt) => (
      receipt.status === "failed" || receipt.status === "cancelled"
    ));
    if (failed) throw new Error(failed.error || `消息 ${failed.messageId} 处理失败`);
    const completed = receipts.filter((receipt) => (
      ASYNC_TERMINAL_STATUSES.has(receipt.status)
    )).length;
    const batchCount = new Set(receipts.map((receipt) => receipt.batchId).filter(Boolean)).size;
    appState.autoRunStatus = `Worker 处理中 ${completed}/${receipts.length} · ${batchCount} 个批次`;
    renderScriptController();
    if (completed % 3 === 0) {
      appState.snapshot = await fetchJson(scopedUrl("/api/state"));
      await refreshOutbox();
      renderRuntime();
    }
    await delay(500);
  }
  const unfinished = receipts.filter((receipt) => (
    !ASYNC_TERMINAL_STATUSES.has(receipt.status)
  ));
  if (unfinished.length) throw new Error(`等待 Worker 超时，仍有 ${unfinished.length} 条消息未完成`);
}

const AUTO_RUN_MAX_ATTEMPTS = 2;

async function postScriptMessageWithRetry(member, message) {
  let lastError = null;
  for (let attempt = 1; attempt <= AUTO_RUN_MAX_ATTEMPTS; attempt += 1) {
    try {
      return await postJson(
        scopedUrl("/api/messages"),
        buildMessagePayload(member, message.text || "", message),
      );
    } catch (error) {
      lastError = error;
      const committedSnapshot = await findCommittedScriptMessage(message.id);
      if (committedSnapshot) {
        appState.snapshot = committedSnapshot;
        return { snapshot: committedSnapshot, duplicate: true };
      }
      if (!isRetryableRequestError(error) || attempt >= AUTO_RUN_MAX_ATTEMPTS) {
        throw error;
      }
      const waitMs = 800 * attempt;
      appState.autoRunStatus = (
        `第 ${appState.scriptIndex + 1} 条请求失败，${waitMs / 1000} 秒后自动重试 `
        + `(${attempt + 1}/${AUTO_RUN_MAX_ATTEMPTS})`
      );
      renderScriptController();
      await delay(waitMs);
      if (appState.stopAutoRun) {
        const stopped = new Error("用户停止了自动运行");
        stopped.autoRunStopped = true;
        throw stopped;
      }
    }
  }
  throw lastError || new Error("自动运行请求失败");
}

async function findCommittedScriptMessage(messageId) {
  if (!messageId) return null;
  try {
    const snapshot = await fetchJson(scopedUrl("/api/state"));
    return (snapshot.messages || []).some((item) => item.id === messageId)
      ? snapshot
      : null;
  } catch {
    return null;
  }
}

function isRetryableRequestError(error) {
  const status = Number(error?.status || 0);
  return !status || status === 408 || status === 425 || status === 429 || status >= 500;
}

function delay(milliseconds) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

function buildMessagePayload(member, text, scriptedMessage = null, overrides = {}) {
  const payload = {
    id: scriptedMessage?.id || `web_im_${Date.now()}_${Math.random().toString(16).slice(2, 8)}`,
    groupId: appState.loadedPreset?.id || "web",
    author: member.name,
    authorId: member.id,
    authorType: member.actorType || "human",
    text: String(text || "").trim(),
    mentions: resolveMentions(text),
    timestamp: scriptedMessage?.timestamp || new Date().toISOString(),
    replyToMessageId: (
      overrides.replyToMessageId
      || scriptedMessage?.replyToMessageId
      || scriptedMessage?.reply_to_message_id
      || null
    ),
  };
  return payload;
}

function appendOptimisticMessage(payload) {
  const optimistic = {
    id: payload.id,
    author: payload.author,
    authorId: payload.authorId,
    authorType: payload.authorType || "human",
    text: payload.text,
    timestamp: payload.timestamp || new Date().toISOString(),
    replyToMessageId: payload.replyToMessageId || null,
    metadata: {
      ...(payload.metadata || {}),
      optimistic: true,
      deliveryStatus: "sending",
    },
  };
  appState.optimisticMessages = [
    ...appState.optimisticMessages.filter((message) => message.id !== optimistic.id),
    optimistic,
  ];
  renderMessages({ forceFollow: true });
  return optimistic;
}

function reconcileOptimisticMessages() {
  const committedIds = new Set(
    (appState.snapshot?.messages || []).map((message) => String(message.id || "")),
  );
  appState.optimisticMessages = appState.optimisticMessages.filter(
    (message) => !committedIds.has(String(message.id || "")),
  );
}

function markOptimisticMessageFailed(messageId, error) {
  appState.optimisticMessages = appState.optimisticMessages.map((message) => (
    message.id === messageId
      ? {
          ...message,
          metadata: {
            ...(message.metadata || {}),
            deliveryStatus: "send_failed",
            sendError: error,
          },
        }
      : message
  ));
  renderMessages();
}

function resolveMentions(text) {
  return activeMembers()
    .filter((member) => String(text || "").includes(`@${member.name}`))
    .map((member) => member.id);
}

function stageNextScriptMessage() {
  const message = appState.presetMessages[appState.scriptIndex];
  if (!message) {
    elements.messageInput.value = "";
    renderScriptController();
    return;
  }
  const member = activeMembers().find((item) => item.name === message.author);
  if (member) {
    elements.speakerSelect.value = member.id;
    appState.selectedMemberId = member.id;
  }
  elements.messageInput.value = message.text || "";
  elements.messageInput.focus();
  renderMessages();
}

function renderScriptController() {
  const loaded = Boolean(appState.loadedPreset && appState.presetMessages.length);
  elements.scriptController.classList.toggle("hidden", !loaded);
  if (!loaded) return;
  const formationPending = appState.asyncFormationReceipts.length > 0;
  const total = appState.presetMessages.length;
  const index = Math.min(appState.scriptIndex, total);
  const next = appState.presetMessages[index];
  elements.scriptProgress.textContent = `测试对话 ${index}/${total}`;
  elements.scriptProgressBar.style.width = `${total ? (index / total) * 100 : 0}%`;
  elements.nextScriptPreview.textContent = appState.autoRunStatus
    || (appState.autoRunFailure && next
      ? `已暂停 · 第 ${index + 1} 条失败：${appState.autoRunFailure.message}`
      : (next ? `下一句 · ${next.author}：${next.text}` : "全部消息已经发送完成"));
  elements.previousScriptBtn.disabled = (
    formationPending || appState.autoRunning || appState.submitting || index <= 0
  );
  elements.nextScriptBtn.disabled = (
    formationPending || appState.autoRunning || appState.submitting || !next
  );
  elements.sendNextScriptBtn.disabled = (
    formationPending || appState.autoRunning || appState.submitting || !next
  );
  elements.autoRunBtn.disabled = formationPending
    || (appState.submitting && !appState.autoRunning);
  elements.autoRunBtn.textContent = appState.autoRunning
    ? (appState.stopAutoRun ? "正在停止…" : "停止自动运行")
    : (next ? (appState.autoRunFailure ? "从失败处继续" : "自动跑完") : "已完成");
  elements.runModeSelect.disabled = (
    formationPending || appState.autoRunning || appState.submitting
  );
  elements.runModeSelect.value = appState.runMode;
}

async function refreshRuntime({ quiet = false } = {}) {
  if (appState.refreshing || appState.submitting || appState.autoRunning) return;
  appState.refreshing = true;
  try {
    appState.snapshot = await fetchJson(scopedUrl("/api/state"));
    await refreshOutbox();
    renderRuntime();
    setConnection("online");
  } catch (error) {
    setConnection("offline");
    if (!quiet) showToast(`状态刷新失败：${error.message}`, "error");
  } finally {
    appState.refreshing = false;
  }
}

async function refreshOutbox() {
  try {
    // Legacy /api/messages responses contain the engine snapshot but not the
    // outer runtime group envelope. The simulator already owns a stable group
    // key, so an incomplete response must never make durable GM replies vanish.
    const groupKey = appState.snapshot?.group?.groupKey || appState.groupKey;
    if (!groupKey) {
      appState.outboxItems = [];
      return;
    }
    const response = await fetchJson(
      `/api/v1/outbox?channel=im&status=&limit=500&groupKey=${encodeURIComponent(groupKey)}`,
    );
    const byId = new Map(
      appState.outboxItems
        .filter((item) => item?.id)
        .map((item) => [String(item.id), item]),
    );
    (response.items || []).forEach((item) => {
      if (item?.id) byId.set(String(item.id), item);
    });
    appState.outboxItems = [...byId.values()].sort((left, right) => (
      Date.parse(left.createdAt || left.updatedAt || "")
      - Date.parse(right.createdAt || right.updatedAt || "")
    ));
    await hydrateGroupWorkflowArtifacts();
  } catch {
    // A transient relay/API failure must not retract GM messages already shown
    // in the IM timeline. The next successful poll updates their delivery state.
  }
}

async function adoptMessageResponseSnapshot(response) {
  captureGroupWorkflowArtifacts(response);
  const incoming = response?.snapshot;
  if (!incoming || typeof incoming !== "object") {
    appState.snapshot = await fetchJson(scopedUrl("/api/state"));
    return;
  }
  const previous = appState.snapshot || {};
  const previousGroup = previous.group || {};
  const incomingGroup = incoming.group || {};
  appState.snapshot = {
    ...previous,
    ...incoming,
    group: {
      ...previousGroup,
      ...incomingGroup,
    },
  };
}

function shouldEnqueueFormationMessage(text) {
  if (appState.asyncFormationReceipts.length) return true;
  if (appState.formationSession?.status === "awaiting_selection") return false;
  const normalized = String(text || "").trim();
  if (!normalized) return false;
  const explicitGroupRequest = /(?:帮我|请|想|要|需要|准备)?\s*(?:拉|建|创建|组建|组织|召集|成立|组)\s*(?:一个|个|一支|支)?\s*(?:Agent|智能体|AI\s*助手)?\s*(?:群|团队|小组|队伍)/i;
  const agentCollaboration = /(?:Agent|智能体|AI\s*助手).{0,12}(?:搭档|协作|组队|组合|阵容|团队|群|一起)/i;
  const collaborationAgents = /(?:搭档|协作|组队|组合|阵容|团队|群).{0,12}(?:Agent|智能体|AI\s*助手)/i;
  return explicitGroupRequest.test(normalized)
    || agentCollaboration.test(normalized)
    || collaborationAgents.test(normalized);
}

function buildManualAsyncEventPayload(member, message) {
  const group = appState.snapshot?.group || {};
  const runToken = `manual-formation:${message.id}`;
  return {
    schemaVersion: "1.0",
    eventId: `chat-simulator:${runToken}`,
    eventType: "message.created",
    tenantId: group.tenantId || group.tenant_id || "web-chat-simulator",
    platform: group.platform || "gm-chat-simulator",
    conversation: {
      id: group.groupId || group.group_id || appState.groupId,
      name: group.displayName || group.display_name || "独立群聊模拟器",
      conversationType: "group",
      metadata: {
        asyncGroupFormation: true,
        simulatorPresetId: appState.loadedPreset?.id || null,
      },
    },
    messageId: message.id,
    messageVersion: 1,
    sender: memberToApi(member),
    content: {
      contentType: "text",
      text: message.text,
      mentions: resolveMentions(message.text),
      replyToMessageId: message.replyToMessageId || null,
      attachments: [],
      metadata: {
        asyncGroupFormation: true,
      },
    },
    members: activeMembers().map(memberToApi),
    timestamp: message.timestamp || new Date().toISOString(),
    traceId: runToken,
    forceMock: false,
  };
}

function registerPendingFormationReceipt(receipt, message) {
  if (!receipt?.receiptId) {
    throw new Error("异步建群接口没有返回回执编号");
  }
  const record = {
    receiptId: receipt.receiptId,
    groupKey: receipt.groupKey || appState.groupKey,
    messageId: message.id,
    acceptedAt: receipt.acceptedAt || new Date().toISOString(),
    status: receipt.status || "queued",
    error: null,
    message,
  };
  appState.asyncFormationReceipts = [
    ...appState.asyncFormationReceipts.filter(
      (item) => item.receiptId !== record.receiptId,
    ),
    record,
  ];
  persistPendingFormationReceipts();
}

function markOptimisticMessageAccepted(messageId, receiptId) {
  appState.optimisticMessages = appState.optimisticMessages.map((message) => (
    message.id === messageId
      ? {
          ...message,
          metadata: {
            ...(message.metadata || {}),
            optimistic: true,
            deliveryStatus: "accepted",
            asyncReceiptId: receiptId,
          },
        }
      : message
  ));
}

function monitorFormationReceipt(receiptId) {
  if (!receiptId || formationReceiptMonitors.has(receiptId)) return;
  formationReceiptMonitors.add(receiptId);
  void pollFormationReceipt(receiptId).finally(() => {
    formationReceiptMonitors.delete(receiptId);
  });
}

async function pollFormationReceipt(receiptId) {
  const deadline = Date.now() + FORMATION_RECEIPT_TIMEOUT_MS;
  while (Date.now() < deadline) {
    let receipt;
    try {
      receipt = await fetchJson(
        `/api/v1/im/events/${encodeURIComponent(receiptId)}`,
      );
    } catch {
      await delay(1000);
      continue;
    }
    updatePendingFormationReceipt(receipt);
    if (receipt.status === "completed") {
      await completePendingFormationReceipt(receipt);
      return;
    }
    if (["failed", "superseded", "cancelled"].includes(receipt.status)) {
      failPendingFormationReceipt(receipt);
      return;
    }
    await delay(500);
  }
  showToast("建群推荐仍在后台处理中，可稍后刷新页面查看", "error");
}

function updatePendingFormationReceipt(receipt) {
  appState.asyncFormationReceipts = appState.asyncFormationReceipts.map((item) => (
    item.receiptId === receipt.receiptId
      ? {
          ...item,
          status: receipt.status || item.status,
          error: receipt.error || null,
          updatedAt: receipt.updatedAt || new Date().toISOString(),
        }
      : item
  ));
  persistPendingFormationReceipts();
  renderMessages();
}

async function completePendingFormationReceipt(receipt) {
  if (receipt.result) {
    await adoptMessageResponseSnapshot(receipt.result);
  } else {
    appState.snapshot = await fetchJson(scopedUrl("/api/state"));
  }
  await refreshOutbox();
  removePendingFormationReceipt(receipt.receiptId);
  reconcileOptimisticMessages();
  renderRuntime();
  const analysis = receipt.result?.analysis || {};
  const generated = analysis.groupFormation || analysis.group_formation;
  showToast(
    generated ? "Agent 推荐已生成，请选择组队方案" : "后台消息处理完成",
    "success",
  );
}

function failPendingFormationReceipt(receipt) {
  const record = appState.asyncFormationReceipts.find(
    (item) => item.receiptId === receipt.receiptId,
  );
  const error = receipt.error || receipt.fallbackReason || `异步任务状态：${receipt.status}`;
  if (record?.messageId) markOptimisticMessageFailed(record.messageId, error);
  removePendingFormationReceipt(receipt.receiptId);
  showToast(`建群推荐生成失败：${error}`, "error");
}

function removePendingFormationReceipt(receiptId) {
  appState.asyncFormationReceipts = appState.asyncFormationReceipts.filter(
    (item) => item.receiptId !== receiptId,
  );
  persistPendingFormationReceipts();
  updateLocks();
  renderMessages();
}

function pendingFormationReceiptMessage(record) {
  const processing = record.status === "processing";
  return {
    id: `async-formation:${record.receiptId}`,
    author: "GM Agent",
    authorId: "gm-agent",
    authorType: "agent",
    text: processing
      ? "正在理解建群目标并生成 Agent 推荐，完成后会自动更新方案卡片。"
      : "建群请求已受理，正在后台排队生成 Agent 推荐。",
    timestamp: record.acceptedAt,
    replyToMessageId: record.messageId,
    metadata: {
      gmInteraction: true,
      asyncFormationAcknowledgement: true,
      deliveryStatus: record.status,
      asyncReceiptId: record.receiptId,
    },
  };
}

function restorePendingFormationReceipts() {
  let stored = [];
  try {
    stored = JSON.parse(
      window.sessionStorage.getItem(FORMATION_RECEIPT_STORAGE_KEY) || "[]",
    );
  } catch {
    stored = [];
  }
  appState.asyncFormationReceipts = (Array.isArray(stored) ? stored : [])
    .filter((item) => item?.receiptId && item.groupKey === appState.groupKey);
  const committedIds = new Set(
    (appState.snapshot?.messages || []).map((message) => String(message.id || "")),
  );
  appState.asyncFormationReceipts.forEach((record) => {
    if (!record.message || committedIds.has(String(record.messageId || ""))) return;
    appendOptimisticMessage(record.message);
    markOptimisticMessageAccepted(record.messageId, record.receiptId);
  });
}

function persistPendingFormationReceipts() {
  let stored = [];
  try {
    stored = JSON.parse(
      window.sessionStorage.getItem(FORMATION_RECEIPT_STORAGE_KEY) || "[]",
    );
  } catch {
    stored = [];
  }
  const otherGroups = (Array.isArray(stored) ? stored : []).filter(
    (item) => item?.groupKey && item.groupKey !== appState.groupKey,
  );
  try {
    window.sessionStorage.setItem(
      FORMATION_RECEIPT_STORAGE_KEY,
      JSON.stringify([...otherGroups, ...appState.asyncFormationReceipts]),
    );
  } catch {
    // A privacy-restricted browser may disable session storage. The in-memory
    // receipt monitor still completes the current request without blocking chat.
  }
}

function resumePendingFormationReceipts() {
  appState.asyncFormationReceipts.forEach((record) => {
    monitorFormationReceipt(record.receiptId);
  });
}

function captureGroupWorkflowArtifacts(response) {
  const analysis = response?.analysis || response || {};
  const session = analysis.groupFormation || analysis.group_formation;
  const plan = analysis.groupProvisioning || analysis.group_provisioning;
  if (session?.id) appState.formationSession = session;
  if (plan?.id) appState.provisioningPlan = plan;
}

async function hydrateGroupWorkflowArtifacts() {
  const latestFormation = [...appState.outboxItems].reverse().find(
    (item) => item.payload?.groupFormationSession?.sessionId,
  )?.payload?.groupFormationSession;
  const latestProvisioning = [...appState.outboxItems].reverse().find(
    (item) => item.payload?.groupProvisioningPlan?.planId,
  )?.payload?.groupProvisioningPlan;
  const requests = [];
  if (
    latestFormation?.sessionId
    && (
      appState.formationSession?.id !== latestFormation.sessionId
      || Number(appState.formationSession?.revision || 0) < Number(latestFormation.revision || 0)
    )
  ) {
    requests.push(
      fetchJson(`/api/v1/group-formations/${encodeURIComponent(latestFormation.sessionId)}`)
        .then((session) => { appState.formationSession = session; })
        .catch(() => {}),
    );
  }
  if (
    latestProvisioning?.planId
    && (
      appState.provisioningPlan?.id !== latestProvisioning.planId
      || Number(appState.provisioningPlan?.revision || 0) < Number(latestProvisioning.revision || 0)
    )
  ) {
    requests.push(
      fetchJson(`/api/v1/group-provisioning-plans/${encodeURIComponent(latestProvisioning.planId)}`)
        .then((plan) => { appState.provisioningPlan = plan; })
        .catch(() => {}),
    );
  }
  if (requests.length) await Promise.all(requests);
}

async function handleFormationAction(button) {
  if (appState.workflowRequesting || appState.submitting || appState.autoRunning) return;
  const action = button.dataset.formationAction;
  const session = appState.formationSession;
  const replyToMessageId = button.dataset.replyToMessageId || session?.sourceMessageId;
  if (action === "enter") {
    const groupKey = button.dataset.groupKey;
    if (groupKey) window.location.href = `/chat-simulator?groupKey=${encodeURIComponent(groupKey)}`;
    return;
  }
  if (["approve-plan", "retry-plan", "cancel-plan"].includes(action)) {
    await mutateProvisioningPlan(action);
    return;
  }
  if (!session?.id && action !== "enter") {
    showToast("组队会话详情尚未载入，请稍后重试", "error");
    return;
  }
  if (action === "reply") {
    setReplyContext(replyToMessageId, `调整“${session.brief?.groupNameSuggestion || "Agent 组队方案"}”`);
    return;
  }
  const textByAction = {
    select: button.dataset.messageText,
    feedback: button.dataset.messageText,
    confirm: "确认建群",
    cancel: "取消",
    restore: "恢复",
  };
  const text = textByAction[action];
  if (!text) return;
  await sendWorkflowMessage(text, replyToMessageId);
}

async function mutateProvisioningPlan(action) {
  const plan = appState.provisioningPlan;
  const actor = activeMembers().find((item) => item.id === appState.selectedMemberId)
    || activeMembers().find((item) => item.id === plan?.requesterId)
    || firstHumanMember(activeMembers());
  if (!plan?.id || !actor) {
    showToast("建群计划或操作人尚未载入", "error");
    return;
  }
  const operation = {
    "approve-plan": "approve",
    "retry-plan": "execute",
    "cancel-plan": "cancel",
  }[action];
  const permissions = Array.isArray(actor.metadata?.permissions)
    ? actor.metadata.permissions
    : [];
  appState.workflowRequesting = true;
  setBusy(true, action === "approve-plan" ? "正在审批并执行建群…" : "正在更新建群计划…");
  try {
    const updated = await postJson(
      `/api/v1/group-provisioning-plans/${encodeURIComponent(plan.id)}/${operation}`,
      {
        expectedRevision: plan.revision,
        actorId: actor.id,
        actorPermissions: permissions,
        sourceMessageId: `simulator:${operation}:${Date.now()}`,
        ...(action === "approve-plan" ? { executeImmediately: true } : {}),
        ...(action === "cancel-plan" ? { reason: "cancelled_from_chat_simulator" } : {}),
      },
    );
    appState.provisioningPlan = updated;
    appState.messageFeedSignature = "";
    renderMessages({ forceFollow: true });
    showToast(
      updated.status === "active" ? "Agent 群已创建，可以进入新群" : "建群计划已更新",
      "success",
    );
  } catch (error) {
    showToast(`计划操作失败：${error.message}`, "error");
  } finally {
    appState.workflowRequesting = false;
    setBusy(false);
  }
}

async function sendWorkflowMessage(text, replyToMessageId) {
  const session = appState.formationSession;
  const members = activeMembers();
  const member = members.find((item) => item.id === session?.requesterId)
    || firstHumanMember(members);
  if (!member) {
    showToast("当前群没有可用的会话发起人", "error");
    return;
  }
  const payload = buildMessagePayload(member, text, null, { replyToMessageId });
  appState.workflowRequesting = true;
  followLatestMessages();
  appendOptimisticMessage(payload);
  setBusy(true, `正在处理“${text}”…`);
  try {
    const response = await postJson(scopedUrl("/api/messages"), payload);
    await adoptMessageResponseSnapshot(response);
    reconcileOptimisticMessages();
    await refreshOutbox();
    renderRuntime();
    showToast(text === "确认建群" ? "建群请求已处理" : "组队方案已更新", "success");
  } catch (error) {
    markOptimisticMessageFailed(payload.id, error.message);
    showToast(`操作失败：${error.message}`, "error");
  } finally {
    appState.workflowRequesting = false;
    setBusy(false);
  }
}

function setReplyContext(messageId, label) {
  if (!messageId) return;
  appState.replyContext = { messageId, label };
  elements.replyContextLabel.textContent = label;
  elements.replyContext.classList.remove("hidden");
  elements.messageInput.placeholder = "输入人数、预算、联网限制，或指定/排除 Agent…";
  elements.messageInput.focus();
}

function clearReplyContext() {
  appState.replyContext = null;
  elements.replyContext.classList.add("hidden");
  elements.replyContextLabel.textContent = "继续调整 Agent 方案";
  elements.messageInput.placeholder = "输入消息，像真实群聊一样交流…";
}

function renderRuntime() {
  const snapshot = appState.snapshot || {};
  const group = snapshot.group || {};
  const members = runtimeMembers();
  const title = appState.loadedPreset?.title || group.displayName || "WebUI 调试群";
  if (group.model && [...elements.modelSelect.options].some((option) => option.value === group.model)) {
    elements.modelSelect.value = group.model;
  }
  elements.groupTitle.textContent = title;
  elements.groupSubtitle.textContent = `${members.length} 位成员 · ${agentCount(members)} 个 Agent · ${apiModelName(group.model || currentModel())}`;
  const taskCenterUrl = group.groupKey
    ? `/agent-tasks?groupKey=${encodeURIComponent(group.groupKey)}`
    : "/agent-tasks";
  elements.agentTaskCenterRailLink.href = taskCenterUrl;
  elements.agentTaskCenterHeaderLink.href = taskCenterUrl;
  elements.scenarioBannerTitle.textContent = appState.loadedPreset
    ? `正在模拟：${appState.loadedPreset.title}`
    : (appState.selectedPreset ? `已选择：${appState.selectedPreset.title}` : "可以自由发言，也可以从左侧载入测试群");
  elements.scenarioBannerDescription.textContent = appState.loadedPreset
    ? (appState.loadedPreset.description || "测试群设定已载入")
    : (appState.selectedPreset?.description || "载入测试群会清空当前会话，并同步范例中的完整群成员设定。 ");
  ensureSelectedMember(members);
  renderSpeakerSelect(members);
  renderMessages();
  renderGroupContext();
  renderGmContext();
  renderScriptController();
  replyAssistant.update();
}

function renderSpeakerSelect(members) {
  if (!members.length) {
    elements.speakerSelect.innerHTML = '<option value="">暂无成员</option>';
    return;
  }
  const human = members.filter((member) => member.actorType !== "agent");
  const agents = members.filter((member) => member.actorType === "agent");
  elements.speakerSelect.innerHTML = `
    ${human.length ? `<optgroup label="群成员">${human.map(memberOption).join("")}</optgroup>` : ""}
    ${agents.length ? `<optgroup label="Agent">${agents.map(memberOption).join("")}</optgroup>` : ""}
  `;
  if (members.some((member) => member.id === appState.selectedMemberId)) {
    elements.speakerSelect.value = appState.selectedMemberId;
  }
}

function memberOption(member) {
  return `<option value="${escapeHtml(member.id)}">${escapeHtml(member.name)}${member.actorType === "agent" ? " · Agent" : ""}</option>`;
}

function renderMessages({ forceFollow = false } = {}) {
  if (forceFollow) followLatestMessages();
  const shouldFollowLatest = appState.messageAutoFollow;
  const scrollAnchor = shouldFollowLatest ? null : captureMessageScrollAnchor();
  const snapshot = appState.snapshot || {};
  reconcileOptimisticMessages();
  const baseMessages = [
    ...(snapshot.messages || []),
    ...appState.optimisticMessages,
  ];
  const existingIds = new Set(baseMessages.map((message) => String(message.metadata?.outboxId || message.metadata?.outbox_id || "")).filter(Boolean));
  const existingFingerprints = new Set(baseMessages.map(messageFingerprint));
  const durableGmMessages = appState.outboxItems
    .filter((item) => item.payload?.content && !existingIds.has(String(item.id)))
    .map(outboxToMessage)
    .filter((message) => !existingFingerprints.has(messageFingerprint(message)));
  const gmMessages = [
    ...appState.asyncFormationReceipts.map(pendingFormationReceiptMessage),
    ...durableGmMessages,
  ];
  const messages = mergeMessagesForTimeline(baseMessages, gmMessages).slice(-100);
  if (!messages.length) {
    if (appState.messageFeedSignature !== "empty") {
      elements.messageTimeline.innerHTML = `
        <div class="chat-empty">
          <div class="empty-illustration">💬</div>
          <strong>群里还没有消息</strong>
          <span>选择一个测试群，或直接在下方发起对话。</span>
        </div>
      `;
      appState.messageFeedSignature = "empty";
    }
    return;
  }
  const members = runtimeMembers();
  const selected = members.find((member) => member.id === appState.selectedMemberId);
  const firstDate = messages.find((message) => message.timestamp)?.timestamp;
  const feedSignature = messageFeedSignature(messages, members, selected);
  if (
    feedSignature === appState.messageFeedSignature
    && elements.messageTimeline.querySelector(".message-feed")
  ) {
    if (forceFollow) scheduleMessageTimelinePosition(null, true);
    return;
  }
  const feed = ensureMessageTimelineShell(firstDate);
  reconcileMessageRows(feed, messages, members, selected);
  appState.messageFeedSignature = feedSignature;
  scheduleMessageTimelinePosition(scrollAnchor, shouldFollowLatest);
}

function ensureMessageTimelineShell(firstDate) {
  let feed = elements.messageTimeline.querySelector(".message-feed");
  if (!feed) {
    const divider = document.createElement("div");
    divider.className = "day-divider";
    divider.dataset.timelineRole = "day-divider";
    feed = document.createElement("div");
    feed.className = "message-feed";
    elements.messageTimeline.replaceChildren(divider, feed);
  }
  const divider = elements.messageTimeline.querySelector('[data-timeline-role="day-divider"]');
  if (divider) divider.textContent = formatDay(firstDate);

  let notice = elements.messageTimeline.querySelector('[data-timeline-role="system-notice"]');
  if (appState.loadedPreset) {
    if (!notice) {
      notice = document.createElement("div");
      notice.className = "system-notice";
      notice.dataset.timelineRole = "system-notice";
      elements.messageTimeline.insertBefore(notice, feed);
    }
    notice.textContent = `已载入测试群“${appState.loadedPreset.title}”，GM Agent 正在后台观察群聊`;
  } else if (notice) {
    notice.remove();
  }
  return feed;
}

function reconcileMessageRows(feed, messages, members, selected) {
  const existing = new Map(
    [...feed.querySelectorAll(":scope > .message-row[data-message-key]")]
      .map((row) => [row.dataset.messageKey, row]),
  );
  const desiredKeys = new Set(messages.map(messageScrollKey));
  existing.forEach((row, key) => {
    if (!desiredKeys.has(key)) {
      row.remove();
      existing.delete(key);
    }
  });
  const desiredRows = messages.map((message) => {
    const key = messageScrollKey(message);
    const signature = messageRowSignature(message, members, selected);
    const current = existing.get(key);
    if (current?.dataset.renderSignature === signature) return current;
    const template = document.createElement("template");
    template.innerHTML = messageHtml(message, members, selected).trim();
    const row = template.content.firstElementChild;
    row.dataset.renderSignature = signature;
    if (current) current.replaceWith(row);
    return row;
  });
  // Preserve nodes already in the correct position. A new threaded GM reply is
  // inserted beside its source message without detaching the rest of the feed.
  let cursor = feed.firstElementChild;
  desiredRows.forEach((row) => {
    if (cursor === row) {
      cursor = cursor.nextElementSibling;
      return;
    }
    feed.insertBefore(row, cursor);
  });
}

function messageRowSignature(message, members, selected) {
  const member = members.find((item) => (
    item.id === (message.authorId || message.author_id) || item.name === message.author
  ));
  return JSON.stringify([
    messageScrollKey(message),
    message.author,
    message.authorId || message.author_id,
    message.authorType || message.author_type,
    message.text,
    message.timestamp,
    message.replyToMessageId,
    Boolean(message.metadata?.gmInteraction),
    message.metadata?.deliveryStatus,
    workflowRenderSignature(),
    member?.id,
    member?.actorType,
    Boolean(member?.decisionAuthority),
    selected?.id,
  ]);
}

function isMessageTimelineNearBottom() {
  const timeline = elements.messageTimeline;
  return (
    timeline.scrollHeight
    - timeline.scrollTop
    - timeline.clientHeight
  ) <= MESSAGE_BOTTOM_THRESHOLD_PX;
}

function followLatestMessages() {
  appState.messageAutoFollow = true;
}

function captureMessageScrollAnchor() {
  const timeline = elements.messageTimeline;
  const timelineTop = timeline.getBoundingClientRect().top;
  const rows = [...timeline.querySelectorAll(".message-row[data-message-key]")];
  const anchorRow = rows.find((row) => row.getBoundingClientRect().bottom > timelineTop + 1);
  return {
    key: anchorRow?.dataset.messageKey || "",
    offsetTop: anchorRow ? anchorRow.getBoundingClientRect().top - timelineTop : 0,
    scrollTop: timeline.scrollTop,
  };
}

function scheduleMessageTimelinePosition(anchor, shouldFollowLatest) {
  appState.messageRenderVersion += 1;
  const renderVersion = appState.messageRenderVersion;
  window.requestAnimationFrame(() => {
    if (renderVersion !== appState.messageRenderVersion) return;
    const timeline = elements.messageTimeline;
    if (shouldFollowLatest) {
      timeline.scrollTop = timeline.scrollHeight;
      return;
    }
    const anchorRow = anchor?.key
      ? [...timeline.querySelectorAll(".message-row[data-message-key]")]
        .find((row) => row.dataset.messageKey === anchor.key)
      : null;
    if (anchorRow) {
      const currentOffset = anchorRow.getBoundingClientRect().top - timeline.getBoundingClientRect().top;
      timeline.scrollTop += currentOffset - anchor.offsetTop;
      return;
    }
    const maximumScrollTop = Math.max(0, timeline.scrollHeight - timeline.clientHeight);
    timeline.scrollTop = Math.min(anchor?.scrollTop || 0, maximumScrollTop);
  });
}

function messageFeedSignature(messages, members, selected) {
  return JSON.stringify({
    presetId: appState.loadedPreset?.id || "",
    selectedMemberId: selected?.id || "",
    members: members.map((member) => [
      member.id,
      member.name,
      member.actorType,
      Boolean(member.decisionAuthority),
    ]),
    messages: messages.map((message) => [
      messageScrollKey(message),
      message.author,
      message.authorId || message.author_id,
      message.authorType || message.author_type,
      message.text,
      message.timestamp,
      message.replyToMessageId,
      Boolean(message.metadata?.gmInteraction),
      message.metadata?.deliveryStatus,
      message.metadata?.formationContext,
      message.metadata?.provisioningContext,
    ]),
    workflow: workflowRenderSignature(),
  });
}

function messageScrollKey(message) {
  return String(
    message.id
    || `${message.timestamp || ""}\u241f${message.author || ""}\u241f${message.text || ""}`,
  );
}

function messageHtml(message, members, selected) {
  const member = members.find((item) => (
    item.id === (message.authorId || message.author_id) || item.name === message.author
  ));
  const isGm = Boolean(message.metadata?.gmInteraction) || message.author === "GM Agent";
  const actorType = isGm ? "agent" : (member?.actorType || message.authorType || message.author_type || "human");
  const self = Boolean(selected && !isGm && (selected.id === member?.id || selected.name === message.author));
  const colors = avatarColors(member?.id || message.author || "member");
  const delivery = message.metadata?.deliveryStatus;
  const deliveryClass = delivery ? `delivery-${String(delivery).replaceAll("_", "-")}` : "";
  return `
    <article class="message-row ${self ? "self" : ""} ${actorType === "agent" ? "agent" : ""} ${deliveryClass}" data-message-key="${escapeHtml(messageScrollKey(message))}">
      <div class="message-avatar ${actorType === "agent" ? "agent" : ""}" style="--avatar-a:${colors[0]};--avatar-b:${colors[1]}">${escapeHtml(initials(message.author || member?.name || "?"))}</div>
      <div class="message-copy">
        <div class="message-meta">
          <span class="message-author">${escapeHtml(message.author || member?.name || "匿名成员")}</span>
          ${member?.decisionAuthority ? '<span class="authority-badge">决策人</span>' : ""}
          ${actorType === "agent" ? `<span class="agent-badge">${isGm ? "GM 主动回复" : "Agent"}</span>` : ""}
          ${delivery ? `<span class="delivery-badge">${escapeHtml(deliveryLabel(delivery))}</span>` : ""}
          <time>${escapeHtml(formatTime(message.timestamp))}</time>
        </div>
        <div class="message-bubble">${renderMessageText(message.text || "")}</div>
        ${workflowCardHtml(message)}
        ${message.replyToMessageId ? `<div class="reply-line">回复消息 ${escapeHtml(message.replyToMessageId)}</div>` : ""}
      </div>
    </article>
  `;
}

function workflowRenderSignature() {
  const session = appState.formationSession;
  const plan = appState.provisioningPlan;
  return JSON.stringify([
    session?.id,
    session?.revision,
    session?.status,
    session?.selectedRecommendationId,
    plan?.id,
    plan?.revision,
    plan?.status,
    plan?.groupKey,
    appState.workflowRequesting,
  ]);
}

function workflowCardHtml(message) {
  if (!message.metadata?.gmInteraction) return "";
  const provisioningContext = message.metadata?.provisioningContext;
  if (
    provisioningContext?.planId
    && isLatestWorkflowMessage(message, "provisioning", provisioningContext.planId)
  ) {
    return provisioningPlanCardHtml(provisioningContext);
  }
  const formationContext = message.metadata?.formationContext;
  if (
    formationContext?.sessionId
    && isLatestWorkflowMessage(message, "formation", formationContext.sessionId)
  ) {
    return formationSessionCardHtml(formationContext);
  }
  return "";
}

function isLatestWorkflowMessage(message, kind, id) {
  const field = kind === "provisioning" ? "groupProvisioningPlan" : "groupFormationSession";
  const idField = kind === "provisioning" ? "planId" : "sessionId";
  const latest = [...appState.outboxItems].reverse().find(
    (item) => item.payload?.[field]?.[idField] === id,
  );
  return Boolean(latest && String(latest.id) === String(message.metadata?.outboxId));
}

function formationSessionCardHtml(context) {
  const session = appState.formationSession;
  if (!session || session.id !== context.sessionId) {
    return workflowLoadingCardHtml("正在载入 Agent 组队方案…");
  }
  const recommendation = session.currentRecommendation || {};
  const teams = recommendation.recommendations || [];
  const selectedTeam = teams.find((team) => team.id === session.selectedRecommendationId);
  const constraints = session.brief?.constraints || {};
  const interpretationTrace = session.brief?.interpretationTrace || {};
  const parserLabel = interpretationTrace.mode === "deterministic_fallback"
    ? "LLM 降级 · 规则兜底"
    : interpretationTrace.mode === "deterministic"
      && session.brief?.extractionMode === "structured_llm"
      ? "混合解析 · 本轮规则"
      : session.brief?.extractionMode === "structured_llm"
        ? "LLM 语义增强"
        : "规则解析";
  const llmTraceTags = [];
  if (interpretationTrace.latencyMs != null) {
    llmTraceTags.push(`LLM ${Number(interpretationTrace.latencyMs).toLocaleString()} ms`);
  }
  if (Number(interpretationTrace.attemptCount || 0) > 0) {
    llmTraceTags.push(`${interpretationTrace.attemptCount} 次模型请求`);
  }
  if (interpretationTrace.totalTokens != null) {
    llmTraceTags.push(`${Number(interpretationTrace.totalTokens).toLocaleString()} tokens`);
  } else if (interpretationTrace.requestCharacterCount != null) {
    llmTraceTags.push(`请求 ${Math.round(Number(interpretationTrace.requestCharacterCount) / 100) / 10}k 字符`);
  }
  const statusLabels = {
    awaiting_selection: "待选择",
    selected: "已选择",
    cancelled: "已取消",
    expired: "已过期",
  };
  const constraintTags = [
    Number(constraints.minAgents || 1) > 1
      ? `${constraints.minAgents}–${constraints.maxAgents || constraints.minAgents} 个 Agent`
      : `最多 ${constraints.maxAgents || "—"} 个 Agent`,
    constraints.maxEstimatedCost == null
      ? "预算不限"
      : `预算 ≤ ${constraints.maxEstimatedCost} ${constraints.currency || "CNY"}`,
    networkAccessLabel(constraints.networkAccess),
    dataClassificationLabel(constraints.dataClassification),
    optimizationLabel(session.brief?.optimizationPreference),
    parserLabel,
    ...llmTraceTags,
  ];
  let body = "";
  if (session.status === "awaiting_selection") {
    body = `
      <div class="formation-team-list">
        ${teams.map((team, index) => formationTeamHtml(team, index, session)).join("")}
      </div>
      <div class="formation-quick-actions" aria-label="快捷调整组队条件">
        ${workflowActionButton("feedback", "更多方案", session.sourceMessageId, "再给我更多方案", "quiet")}
        ${workflowActionButton("feedback", "更多 Agent", session.sourceMessageId, "加入更多的 Agent", "quiet")}
        ${workflowActionButton("feedback", "换一批", session.sourceMessageId, "换一批方案", "quiet")}
        ${workflowActionButton("feedback", "最多 2 个", session.sourceMessageId, "最多两个", "quiet")}
        ${workflowActionButton("feedback", "不要联网", session.sourceMessageId, "不要联网", "quiet")}
        ${workflowActionButton("feedback", "成本优先", session.sourceMessageId, "成本优先", "quiet")}
        ${workflowActionButton("reply", "自定义调整…", session.sourceMessageId, "", "quiet")}
        ${workflowActionButton("cancel", "取消组队", session.sourceMessageId, "", "danger")}
      </div>
    `;
  } else if (session.status === "selected") {
    const activePlan = appState.provisioningPlan?.sessionId === session.id
      ? appState.provisioningPlan
      : null;
    body = `
      <div class="formation-selection-summary">
        <span class="formation-selection-icon">✓</span>
        <div>
          <strong>${escapeHtml(selectedTeam?.agents?.map((agent) => agent.displayName).join("、") || session.selectedAgentIds?.join("、") || "已选方案")}</strong>
          <p>${escapeHtml(selectedTeam?.explanation || "已锁定当前 Agent 成员，可确认建群或继续调整。")}</p>
        </div>
      </div>
      <div class="formation-card-actions">
        ${activePlan?.status === "active"
          ? '<span class="formation-linked-plan">已完成建群，请使用建群结果卡片进入</span>'
          : (activePlan
            ? `<span class="formation-linked-plan">建群计划：${escapeHtml(activePlan.status)}</span>`
            : `
              ${workflowActionButton("reply", "继续调整", session.sourceMessageId, "", "quiet")}
              ${workflowActionButton("cancel", "取消", session.sourceMessageId, "", "danger")}
              ${workflowActionButton("confirm", "确认建群", session.sourceMessageId, "", "primary")}
            `)}
      </div>
    `;
  } else {
    body = `
      <div class="formation-empty-state">
        <strong>${session.status === "expired" ? "组队会话已经过期" : "本次组队已取消"}</strong>
        <span>恢复后会回到方案选择状态，并保留此前的约束。</span>
      </div>
      <div class="formation-card-actions">
        ${workflowActionButton("restore", "恢复组队", session.sourceMessageId, "", "primary")}
      </div>
    `;
  }
  return `
    <section class="formation-card" data-workflow-session-id="${escapeHtml(session.id)}">
      <header class="formation-card-header">
        <div>
          <span class="formation-kicker">GM AGENT · 智能组队</span>
          <strong>${escapeHtml(session.brief?.groupNameSuggestion || "Agent 协作群")}</strong>
        </div>
        <span class="formation-status ${escapeHtml(session.status)}">${escapeHtml(statusLabels[session.status] || session.status)}</span>
      </header>
      <p class="formation-purpose">${escapeHtml(session.brief?.goal || session.rawPurpose || "")}</p>
      <div class="formation-constraints">${constraintTags.map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}</div>
      ${body}
      <footer class="formation-card-footer">
        <span>会话 ${escapeHtml(shortIdentifier(session.id))}</span>
        <span>方案版本 ${escapeHtml(session.recommendationRevision || 1)} · 修订 ${escapeHtml(session.revision)}</span>
      </footer>
    </section>
  `;
}

function formationTeamHtml(team, index, session) {
  const gaps = team.missingRequiredCapabilities || [];
  const complete = gaps.length === 0;
  const selected = session.selectedRecommendationId === team.id;
  const labels = { compact: "精简", balanced: "均衡", enhanced: "增强", alternative: "备选", partial: "部分覆盖" };
  const selectionMessages = ["选第一个方案", "选第二个方案", "选第三个方案", "选第四个方案", "选第五个方案"];
  return `
    <article class="formation-team ${selected ? "selected" : ""} ${complete ? "" : "incomplete"}">
      <div class="formation-team-heading">
        <div>
          <span class="formation-team-index">${index + 1}</span>
          <strong>${escapeHtml(labels[team.label] || team.label || `方案 ${index + 1}`)}方案</strong>
        </div>
        <span class="formation-score">${escapeHtml(Math.round(Number(team.score || 0)))} 分</span>
      </div>
      <div class="formation-agent-list">
        ${(team.agents || []).map((agent) => `
          <span class="formation-agent-chip" title="${escapeHtml((agent.roles || []).join("、"))}">
            <b>${escapeHtml(initials(agent.displayName))}</b>${escapeHtml(agent.displayName)}
          </span>
        `).join("")}
      </div>
      <div class="formation-team-metrics">
        <span>能力覆盖 ${escapeHtml(`${Math.round(Number(team.requiredCoverage || 0) * 100)}%`)}</span>
        <span>预计 ${escapeHtml(team.estimatedCost ?? 0)} ${escapeHtml(team.currency || "CNY")}</span>
        ${gaps.length ? `<span class="formation-gap">缺少 ${escapeHtml(gaps.join("、"))}</span>` : ""}
      </div>
      <p>${escapeHtml(team.explanation || "")}</p>
      <button
        type="button"
        class="formation-action primary"
        data-formation-action="select"
        data-message-text="${escapeHtml(selectionMessages[index] || `选择第 ${index + 1} 个方案`)}"
        data-reply-to-message-id="${escapeHtml(session.sourceMessageId || "")}"
        data-unavailable="${complete && !selected ? "false" : "true"}"
        ${complete && !selected && !appState.workflowRequesting ? "" : "disabled"}
      >${selected ? "已选择" : (complete ? "选择此方案" : "能力不完整")}</button>
    </article>
  `;
}

function provisioningPlanCardHtml(context) {
  const plan = appState.provisioningPlan;
  if (!plan || plan.id !== context.planId) {
    return workflowLoadingCardHtml("正在载入建群计划…");
  }
  const statusLabels = {
    pending_approval: "等待审批",
    approved: "已批准",
    provisioning: "创建中",
    active: "已建群",
    failed: "执行失败",
    cancelled: "已取消",
  };
  const executionSteps = (plan.steps || []).filter((step) => step.name !== "compensate_external_group");
  const succeeded = executionSteps.filter((step) => step.status === "succeeded").length;
  const selectedTeam = (
    appState.formationSession?.currentRecommendation?.recommendations || []
  ).find((team) => team.id === plan.selectedRecommendationId);
  const agentNames = selectedTeam?.agents?.map((agent) => agent.displayName)
    || plan.selectedAgentIds
    || [];
  const actor = activeMembers().find((item) => item.id === appState.selectedMemberId);
  const permissions = Array.isArray(actor?.metadata?.permissions) ? actor.metadata.permissions : [];
  const canApprove = plan.status === "pending_approval" && (
    (!plan.requiredApprovalPermission && actor?.id === plan.requesterId)
    || permissions.includes(plan.requiredApprovalPermission)
  );
  let callout = "";
  let actions = "";
  if (plan.status === "active") {
    callout = `
      <div class="provisioning-success">
        <span>✓</span>
        <div><strong>Agent 群已准备好</strong><p>成员和组队上下文已写入独立群运行时。</p></div>
      </div>`;
    actions = workflowEnterButton(plan.groupKey);
  } else if (plan.status === "pending_approval") {
    callout = `
      <div class="provisioning-callout ${plan.highRisk ? "risk" : ""}">
        <strong>${plan.highRisk ? "高风险审批检查" : "等待发起人确认"}</strong>
        <p>${escapeHtml((plan.riskReasons || []).join("、") || "未发现额外高风险项")}</p>
        ${plan.requiredApprovalPermission ? `<code>${escapeHtml(plan.requiredApprovalPermission)}</code>` : ""}
      </div>`;
    actions = `
      ${canApprove ? workflowActionButton("approve-plan", "审批并创建", "", "", "primary") : ""}
      ${workflowActionButton("cancel-plan", "取消计划", "", "", "danger")}
    `;
  } else if (plan.status === "failed") {
    callout = `<div class="provisioning-callout risk"><strong>失败后已执行补偿</strong><p>${escapeHtml(plan.lastError || "未知错误")}</p></div>`;
    actions = `
      ${workflowActionButton("retry-plan", "重试建群", "", "", "primary")}
      ${workflowActionButton("cancel-plan", "取消计划", "", "", "danger")}
    `;
  } else if (plan.status === "cancelled") {
    callout = '<div class="provisioning-callout"><strong>计划已取消</strong><p>未创建新的 Agent 群。</p></div>';
  } else {
    callout = `<div class="provisioning-callout"><strong>建群正在处理</strong><p>已完成 ${succeeded}/${executionSteps.length} 个执行步骤。</p></div>`;
  }
  return `
    <section class="formation-card provisioning-card" data-provisioning-plan-id="${escapeHtml(plan.id)}">
      <header class="formation-card-header">
        <div>
          <span class="formation-kicker">GM AGENT · 受控建群</span>
          <strong>${escapeHtml(plan.displayName)}</strong>
        </div>
        <span class="formation-status ${escapeHtml(plan.status)}">${escapeHtml(statusLabels[plan.status] || plan.status)}</span>
      </header>
      <div class="formation-agent-list">
        ${agentNames.map((name) => `<span class="formation-agent-chip"><b>${escapeHtml(initials(name))}</b>${escapeHtml(name)}</span>`).join("")}
      </div>
      <div class="provisioning-progress" aria-label="建群步骤进度">
        ${executionSteps.map((step) => `<span class="${escapeHtml(step.status)}" title="${escapeHtml(provisioningStepLabel(step.name))}"></span>`).join("")}
      </div>
      ${callout}
      ${actions ? `<div class="formation-card-actions">${actions}</div>` : ""}
      <footer class="formation-card-footer">
        <span>计划 ${escapeHtml(shortIdentifier(plan.id))}</span>
        <span>${escapeHtml(plan.adapterName)} · 尝试 ${escapeHtml(plan.attempts)}</span>
      </footer>
    </section>
  `;
}

function workflowLoadingCardHtml(text) {
  return `<section class="formation-card loading"><span class="workflow-spinner"></span>${escapeHtml(text)}</section>`;
}

function workflowActionButton(action, label, replyToMessageId = "", messageText = "", tone = "quiet") {
  return `
    <button
      type="button"
      class="formation-action ${escapeHtml(tone)}"
      data-formation-action="${escapeHtml(action)}"
      data-reply-to-message-id="${escapeHtml(replyToMessageId || "")}"
      data-message-text="${escapeHtml(messageText || "")}"
      ${appState.workflowRequesting ? "disabled" : ""}
    >${escapeHtml(label)}</button>
  `;
}

function workflowEnterButton(groupKey) {
  if (!groupKey) return "";
  return `<button type="button" class="formation-action primary enter" data-formation-action="enter" data-group-key="${escapeHtml(groupKey)}">进入新群 →</button>`;
}

function networkAccessLabel(value) {
  return { forbidden: "禁止联网", required: "必须联网", allowed: "允许联网", unspecified: "联网未限定" }[value] || "联网未限定";
}

function dataClassificationLabel(value) {
  return { public: "公开数据", internal: "内部数据", confidential: "机密数据", restricted: "受限数据" }[value] || "内部数据";
}

function optimizationLabel(value) {
  return { balanced: "均衡优先", cost: "成本优先", quality: "质量优先", speed: "速度优先" }[value] || "均衡优先";
}

function provisioningStepLabel(value) {
  return {
    create_external_group: "创建外部群",
    add_agents: "邀请 Agent",
    send_welcome: "发送欢迎语",
    register_runtime_group: "登记运行时",
  }[value] || value;
}

function shortIdentifier(value) {
  const normalized = String(value || "");
  return normalized.length > 14 ? `${normalized.slice(0, 8)}…${normalized.slice(-4)}` : normalized;
}

function renderGroupContext() {
  const preset = appState.selectedPreset;
  const group = appState.snapshot?.group || {};
  const previewMembers = preset ? appState.presetMembers : runtimeMembers();
  const title = preset?.title || appState.loadedPreset?.title || group.displayName || "WebUI 调试群";
  const description = preset?.description || group.profileDescription || "自由群聊运行时，可直接输入消息进行意图识别。";
  const tags = preset?.tags || [];
  elements.contextGroupTitle.textContent = title;
  elements.contextGroupDescription.textContent = description;
  elements.contextGroupAvatar.textContent = groupInitial(title);
  elements.contextTags.innerHTML = tags.slice(0, 8).map((tag) => `<span class="tag">${escapeHtml(tag)}</span>`).join("");
  elements.memberCount.textContent = `${previewMembers.length} 位`;
  if (!previewMembers.length) {
    elements.memberList.innerHTML = '<div class="context-empty">这个测试群暂未提供成员设定。</div>';
    return;
  }
  elements.memberList.innerHTML = previewMembers.map((member) => {
    const capabilityNames = member.capabilities.map((item) => item.name || item.id).filter(Boolean);
    const subtitle = capabilityNames.length
      ? capabilityNames.slice(0, 2).join("、")
      : (member.title || member.role || "群成员");
    return `
      <div class="member-card ${member.actorType === "agent" ? "agent" : ""}" title="${escapeHtml(capabilityNames.join("、"))}">
        <span class="member-card-avatar">${escapeHtml(initials(member.name))}</span>
        <span class="member-card-copy">
          <strong>${escapeHtml(member.name)}</strong>
          <small>${escapeHtml(subtitle)}${member.decisionAuthority ? " · 决策人" : ""}</small>
        </span>
        <span class="member-kind ${member.actorType === "agent" ? "agent" : ""}">${member.actorType === "agent" ? "Agent" : "成员"}</span>
      </div>
    `;
  }).join("");
}

function renderGmContext() {
  const snapshot = appState.snapshot || {};
  const metrics = snapshot.metrics || {};
  const llmCalls = snapshot.llmCalls || snapshot.llm_calls || [];
  const tasks = snapshot.tasks || [];
  const candidates = snapshot.candidates || [];
  const agentTasks = snapshot.agentTasks || snapshot.agent_tasks || [];
  const decisions = snapshot.decisions || [];
  const batches = snapshot.processingBatches || [];
  const taskOutbox = snapshot.integration?.outbox?.task || {};
  const pendingTaskOutbox = Number(taskOutbox.pending || 0) + Number(taskOutbox.delivering || 0);
  const formationSession = appState.formationSession;
  const provisioningPlan = appState.provisioningPlan;
  const providerCallCount = llmCalls.reduce(
    (total, call) => total + recordedProviderCallCount(call),
    0,
  );
  elements.runtimeMetrics.innerHTML = [
    ["群消息", metrics.totalMessages ?? (snapshot.messages || []).length],
    ["已分析", metrics.analyzedMessages ?? llmCalls.length],
    ["意图轨迹", candidates.length],
    ["Agent 任务", agentTasks.length],
    ["合并批次", batches.length],
    ["任务待消费", pendingTaskOutbox],
  ].map(([label, value]) => `<div class="metric-box"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`).join("");

  const intentItems = [
    ...(provisioningPlan ? [{
      kind: "建群计划",
      title: provisioningPlan.displayName,
      status: provisioningPlan.status,
      text: provisioningPlan.status === "active"
        ? `新群 ${provisioningPlan.groupKey}`
        : ((provisioningPlan.riskReasons || []).join("、") || "等待受控执行"),
    }] : []),
    ...(formationSession ? [{
      kind: "Agent 组队",
      title: formationSession.brief?.groupNameSuggestion,
      status: formationSession.status,
      text: formationSession.brief?.goal || formationSession.rawPurpose,
    }] : []),
    ...agentTasks.map((task) => ({ kind: "Agent 任务", title: task.task_title || task.title, status: task.status, text: task.planning_error || task.objective || task.deliverable })),
    ...tasks.map((task) => ({ kind: "正式任务", title: task.title, status: task.status, text: task.objective || task.summary })),
    ...candidates.map((candidate) => ({ kind: "意图轨迹", title: candidate.title || candidate.event?.task_title, status: candidate.status, text: candidate.event?.objective || candidate.reason })),
  ].slice(0, 6);
  elements.intentCount.textContent = String(intentItems.length);
  elements.intentSummary.innerHTML = intentItems.length
    ? intentItems.map((item) => `
        <div class="summary-card">
          <div class="summary-card-header"><strong>${escapeHtml(item.title || item.kind)}</strong><span class="status-chip">${escapeHtml(item.status || item.kind)}</span></div>
          <p>${escapeHtml(item.text || "暂无摘要")}</p>
        </div>
      `).join("")
    : '<div class="context-empty">当前还没有形成意图轨迹或任务。</div>';

  const latest = decisions[decisions.length - 1];
  elements.latestDecisionTime.textContent = latest ? formatTime(latest.at || latest.timestamp) : "—";
  const effectiveAction = latest?.effective_action || latest?.effectiveAction || latest?.gm_agent_decision?.action || latest?.action;
  elements.latestDecision.innerHTML = latest
    ? `<div class="summary-card"><strong class="decision-action">${escapeHtml(actionLabel(effectiveAction))}</strong><p class="decision-reason">${escapeHtml(latest.reason || latest.gm_agent_decision?.reason || "模型已完成本轮判断")}</p></div>`
    : '<div class="context-empty">发送消息后显示 GM Agent 的最近决策。</div>';

  elements.llmCallCount.textContent = `${providerCallCount} 次`;
  elements.llmSummary.innerHTML = llmCalls.length
    ? [...llmCalls].reverse().slice(0, 4).map((call) => {
        const usage = call.usage || {};
        const latency = call.latency_ms ?? call.latencyMs;
        const attempts = recordedProviderCallCount(call);
        return `<div class="llm-line"><strong>${escapeHtml(call.model || call.provider || "LLM")}</strong><strong>${escapeHtml(latency === undefined ? "—" : `${latency}ms`)}</strong><span>${escapeHtml(`${call.provider || "provider"} · ${attempts} 次请求`)}</span><span>${escapeHtml(`${usage.total_tokens || usage.totalTokens || 0} tokens`)}</span></div>`;
      }).join("")
    : '<div class="context-empty">当前会话还没有实际 LLM 调用。</div>';
}

function recordedProviderCallCount(call) {
  if (call.provider_call_count !== undefined && call.provider_call_count !== null) {
    return Number(call.provider_call_count) || 0;
  }
  if (call.providerCallCount !== undefined && call.providerCallCount !== null) {
    return Number(call.providerCallCount) || 0;
  }
  if (call.attempt_count !== undefined && call.attempt_count !== null) {
    return Number(call.attempt_count) || 0;
  }
  if (call.attemptCount !== undefined && call.attemptCount !== null) {
    return Number(call.attemptCount) || 0;
  }
  return call.batch_shared_call || call.batchSharedCall ? 0 : 1;
}

function renderMentionMenu() {
  const members = activeMembers();
  elements.memberMentionMenu.innerHTML = members.length
    ? members.map((member) => `
        <button class="mention-option" type="button" data-mention-id="${escapeHtml(member.id)}">
          <span>${escapeHtml(initials(member.name))}</span>
          <div><strong>${escapeHtml(member.name)}</strong><small>${escapeHtml(member.actorType === "agent" ? "Agent" : member.title)}</small></div>
        </button>
      `).join("")
    : '<div class="context-empty">当前群没有成员</div>';
}

function showContextPanel(panel) {
  elements.contextTabs.forEach((button) => {
    const active = button.dataset.panel === panel;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  });
  elements.groupContextPanel.classList.toggle("hidden", panel !== "group");
  elements.gmContextPanel.classList.toggle("hidden", panel !== "gm");
}

function setBusy(busy, hint = "") {
  appState.submitting = busy;
  elements.sendMessageBtn.textContent = busy ? "识别中…" : "发送";
  elements.scenarioBanner.dataset.busy = String(busy);
  if (busy && hint) elements.scenarioBannerDescription.textContent = hint;
  updateLocks();
}

function updateLocks() {
  const locked = appState.submitting || appState.autoRunning;
  const configurationLocked = locked || appState.asyncFormationReceipts.length > 0;
  elements.loadConversationBtn.disabled = configurationLocked || !appState.selectedPreset;
  elements.resetConversationBtn.disabled = configurationLocked;
  elements.applyModelBtn.disabled = configurationLocked;
  elements.modelSelect.disabled = configurationLocked;
  elements.runModeSelect.disabled = configurationLocked;
  elements.speakerSelect.disabled = configurationLocked;
  elements.messageInput.disabled = locked;
  elements.sendMessageBtn.disabled = locked;
  elements.clearReplyContextBtn.disabled = locked;
  elements.refreshCatalogBtn.disabled = locked;
  elements.sourceTabs.forEach((button) => { button.disabled = configurationLocked; });
  elements.messageTimeline.querySelectorAll(".formation-action").forEach((button) => {
    button.disabled = locked || appState.workflowRequesting || button.dataset.unavailable === "true";
  });
  renderScriptController();
}

function runtimeMembers() {
  const snapshot = appState.snapshot || {};
  const source = snapshot.groupMembers || snapshot.group_members || snapshot.group?.members || [];
  return source.map(normalizeMember).filter((member) => member.id);
}

function activeMembers() {
  if (appState.loadedPreset) return runtimeMembers();
  return runtimeMembers().length ? runtimeMembers() : appState.presetMembers;
}

function normalizeMember(member = {}) {
  const metadata = member.metadata || {};
  const roles = member.roles || [];
  const capabilities = metadata.capabilities || member.capabilities || [];
  return {
    id: String(member.id || member.user_id || member.name || member.displayName || ""),
    name: String(member.name || member.displayName || member.display_name || member.id || "未命名成员"),
    actorType: member.actorType || member.actor_type || "human",
    role: metadata.role || member.role || roles[0] || "member",
    title: metadata.title || member.title || metadata.role || member.role || roles[0] || "群成员",
    decisionAuthority: Boolean(member.decisionAuthority || member.decision_authority || metadata.decision_authority),
    roles,
    capabilities: Array.isArray(capabilities) ? capabilities : [],
    metadata,
  };
}

function memberToApi(member) {
  return {
    id: member.id,
    displayName: member.name,
    actorType: member.actorType,
    roles: member.roles?.length ? member.roles : [member.role],
    metadata: member.metadata || { role: member.role },
  };
}

function ensureSelectedMember(members) {
  if (members.some((member) => member.id === appState.selectedMemberId)) return;
  appState.selectedMemberId = firstHumanMember(members)?.id || members[0]?.id || "";
}

function firstHumanMember(members) {
  return members.find((member) => member.actorType !== "agent");
}

function agentCount(members) {
  return members.filter((member) => member.actorType === "agent").length;
}

function outboxToMessage(item) {
  const payload = item.payload || {};
  return {
    id: `im:${item.id}`,
    author: "GM Agent",
    authorId: "gm-agent",
    authorType: "agent",
    text: payload.content || "",
    timestamp: item.createdAt || item.updatedAt,
    replyToMessageId: payload.replyToMessageId || payload.sourceMessageId,
    metadata: {
      gmInteraction: true,
      outboxId: item.id,
      sourceMessageId: payload.sourceMessageId,
      interactionType: payload.interactionType,
      mode: payload.mode,
      targetScope: payload.targetScope,
      deliveryStatus: item.status,
      formationContext: payload.groupFormationSession || null,
      provisioningContext: payload.groupProvisioningPlan || null,
    },
  };
}

function mergeMessagesForTimeline(baseMessages, gmMessages) {
  // The snapshot order is the authoritative IM ingestion order. Preset messages
  // may carry scripted timestamps while GM replies use wall-clock timestamps, so
  // sorting both collections by time would move every reply to the end.
  const sourceIds = new Set(baseMessages.map((message) => String(message.id || "")));
  const repliesBySource = new Map();
  const unthreadedReplies = [];
  [...gmMessages].sort(compareMessages).forEach((message) => {
    const sourceId = String(message.replyToMessageId || message.metadata?.sourceMessageId || "");
    if (!sourceId || !sourceIds.has(sourceId)) {
      unthreadedReplies.push(message);
      return;
    }
    const replies = repliesBySource.get(sourceId) || [];
    replies.push(message);
    repliesBySource.set(sourceId, replies);
  });

  const merged = [];
  baseMessages.forEach((message) => {
    merged.push(message);
    merged.push(...(repliesBySource.get(String(message.id || "")) || []));
  });
  merged.push(...unthreadedReplies);
  return merged;
}

function compareMessages(left, right) {
  const leftTime = Date.parse(left.timestamp || "");
  const rightTime = Date.parse(right.timestamp || "");
  if (Number.isFinite(leftTime) && Number.isFinite(rightTime) && leftTime !== rightTime) return leftTime - rightTime;
  return String(left.id || "").localeCompare(String(right.id || ""));
}

function messageFingerprint(message) {
  return `${String(message.text || "").trim()}|${String(message.replyToMessageId || message.metadata?.sourceMessageId || "")}`;
}

function renderMessageText(text) {
  let html = escapeHtml(text);
  activeMembers().forEach((member) => {
    const token = escapeHtml(`@${member.name}`);
    html = html.split(token).join(`<mark>${token}</mark>`);
  });
  return html;
}

function insertAtCursor(text) {
  const input = elements.messageInput;
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? start;
  input.value = `${input.value.slice(0, start)}${text}${input.value.slice(end)}`;
  input.focus();
  input.setSelectionRange(start + text.length, start + text.length);
}

function actionLabel(action) {
  const labels = {
    silence: "静默观察",
    hold: "继续观察",
    ask_clarification: "向群内追问",
    private_confirm: "私下确认",
    group_sync: "群内同步",
    update_task: "更新任务",
    create_agent_task: "创建 Agent 任务",
    suggest_agent_task: "建议 Agent 任务",
    risk_reminder: "主动风险提醒",
    escalate: "升级处理",
  };
  return labels[action] || action || "已完成判断";
}

function deliveryLabel(status) {
  return ({ sending: "发送中", accepted: "已受理", queued: "后台排队中", processing: "正在生成推荐", completed: "已完成", send_failed: "发送失败", pending: "待投递", delivering: "投递中", delivered: "已送达", failed: "投递失败", superseded: "已被新消息替代", cancelled: "已取消", dead_letter: "死信" })[status] || status;
}

function difficultyLabel(value) {
  return ({ easy: "容易", medium: "中等", hard: "困难", extreme: "极难" })[value] || "黄金样本";
}

function currentModel() {
  return appState.modelConfig?.current_model || appState.modelConfig?.currentModel || "";
}

function apiModelName(model) {
  return String(model || "").replace(/^deepseek:/, "").replace(/^modelarts:/, "");
}

function initials(name) {
  const source = String(name || "?").replace(/Agent$/i, "");
  const segments = source.split(/[-_\s]+/).filter(Boolean);
  if (segments.length > 1) return segments.map((item) => item[0]).join("").slice(0, 2).toUpperCase();
  return [...source].slice(-2).join("").toUpperCase();
}

function groupInitial(title) {
  const cleaned = String(title || "群聊").replace(/^真实长群聊[:：]?/, "").replace(/^系统自主规划[:：]?/, "");
  return [...cleaned].filter((char) => !/[\s:：·、]/.test(char)).slice(0, 2).join("") || "群聊";
}

function avatarColors(seed) {
  const palettes = [
    ["#5b8ff9", "#3370ff"], ["#61d9a5", "#00a870"], ["#f6bd16", "#e39c00"],
    ["#7262fd", "#5344d8"], ["#f6903d", "#e56b1f"], ["#78d3f8", "#3197c9"],
    ["#9661bc", "#6f3b95"], ["#f08bb4", "#d95c91"],
  ];
  let hash = 0;
  for (const char of String(seed || "")) hash = ((hash << 5) - hash + char.charCodeAt(0)) | 0;
  return palettes[Math.abs(hash) % palettes.length];
}

function formatTime(value) {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return "刚刚";
  return new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
}

function formatDay(value) {
  const date = value ? new Date(value) : new Date();
  if (Number.isNaN(date.getTime())) return "今天";
  return new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric", weekday: "short" }).format(date);
}

function setConnection(status) {
  elements.railConnection.className = "connection-dot";
  if (status === "online") elements.railConnection.classList.add("online");
  if (status === "offline") elements.railConnection.classList.add("offline");
  elements.railConnection.title = status === "online" ? "GM Agent 服务已连接" : status === "offline" ? "GM Agent 服务连接失败" : "正在连接 GM Agent";
}

function showToast(message, tone = "") {
  const toast = document.createElement("div");
  toast.className = `toast ${tone}`;
  toast.textContent = message;
  elements.toastRegion.appendChild(toast);
  window.setTimeout(() => toast.remove(), 3600);
}

async function fetchJson(url, options = {}) {
  const response = await fetch(url, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(errorMessage(body, response.status));
    error.status = response.status;
    error.body = body;
    throw error;
  }
  return body;
}

function postJson(url, body) {
  return fetchJson(url, {
    method: "POST",
    headers: { "Content-Type": "application/json; charset=utf-8" },
    body: JSON.stringify(body),
  });
}

function scopedUrl(path) {
  if (!appState.groupKey) return path;
  const separator = path.includes("?") ? "&" : "?";
  return `${path}${separator}groupKey=${encodeURIComponent(appState.groupKey)}`;
}

function errorMessage(body, status) {
  const detail = body?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((item) => item.msg || JSON.stringify(item)).join("；");
  return detail?.message || body?.message || `HTTP ${status}`;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}
