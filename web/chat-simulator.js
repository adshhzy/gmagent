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
const formationReceiptCompletions = new Map();
// Monotonic browser clocks must never survive a page reload via sessionStorage.
const formationClientClocks = new Map();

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
    await restoreServerFormationReceipts();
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
    renderMessages();
  });
  elements.messageTimeline.addEventListener("scroll", () => {
    appState.messageAutoFollow = isMessageTimelineNearBottom();
  }, { passive: true });
  elements.messageTimeline.addEventListener("click", async (event) => {
    const cardConfirmation = event.target.closest("[data-card-confirmation]");
    if (cardConfirmation) {
      event.preventDefault();
      await handleFormationCardConfirmation(cardConfirmation);
      return;
    }
    const memberAction = event.target.closest("[data-member-edit]");
    if (memberAction) {
      event.preventDefault();
      await handleParticipantMemberAction(memberAction);
      return;
    }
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
  // Transport is no longer selected by a client-side intent regex. Every
  // manual message is acknowledged through the durable server inbox; the
  // group-formation module is the authoritative owner and the bundled Core is
  // used only when the module returns handled=false.
  const enqueueFormation = true;
  const formationLikely = isLikelyFormationMessage(text);
  followLatestMessages();
  appendOptimisticMessage(payload);
  elements.messageInput.value = "";
  setBusy(
    true,
    enqueueFormation ? "正在受理建群请求…" : "GM Agent 正在识别…",
  );
  try {
    if (enqueueFormation) {
      const requestStartedAt = performance.now();
      const receipt = await postJson(
        "/api/v1/special-scenarios/group-formation/events?fallbackToCore=true",
        buildManualAsyncEventPayload(member, payload),
      );
      registerPendingFormationReceipt(receipt, payload, { formationLikely });
      formationClientClocks.set(receipt.receiptId, {
        requestStartedAt,
        acceptedAt: performance.now(),
      });
      if (formationClientClocks.size > 100) {
        formationClientClocks.delete(formationClientClocks.keys().next().value);
      }
      markOptimisticMessageAccepted(payload.id, receipt.receiptId);
      renderMessages({ forceFollow: true });
      updateLocks();
      showToast(
        formationLikely
          ? "建群请求已受理，正在后台整理成员方案"
          : "消息已受理，正在后台处理",
        "success",
      );
      monitorFormationReceipt(receipt.receiptId);
      if (replyContext) clearReplyContext();
      return;
    }
    const response = await postJson(scopedUrl("/api/messages"), payload);
    if (isScriptMessage) appState.scriptIndex += 1;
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

function isLikelyFormationMessage(text) {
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

function registerPendingFormationReceipt(
  receipt,
  message,
  { formationLikely = true } = {},
) {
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
    formationLikely,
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
  void monitorFormationReceiptWithFallback(receiptId).finally(() => {
    formationReceiptMonitors.delete(receiptId);
  });
}

async function monitorFormationReceiptWithFallback(receiptId) {
  const completedByStream = await streamFormationReceipt(receiptId);
  if (!completedByStream) await pollFormationReceipt(receiptId);
}

function streamFormationReceipt(receiptId) {
  if (typeof window.EventSource !== "function") return Promise.resolve(false);
  return new Promise((resolve) => {
    const source = new window.EventSource(
      `/api/v1/im/events/${encodeURIComponent(receiptId)}/stream`,
    );
    let settled = false;
    const finish = (completed) => {
      if (settled) return;
      settled = true;
      source.close();
      resolve(completed);
    };
    source.addEventListener("receipt", (event) => {
      let receipt;
      try {
        receipt = JSON.parse(event.data || "{}");
      } catch {
        finish(false);
        return;
      }
      updatePendingFormationReceipt(receipt);
      if (receipt.status === "completed") {
        void completePendingFormationReceipt(receipt).then(
          () => finish(true),
          () => finish(false),
        );
      } else if (["failed", "superseded", "cancelled"].includes(receipt.status)) {
        failPendingFormationReceipt(receipt);
        finish(true);
      }
    });
    source.addEventListener("timeout", () => finish(false));
    source.onerror = () => finish(false);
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
  showToast("消息仍在后台处理中，可稍后刷新页面查看", "error");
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
  if (formationReceiptCompletions.has(receipt.receiptId)) {
    return formationReceiptCompletions.get(receipt.receiptId);
  }
  const completion = applyCompletedFormationReceipt(receipt).catch((error) => {
    formationReceiptCompletions.delete(receipt.receiptId);
    throw error;
  });
  formationReceiptCompletions.set(receipt.receiptId, completion);
  if (formationReceiptCompletions.size > 100) {
    formationReceiptCompletions.delete(formationReceiptCompletions.keys().next().value);
  }
  return completion;
}

async function applyCompletedFormationReceipt(receipt) {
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
  if (generated) observeFormationCardRender(receipt, generated);
  else formationClientClocks.delete(receipt.receiptId);
  const notice = formationCompletionNotice(analysis);
  showToast(notice.message, notice.tone);
}

function formationCompletionNotice(analysis = {}) {
  if (analysis.groupDraft) {
    const draft = analysis.groupDraft;
    return { message: draft.status === "created" ? "模拟群已创建，未发送真实邀请"
      : draft.status === "cancelled" ? "已取消建群" : "成员名单已更新，请查看建群草稿", tone: "success" };
  }
  const dialogue = analysis.groupFormationDialogue || analysis.group_formation_dialogue;
  if (dialogue?.kind === "clarification") {
    return { message: "需要补充说明，当前条件和方案已保留", tone: "" };
  }
  if (dialogue?.kind === "explanation") {
    return { message: "已回复说明，未修改组队条件或成员", tone: "" };
  }
  if (dialogue?.kind === "confirmation" || analysis.groupProvisioning || analysis.group_provisioning) {
    return { message: "建群请求已处理，请查看计划状态", tone: "" };
  }
  if (dialogue?.kind === "updated") {
    return { message: "组队请求已处理，请查看当前生效条件和方案", tone: "success" };
  }
  if (analysis.groupFormation || analysis.group_formation) {
    return { message: "Agent 组队卡片已就绪，请查看当前条件和方案", tone: "success" };
  }
  return { message: "后台消息处理完成", tone: "success" };
}

function formationClientTimingDetail(receipt, clock, renderedAt) {
  const elapsed = (start, end) => Number.isFinite(start) && Number.isFinite(end)
    ? Math.max(0, Math.round(end - start)) : null;
  const dialogueKind = receipt.result?.analysis?.groupFormationDialogue?.kind;
  const recommendationGenerated = !dialogueKind || dialogueKind === "updated";
  return {
    receiptId: receipt.receiptId,
    clientAcceptanceMs: elapsed(clock?.requestStartedAt, clock?.acceptedAt),
    clientCardRenderMs: elapsed(clock?.requestStartedAt, renderedAt),
    clientRecommendationRenderMs: recommendationGenerated
      ? elapsed(clock?.requestStartedAt, renderedAt) : null,
    recommendationGenerated,
    acceptedToRenderMs: elapsed(clock?.acceptedAt, renderedAt),
    server: receipt.formationTimings || null,
    // Two animation frames prove a matching DOM card, not delivery in an IM app.
    observation: "simulator_dom_after_two_animation_frames",
    cardDeliveryMs: null,
  };
}

function observeFormationCardRender(receipt, generated) {
  const sessionId = generated.id || generated.sessionId;
  const revision = generated.recommendationRevision;
  const clock = formationClientClocks.get(receipt.receiptId);
  formationClientClocks.delete(receipt.receiptId);
  if (!sessionId) return;
  requestAnimationFrame(() => requestAnimationFrame(() => {
    const card = [...document.querySelectorAll("[data-workflow-session-id]")].find(
      (item) => item.dataset.workflowSessionId === sessionId
        && (revision == null || item.dataset.recommendationRevision === String(revision)),
    );
    if (!card) return; // Switched conversation or superseded revision: no false render sample.
    const detail = formationClientTimingDetail(receipt, clock, performance.now());
    card.dataset.formationTimings = JSON.stringify(detail);
    window.dispatchEvent(new CustomEvent("gmagent:formation-card-rendered", { detail }));
  }));
}

function failPendingFormationReceipt(receipt) {
  formationClientClocks.delete(receipt.receiptId);
  const record = appState.asyncFormationReceipts.find(
    (item) => item.receiptId === receipt.receiptId,
  );
  const error = receipt.error || receipt.fallbackReason || `异步任务状态：${receipt.status}`;
  if (record?.messageId) markOptimisticMessageFailed(record.messageId, error);
  removePendingFormationReceipt(receipt.receiptId);
  showToast(`后台消息处理失败：${error}`, "error");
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
  const formationLikely = record.formationLikely !== false;
  return {
    id: `async-formation:${record.receiptId}`,
    author: "GM Agent",
    authorId: "gm-agent",
    authorType: "agent",
    text: formationLikely
      ? (
        processing
          ? "正在理解建群需求并整理成员方案，完成后会自动更新方案卡片。"
          : "建群请求已受理，正在后台排队整理成员方案。"
      )
      : (processing ? "消息正在后台处理。" : "消息已受理，正在后台排队。"),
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

async function restoreServerFormationReceipts() {
  if (!appState.groupKey) return;
  let payload;
  try {
    payload = await fetchJson(
      `/api/v1/special-scenarios/group-formation/receipts?groupKey=${encodeURIComponent(appState.groupKey)}`,
    );
  } catch {
    return;
  }
  const known = new Set(
    appState.asyncFormationReceipts.map((item) => item.receiptId),
  );
  (payload.receipts || []).forEach((receipt) => {
    if (!receipt?.receiptId || known.has(receipt.receiptId)) return;
    const request = receipt.request || {};
    const sender = request.sender || {};
    const content = request.content || {};
    const message = {
      id: request.messageId || receipt.messageId,
      author: sender.displayName || sender.display_name || sender.id || "用户",
      authorId: sender.id || "unknown",
      authorType: sender.actorType || sender.actor_type || "human",
      text: content.text || "",
      timestamp: request.timestamp || receipt.acceptedAt,
      mentions: content.mentions || [],
      replyToMessageId: content.replyToMessageId || content.reply_to_message_id || null,
      metadata: content.metadata || {},
    };
    appState.asyncFormationReceipts.push({
      receiptId: receipt.receiptId,
      groupKey: receipt.groupKey || appState.groupKey,
      messageId: message.id,
      acceptedAt: receipt.acceptedAt || new Date().toISOString(),
      updatedAt: receipt.updatedAt,
      status: receipt.status || "queued",
      error: receipt.error || null,
      message,
      formationLikely: isLikelyFormationMessage(message.text),
    });
    known.add(receipt.receiptId);
  });
  persistPendingFormationReceipts();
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
  adoptFormationSession(session);
  adoptProvisioningPlan(plan);
}

function adoptFormationSession(session) {
  if (!session?.id) return;
  const current = appState.formationSession;
  if (current?.id === session.id && Number(current.revision) > Number(session.revision)) return;
  appState.formationSession = session;
}

function adoptProvisioningPlan(plan) {
  if (!plan?.id) return;
  const current = appState.provisioningPlan;
  if (current?.id === plan.id && Number(current.revision) > Number(plan.revision)) return;
  appState.provisioningPlan = plan;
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
        .then(adoptFormationSession)
        .catch(() => {}),
    );
  }
  if (
    latestProvisioning?.planId
    && (
      appState.provisioningPlan?.id !== latestProvisioning.planId
      || Number(appState.provisioningPlan?.revision || 0) < Number(latestProvisioning.revision || 0)
      || ["queued", "provisioning"].includes(appState.provisioningPlan?.status)
    )
  ) {
    requests.push(
      fetchJson(`/api/v1/group-provisioning-plans/${encodeURIComponent(latestProvisioning.planId)}`)
        .then(adoptProvisioningPlan)
        .catch(() => {}),
    );
  }
  if (requests.length) await Promise.all(requests);
}

async function handleFormationAction(button) {
  if (button.disabled || appState.workflowRequesting || appState.submitting || appState.autoRunning) return;
  const action = button.dataset.formationAction;
  // Old rendered buttons must never turn a click into a natural-language confirmation.
  if (action === "confirm") {
    showToast("请刷新后在最新卡片上点击确认建群。", "error");
    return;
  }
  const session = appState.formationSession;
  const replyToMessageId = button.dataset.replyToMessageId || session?.sourceMessageId;
  if (action === "enter") {
    const groupKey = button.dataset.groupKey;
    if (groupKey) window.location.href = `/chat-simulator?groupKey=${encodeURIComponent(groupKey)}`;
    return;
  }
  if (action === "load-plan-session") {
    await loadPlanConfirmationContext();
    return;
  }
  if (["approve-plan", "retry-plan", "reconcile-plan", "cancel-plan"].includes(action)) {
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
    cancel: "取消",
    restore: "恢复",
  };
  const text = textByAction[action];
  if (!text) return;
  await sendWorkflowMessage(text, replyToMessageId);
}

async function refreshFormationCardScope(groupKey, requesterId, result = null) {
  const current = () => groupKey === appState.groupKey && requesterId === appState.selectedMemberId;
  const [snapshot, outbox] = await Promise.all([
    fetchJson(`/api/state?groupKey=${encodeURIComponent(groupKey)}`),
    fetchJson(`/api/v1/outbox?channel=im&status=&limit=500&groupKey=${encodeURIComponent(groupKey)}`),
  ]);
  // The user may have changed conversations while either request was in flight.
  if (!current()) return false;
  if (snapshot.group?.groupKey && snapshot.group.groupKey !== groupKey) return false;
  appState.snapshot = snapshot;
  const items = new Map((appState.outboxItems || []).filter(item => item?.id).map(item => [String(item.id), item]));
  (outbox.items || []).forEach(item => { if (item?.id) items.set(String(item.id), item); });
  appState.outboxItems = [...items.values()].sort((left, right) =>
    Date.parse(left.createdAt || left.updatedAt || "") - Date.parse(right.createdAt || right.updatedAt || ""));
  if (result) captureGroupWorkflowArtifacts(result);
  appState.messageFeedSignature = "";
  renderRuntime();
  return true;
}

async function handleFormationCardConfirmation(button) {
  if (button.disabled || button.dataset.unavailable === "true"
      || appState.workflowRequesting || appState.submitting || appState.autoRunning) return;
  const {cardConfirmation: kind, instanceId, revision, groupKey, requesterId, planId, planRevision} = button.dataset;
  const current = () => groupKey === appState.groupKey && requesterId === appState.selectedMemberId;
  if (!current() || !groupKey || !requesterId || !instanceId || !["participant", "legacy"].includes(kind)
      || !Number.isInteger(Number(revision)) || Number(revision) < 1
      || ((planId || planRevision) && (!planId || !Number.isInteger(Number(planRevision)) || Number(planRevision) < 1))) {
    showToast("群组、发言人或卡片已变化，请在当前最新卡片上确认。", "error");
    return;
  }
  // A newly approved/retried plan is a new explicit click even when its parent
  // session revision is unchanged. Network retries on that same card reuse it.
  const key = JSON.stringify([kind, groupKey, requesterId, instanceId, Number(revision), planId || "", planRevision || ""]);
  // Survives rerendering and uncertain transport failures; a retry uses the same operation ID.
  const commands = appState.cardConfirmationCommands ||= new Map();
  if (!commands.has(key)) commands.set(key, {
    expectedRevision: Number(revision), operationId: `card-confirm-${crypto.randomUUID()}`,
    ...(kind === "participant" ? {draftId: instanceId} : {actorId: requesterId, groupKey}),
    ...(kind === "legacy" && planId ? {planId, expectedPlanRevision: Number(planRevision)} : {}),
  });
  const command = commands.get(key);
  const url = kind === "participant"
    ? participantEditorUrl(participantEditorScope(instanceId, groupKey, requesterId), "confirm-card")
    : `/api/v1/group-formations/${encodeURIComponent(instanceId)}/confirm-card`;
  button.disabled = true;
  appState.workflowRequesting = true;
  setBusy(true, "正在确认卡片中的建群名单…");
  try {
    const result = await postJson(url, command);
    if (!current()) return;
    const outcome = result.analysis?.cardConfirmation;
    if (outcome?.applied !== true) throw new Error(outcome?.message || "未收到卡片确认回执，请使用相同操作重试。");
    button.dataset.unavailable = "true";
    const created = outcome.created === true;
    try { await refreshFormationCardScope(groupKey, requesterId, result); }
    catch { if (current()) showToast("已收到确认结果，卡片刷新暂时失败；请刷新查看，不必重复建群。", "error"); return; }
    if (current()) showToast(created ? "群已创建，请查看结果卡片。" : (outcome.message || "确认已受理，请查看卡片中的执行状态。"), "success");
  } catch (error) {
    if (!current()) return;
    showToast(error.status === 409 ? "确认未完成或卡片已变化，请核对最新卡片中的执行状态。" : error.message, "error");
    if (error.status === 409) {
      try { await refreshFormationCardScope(groupKey, requesterId); } catch { /* Keep the same operation for an uncertain retry. */ }
    }
  } finally {
    appState.workflowRequesting = false;
    setBusy(false);
    if (button.isConnected && current()) button.disabled = button.dataset.unavailable === "true";
  }
}

async function mutateProvisioningPlan(action) {
  if (!["approve-plan", "cancel-plan"].includes(action)) {
    showToast("请刷新后在最新计划卡片上点击确认建群。", "error");
    return;
  }
  const plan = appState.provisioningPlan;
  const actor = activeMembers().find((item) => item.id === appState.selectedMemberId);
  const groupKey = appState.groupKey, requesterId = appState.selectedMemberId;
  if (!plan?.id || !actor) {
    showToast("建群计划或操作人尚未载入", "error");
    return;
  }
  const operation = {
    "approve-plan": "approve",
    "cancel-plan": "cancel",
  }[action];
  const permissions = Array.isArray(actor.metadata?.permissions)
    ? actor.metadata.permissions
    : [];
  appState.workflowRequesting = true;
  setBusy(true, action === "approve-plan" ? "正在审批计划（不会创建群）…" : "正在更新建群计划…");
  try {
    const updated = await postJson(
      `/api/v1/group-provisioning-plans/${encodeURIComponent(plan.id)}/${operation}`,
      {
        expectedRevision: plan.revision,
        actorId: actor.id,
        actorPermissions: permissions,
        sourceMessageId: `simulator:${operation}:${Date.now()}`,
        ...(action === "approve-plan" ? { executeImmediately: false, executeAsync: false } : {}),
        ...(action === "cancel-plan" ? { reason: "cancelled_from_chat_simulator" } : {}),
      },
    );
    if (groupKey !== appState.groupKey || requesterId !== appState.selectedMemberId) return;
    adoptProvisioningPlan(updated);
    appState.messageFeedSignature = "";
    renderMessages({ forceFollow: true });
    showToast(
      action === "approve-plan" ? "审批已提交，尚未建群；请发起人在最新卡片上点击确认建群。"
        : updated.status === "active" ? "Agent 群已创建，可以进入新群"
        : updated.status === "queued" ? "建群已受理，完成后自动更新卡片" : "建群计划已更新",
      "success",
    );
  } catch (error) {
    if (groupKey === appState.groupKey && requesterId === appState.selectedMemberId) showToast(`计划操作失败：${error.message}`, "error");
  } finally {
    appState.workflowRequesting = false;
    setBusy(false);
  }
}

async function loadPlanConfirmationContext() {
  const plan = appState.provisioningPlan;
  const groupKey = appState.groupKey, requesterId = appState.selectedMemberId;
  if (!plan?.sessionId || requesterId !== plan.requesterId) return;
  appState.workflowRequesting = true;
  setBusy(true, "正在载入计划对应的确认信息…");
  try {
    const session = await fetchJson(`/api/v1/group-formations/${encodeURIComponent(plan.sessionId)}`);
    if (groupKey !== appState.groupKey || requesterId !== appState.selectedMemberId
        || appState.provisioningPlan?.id !== plan.id) return;
    if (session.id !== plan.sessionId || session.originGroupKey !== groupKey || session.requesterId !== requesterId) {
      throw new Error("计划与当前群或发起人不一致，不能确认。");
    }
    adoptFormationSession(session);
    appState.messageFeedSignature = "";
    renderMessages();
  } catch (error) {
    if (groupKey === appState.groupKey && requesterId === appState.selectedMemberId) showToast(error.message, "error");
  } finally { appState.workflowRequesting = false; setBusy(false); }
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
    const notice = formationCompletionNotice(response.analysis || {});
    showToast(notice.message, notice.tone);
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
  const hasParticipantCard = Boolean(message.metadata?.gmInteraction && message.metadata?.participantDraft);
  return `
    <article class="message-row ${self ? "self" : ""} ${actorType === "agent" ? "agent" : ""} ${deliveryClass}" data-message-key="${escapeHtml(messageScrollKey(message))}">
      <div class="message-avatar ${actorType === "agent" ? "agent" : ""}" style="--avatar-a:${colors[0]};--avatar-b:${colors[1]}">${escapeHtml(initials(message.author || member?.name || "?"))}</div>
      <div class="message-copy ${hasParticipantCard ? "participant-message" : ""}">
        <div class="message-meta">
          <span class="message-author">${escapeHtml(message.author || member?.name || "匿名成员")}</span>
          ${member?.decisionAuthority ? '<span class="authority-badge">决策人</span>' : ""}
          ${actorType === "agent" ? `<span class="agent-badge">${isGm ? "GM 主动回复" : "Agent"}</span>` : ""}
          ${delivery ? `<span class="delivery-badge">${escapeHtml(deliveryLabel(delivery))}</span>` : ""}
          <time>${escapeHtml(formatTime(message.timestamp))}</time>
        </div>
        ${hasParticipantCard ? "" : `<div class="message-bubble">${renderMessageText(message.text || "")}</div>`}
        ${workflowCardHtml(message)}
        ${hasParticipantCard ? `<details class="participant-original"><summary>查看完整回复</summary><div class="message-bubble">${renderMessageText(message.text || "")}</div>
          ${message.replyToMessageId ? `<div class="reply-line">回复消息 ${escapeHtml(message.replyToMessageId)}</div>` : ""}</details>`
          : message.replyToMessageId ? `<div class="reply-line">回复消息 ${escapeHtml(message.replyToMessageId)}</div>` : ""}
      </div>
    </article>
  `;
}

function workflowRenderSignature() {
  const session = appState.formationSession;
  const plan = appState.provisioningPlan;
  const participantDrafts = new Map();
  for (const item of appState.outboxItems || []) {
    const draft = item.payload?.groupDraft;
    if (draft?.id) participantDrafts.set(draft.id, [item.id, draft]);
  }
  return JSON.stringify([
    appState.selectedMemberId,
    session?.id,
    session?.revision,
    session?.status,
    session?.selectedRecommendationId,
    plan?.id,
    plan?.revision,
    plan?.status,
    plan?.groupKey,
    appState.workflowRequesting,
    latestWorkflowOutboxId("formation", session?.id),
    latestWorkflowOutboxId("provisioning", plan?.id),
    [...participantDrafts.values()].map(([outboxId, draft]) => [outboxId, draft.id,
      draft.revision, draft.dialogueState, participantContinuationDormant(draft)]),
  ]);
}

function workflowCardHtml(message) {
  if (!message.metadata?.gmInteraction) return "";
  if (message.metadata?.participantDraft) {
    const draft = message.metadata.participantDraft;
    const latest = [...appState.outboxItems].reverse().find(item => item.payload?.groupDraft?.id === draft.id);
    return participantDraftCardHtml(draft, !latest || String(latest.id) === String(message.metadata.outboxId));
  }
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

function participantDraftCardHtml(draft, current = true, historical = false) {
  const members = draft.participants || [];
  const unresolved = draft.unresolved || [];
  const statusLabel = { draft: "草稿", needs_input: "待补充", ready: "待确认", cancelled: "已取消", created: "已创建", blocked: "暂不能执行" };
  const invitationLabel = { not_sent: "未邀请", added: draft.executionMode === "mock" ? "模拟已加入" : "已加入", invited: "已发送邀请", pending_acceptance: "待接受", denied: "无权限", failed: "失败", unknown: "结果待核实" };
  if (!current) return `<details class="participant-history"><summary><span>${escapeHtml(draft.displayName || "建群方案")}</span><small>历史成员草稿 v${Number(draft.revision)}（以最新卡片为准）</small></summary>${participantDraftCardHtml(draft, true, true)}</details>`;
  const sourceLabels = {requester:"发起人", named:"指定成员", directory_role:"岗位匹配", selected_recommendation:"已选 Agent"};
  const proposals = draft.agentRecommendation?.recommendations || [];
  const trace = draft.agentRecommendation?.brief?.interpretationTrace;
  const recommendationMode = trace?.executionMode === "mock" ? "Mock 测评"
    : trace?.mode === "structured_llm" && trace?.llmCalled ? "LLM 推荐"
    : trace?.mode === "deterministic_fallback" ? "规则兜底" : "目录推荐";
  const humans = members.filter(p => p.kind === "human");
  const agents = members.filter(p => p.kind === "agent");
  const terminal = ["created", "cancelled"].includes(draft.status);
  const editable = !historical && !terminal && draft.status !== "blocked"
    && typeof appState !== "undefined" && appState.selectedMemberId === draft.requesterId;
  const editAttrs = `data-draft-id="${escapeHtml(draft.id)}" data-revision="${Number(draft.revision)}"`;
  const dormant = !historical && participantContinuationDormant(draft);
  const canContinue = !historical && !terminal && !dormant && draft.status !== "blocked";
  // Only show questions tied to this revision; stale confirmations are not actionable.
  const pendingQuestions = !terminal && Array.isArray(draft.pendingQuestions)
    ? draft.pendingQuestions.filter(question => typeof question?.prompt === "string"
      && question.prompt.trim() && Number(question.revision) === Number(draft.revision)) : [];
  const questionPrompts = new Set(pendingQuestions.map(question => question.prompt.trim()));
  const issues = (draft.issues || []).filter(issue => !questionPrompts.has(String(issue).trim()));
  const blockingQuestions = pendingQuestions.filter(question => question.field !== "confirmation");
  const confirmationReady = draft.status === "ready" && canContinue && !blockingQuestions.length
    && !issues.length && !unresolved.length && !(draft.pendingRequirements || []).length;
  const canConfirm = confirmationReady && editable && draft.originGroupKey === appState.groupKey;
  const tone = draft.status === "created" ? "success" : draft.status === "ready" ? "ready"
    : ["blocked", "needs_input"].includes(draft.status) ? "attention" : "neutral";
  const memberRows = list => `<ul class="participant-members">${list.map(p => `<li class="participant-member">
    <span class="participant-avatar ${p.kind === "agent" ? "is-agent" : ""}" aria-hidden="true">${p.kind === "agent" ? "AI" : escapeHtml(Array.from(p.displayName || "?").slice(0, 1).join(""))}</span>
    <div class="participant-member-copy"><strong>${escapeHtml(p.displayName)}</strong><span>${escapeHtml(sourceLabels[p.source] || p.source || "成员")}</span></div>
    <span class="participant-invitation ${p.invitationStatus === "added" ? "is-added" : ["failed", "denied"].includes(p.invitationStatus) ? "is-failed" : ""}">${escapeHtml(invitationLabel[p.invitationStatus] || p.invitationStatus || "未邀请")}</span>
    ${editable && p.source !== "requester" ? `<button type="button" class="participant-remove" data-member-edit="remove" ${editAttrs} data-kind="${escapeHtml(p.kind)}" data-member-id="${escapeHtml(p.directoryId)}" aria-label="移除${escapeHtml(p.displayName)}">移除</button>` : ""}
  </li>`).join("")}</ul>`;
  const limits = [draft.maxHumans != null ? `真人上限：${Number(draft.maxHumans)}` : "",
    draft.maxTotalMembers != null ? `总成员上限：${Number(draft.maxTotalMembers)}` : "",
    draft.agentPolicy === "requested" ? (draft.maxAgentsSource === "default"
      ? `Agent 系统上限：8${draft.targetAgents == null ? ` · 默认推荐最多 ${Number(draft.maxAgents ?? 3)} 个` : ""}`
      : `Agent 上限：${Number(draft.maxAgents ?? 3)}`) : "",
    draft.targetAgents != null ? `${draft.agentTargetPolicy === "strict" ? "Agent 严格目标" : "Agent 目标"}：${Number(draft.targetAgents)}` : "",
    draft.targetHumans != null ? `真人目标：${Number(draft.targetHumans)}` : "",
    draft.targetTotalMembers != null ? `总成员目标：${Number(draft.targetTotalMembers)}` : ""].filter(Boolean);
  return `<section class="formation-card participant-card ${tone}" aria-label="${historical ? "历史" : "当前"}建群方案">
    <header class="participant-header">
      <span class="participant-group-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="9" cy="8" r="3"/><path d="M3 20v-2a6 6 0 0 1 12 0v2M16 5a3 3 0 0 1 0 6m2 3a5 5 0 0 1 3 4v2"/></svg></span>
      <div class="participant-title"><span>一句话建群</span><h3>${escapeHtml(draft.displayName || "新群组")}</h3></div>
      <span class="participant-status">${escapeHtml(statusLabel[draft.status] || "草稿")}</span>
    </header>
    <div class="participant-overview"><strong>${humans.length} 位真人</strong><span>（含发起人）</span><i aria-hidden="true">·</i><strong>${agents.length} 个 Agent</strong></div>
    ${dormant ? '<div class="participant-continuation-note"><span>已暂停续聊</span><p>草稿已保留，回复“继续建群”可恢复。</p></div>' : ""}
    ${limits.length ? `<div class="participant-limits">${limits.map(limit => `<span>${limit}</span>`).join("")}</div>` : ""}
    ${draft.operationNotice ? `<div class="participant-callout participant-operation-result"><strong>本轮处理结果</strong><p>${escapeHtml(draft.operationNotice).replace(/\n/g, "<br>")}</p></div>` : ""}
    <div class="participant-section"><div class="participant-section-heading"><h4>${draft.status === "created" ? "群成员" : "拟邀请成员"}</h4><span>${members.length} 位</span>${editable ? `<button type="button" class="participant-add" data-member-edit="add" ${editAttrs}>＋ 添加成员</button>` : ""}</div>
      ${humans.length ? memberRows(humans) : ""}${agents.length ? memberRows(agents) : ""}
      ${!members.length ? '<p class="participant-muted">尚未确定成员，请补充姓名或岗位。</p>' : ""}
    </div>
    ${draft.agentSelectionMode === "custom" ? `<p class="participant-muted">自定义 Agent 名单 · 手动选择，非整套推荐${draft.customAgentSummary ? ` · 预计成本 ${Number(draft.customAgentSummary.estimatedCost)} ${escapeHtml(draft.customAgentSummary.currency)}` : ""}</p>${draft.customAgentSummary?.missingRequiredCapabilities?.length ? `<p class="participant-gap">能力缺口：${draft.customAgentSummary.missingRequiredCapabilities.map(escapeHtml).join("、")}</p>` : ""}${editable && draft.targetAgents != null && Number(draft.targetAgents) !== (draft.selectedAgentIds || []).length ? `<div class="participant-callout"><p>原 Agent 数量要求与当前名单不同。可以补齐名单，或明确改用当前数量；硬上限和其他要求仍然保留。</p><button type="button" class="participant-add" data-member-edit="align" ${editAttrs}>以当前 ${(draft.selectedAgentIds || []).length} 个 Agent 为准</button></div>` : ""}` : ""}
    ${proposals.length && !terminal ? `<div class="participant-section participant-agent-proposals"><div class="participant-section-heading"><h4>可选 Agent 方案</h4><span class="participant-method">${recommendationMode}</span></div>
      <p class="participant-muted">推荐不等于入群，选定后才会加入上方名单。</p>
      ${proposals.map((p, index) => `<details class="participant-proposal ${p.id === draft.selectedAgentRecommendationId ? "is-selected" : ""}"><summary>
        <span class="participant-proposal-index">${String(index + 1).padStart(2, "0")}</span><span class="participant-proposal-title"><strong>${(p.agents || []).map(a => escapeHtml(a.displayName)).join("、") || "待补充 Agent"}</strong><small>方案 ${index+1} · ${(p.agents || []).length} 个 Agent${p.id === draft.selectedAgentRecommendationId ? " · 已选" : " · 查看推荐理由"}</small></span></summary>
        <div class="participant-proposal-body"><p>${escapeHtml(p.explanation)}</p><div class="participant-proposal-metrics"><span>预计成本 <b>${p.estimatedCost == null ? "未提供" : `${Number(p.estimatedCost)} ${escapeHtml(p.currency || "CNY")}`}</b></span><span>Agent 能力覆盖 <b>${p.requiredCoverage == null ? "未提供" : `${Math.round(Number(p.requiredCoverage)*100)}%`}</b></span></div>
        ${(p.agents || []).map(a => `<p><strong>${escapeHtml(a.displayName)}</strong> · ${escapeHtml(a.reason)}</p>`).join("")}
        ${p.missingRequiredCapabilities?.length ? `<p class="participant-gap">能力缺口（不代表有人已承担）：${p.missingRequiredCapabilities.map(escapeHtml).join("、")}</p>` : ""}
        ${canContinue ? `<p class="participant-command">输入 <code>选择第${index+1}个Agent方案</code> 使用此方案</p>` : ""}</div></details>`).join("")}
      ${canContinue ? '<p class="participant-help">可继续说“重新推荐Agent”“Agent上限改为1”或“不要Agent”。</p>' : ""}</div>` : ""}
    ${unresolved.length ? `<div class="participant-callout"><strong>还需要核对成员</strong>${unresolved.map(item => `<p>${escapeHtml(item.reference)} · ${item.status === "ambiguous" ? "存在同名，请指定具体成员" : "当前名单未找到"}${editable ? ` <button type="button" class="participant-remove" data-member-edit="reference" ${editAttrs} data-reference="${escapeHtml(item.reference)}">移除要求</button>` : ""}</p>
      ${(item.candidates || []).map(p => `<p class="participant-candidate">${escapeHtml(p.displayName)} <code>${escapeHtml(p.id)}</code></p>`).join("")}`).join("")}</div>` : ""}
    ${pendingQuestions.length ? `<div class="participant-callout participant-questions"><strong>${historical ? "当时待补充" : dormant ? "保留的待回答问题" : "等你补充"}</strong>${pendingQuestions.map(question => `<p>${escapeHtml(question.prompt)}</p>`).join("")}</div>` : ""}
    ${(draft.pendingRequirements || []).length && !terminal ? `<div class="participant-callout participant-pending"><strong>尚未执行的要求</strong><p>补充具体内容，或只撤回不再需要的那一项；撤回不会建群。</p>${draft.pendingRequirements.map((item, index) => `<p><span>第 ${index + 1} 条：${escapeHtml(item.text)}</span>${editable && item.id ? ` <button type="button" class="participant-remove" data-member-edit="requirement" ${editAttrs} data-requirement-id="${escapeHtml(item.id)}" aria-label="撤回第${index + 1}条待处理要求">撤回这一项</button>` : ""}</p>`).join("")}</div>` : ""}
    ${issues.length ? `<div class="participant-callout"><strong>${historical ? "当时的提示" : draft.status === "blocked" ? "暂不能执行" : dormant ? "草稿提示" : "下一步"}</strong>${issues.map(issue => `<p>${escapeHtml(issue)}</p>`).join("")}</div>` : ""}
    ${confirmationReady ? `<div class="participant-next"><strong>名单已准备好，等你确认</strong><p>实际建群仅能在卡片上点击完成。也可以继续说“加入某人”“去掉某人”或“取消建群”。</p>
      <button type="button" class="formation-action primary" aria-label="确认建群" data-card-confirmation="participant" data-instance-id="${escapeHtml(draft.id)}" data-revision="${Number(draft.revision)}" data-group-key="${escapeHtml(draft.originGroupKey || "")}" data-requester-id="${escapeHtml(draft.requesterId)}" data-unavailable="${canConfirm ? "false" : "true"}" ${!canConfirm || appState.workflowRequesting ? "disabled" : ""}>确认建群</button></div>` : ""}
    <footer class="participant-footer"><p class="participant-safety">${draft.executionMode === "mock" ? '<span>Mock 演示</span> 未向真实 IM 发送邀请。' : draft.status === "created" ? "创建结果请以各成员的邀请状态为准。" : "当前仅核对草稿，尚未发送邀请。"}</p>
      ${draft.groupKey && draft.status === "created" && !historical ? workflowEnterButton(draft.groupKey) : ""}
      <details class="participant-details"><summary>用途与匹配依据 <span>v${Number(draft.revision)}</span></summary><p>${escapeHtml(draft.purpose || "未填写建群用途")}</p>
        <p>真人上限：${draft.maxHumans == null ? "未指定" : Number(draft.maxHumans)}；总成员上限：${draft.maxTotalMembers == null ? "未指定" : Number(draft.maxTotalMembers)}</p>
        ${members.filter(p => p.reason).map(p => `<p><strong>${escapeHtml(p.displayName)}</strong> · ${escapeHtml(p.reason)}</p>`).join("")}</details>
    </footer>
  </section>`;
}

function participantMemberDelta(original, selected) {
  const key = item => `${item.kind}:${item.id}`;
  const before = new Map(original.map(item => [key(item), item]));
  const after = new Map(selected.map(item => [key(item), item]));
  return {add: [...after].filter(([id]) => !before.has(id)).map(([, p]) => ({kind:p.kind, id:p.id})),
    remove: [...before].filter(([id]) => !after.has(id)).map(([, p]) => ({kind:p.kind, id:p.id}))};
}

function participantEditorScope(draftId, groupKey = appState.groupKey, requesterId = appState.selectedMemberId) {
  return `/api/v1/special-scenarios/group-formation/drafts/${encodeURIComponent(draftId)}`
    + `?groupKey=${encodeURIComponent(groupKey)}&requesterId=${encodeURIComponent(requesterId)}`;
}

function participantEditorUrl(scope, resource) {
  return scope.replace("?", `/${resource}?`);
}

async function submitParticipantMemberCommand(scope, command, groupKey, requesterId) {
  if (groupKey !== appState.groupKey || requesterId !== appState.selectedMemberId) {
    throw new Error("当前群组或发言人已切换，请重新打开成员选择。");
  }
  const result = await postJson(participantEditorUrl(scope, "actions"), command);
  if (groupKey !== appState.groupKey || requesterId !== appState.selectedMemberId) return;
  if (result.analysis?.memberEdit?.applied !== true) throw new Error("未收到保存确认，请使用相同操作重试。");
  await refreshRuntime({quiet:true});
  appState.messageFeedSignature = "";
  renderMessages();
  showToast(command.action === "withdraw_requirements" ? "指定要求已撤回，尚未建群" : "成员修改已保存，尚未发送邀请", "success");
  return result;
}

async function handleParticipantMemberAction(button) {
  if (button.disabled || appState.workflowRequesting || appState.submitting || appState.autoRunning) return;
  const {draftId, revision, memberEdit, kind, memberId, reference, requirementId} = button.dataset;
  const groupKey = appState.groupKey, requesterId = appState.selectedMemberId;
  const scope = participantEditorScope(draftId, groupKey, requesterId);
  if (memberEdit === "add") {
    await openParticipantMemberEditor(scope, groupKey, requesterId);
    return;
  }
  button.disabled = true;
  // An uncertain transport failure retains this ID; a repeat cannot delete twice.
  const command = button.memberCommand ||= {action:memberEdit === "requirement" ? "withdraw_requirements" : memberEdit === "align" ? "align_agent_target" : "update_members", draftId,
    operationId:`member-edit-${crypto.randomUUID()}`, expectedRevision:Number(revision), add:[],
    remove:memberEdit === "remove" ? [{kind, id:memberId}] : [],
    removeReferences:memberEdit === "reference" ? [reference] : [],
    ...(memberEdit === "requirement" ? {requirementIds:[requirementId]} : {})};
  try {
    await submitParticipantMemberCommand(scope, command, groupKey, requesterId);
  } catch (error) {
    showToast(error.status === 409 ? "名单已变化或不满足条件，本次未修改。请查看最新卡片。" : error.message, "error");
    if (error.status === 409) await refreshRuntime({quiet:true});
  } finally { button.disabled = false; }
}

async function openParticipantMemberEditor(scope, groupKey, requesterId) {
  if (document.querySelector(".participant-editor")) return;
  const dialog = document.createElement("dialog");
  dialog.className = "participant-editor";
  dialog.setAttribute("aria-labelledby", "participantEditorTitle");
  dialog.innerHTML = `<header><div><span>建群草稿 · 成员编辑</span><h2 id="participantEditorTitle">添加与调整成员</h2></div><button type="button" data-close aria-label="关闭成员编辑">×</button></header>
    <p class="participant-editor-hint">勾选后点击保存，才会更新草稿。取消不修改名单，也不会发送邀请。</p>
    <nav aria-label="成员类型"><button type="button" data-kind="human" aria-pressed="true">真人成员</button><button type="button" data-kind="agent" aria-pressed="false">Agent</button></nav>
    <input type="search" aria-label="搜索成员" placeholder="搜索当前群成员的姓名、岗位或 ID">
    <p class="participant-editor-error" role="status">正在加载可选成员…</p>
    <div class="participant-editor-list"></div><button type="button" data-more hidden>加载更多</button>
    <section class="participant-editor-selection"><strong>已选成员</strong><div></div></section>
    <button type="button" data-reload hidden>载入最新名单（丢弃本地选择）</button>
    <footer><span data-count></span><button type="button" data-close>取消</button><button type="button" data-save disabled>保存修改</button></footer>`;
  document.body.append(dialog);
  dialog.showModal();
  const list = dialog.querySelector(".participant-editor-list");
  const status = dialog.querySelector('[role="status"]');
  const search = dialog.querySelector('input[type="search"]');
  const save = dialog.querySelector("[data-save]");
  const reload = dialog.querySelector("[data-reload]");
  const more = dialog.querySelector("[data-more]");
  let draft = null, original = [], selected = new Map(), tab = "human", cursor = null;
  let serial = 0, rows = [], pending = false, conflicted = false, command = null, debounce;
  const key = p => `${p.kind}:${p.id}`;
  const alive = () => dialog.isConnected && groupKey === appState.groupKey && requesterId === appState.selectedMemberId;
  const close = () => { if (!pending) { serial++; clearTimeout(debounce); dialog.close(); dialog.remove(); } };
  const render = () => {
    list.innerHTML = rows.map(p => `<label class="participant-editor-row"><input type="checkbox" data-key="${escapeHtml(key(p))}" ${selected.has(key(p)) ? "checked" : ""} ${p.locked || pending ? "disabled" : ""}><span class="participant-avatar ${p.kind === "agent" ? "is-agent" : ""}">${p.kind === "agent" ? "AI" : escapeHtml(Array.from(p.displayName)[0])}</span><span><strong>${escapeHtml(p.displayName)}</strong><small>${escapeHtml(p.description || p.id)}${p.locked ? " · 发起人，不可移除" : ""}</small></span></label>`).join("") || '<p class="participant-muted">没有匹配的可用成员。真人仅查询当前群可见名录。</p>';
    dialog.querySelector(".participant-editor-selection div").innerHTML = [...selected.values()].map(p => `<span>${escapeHtml(p.displayName)}${p.kind === "agent" ? " · AI" : ""}${!(p.kind === "human" && p.id === requesterId) ? ` <button type="button" data-unselect="${escapeHtml(key(p))}" aria-label="从本地选择移除${escapeHtml(p.displayName)}" ${pending ? "disabled" : ""}>×</button>` : ""}</span>`).join("");
    const humans = [...selected.values()].filter(p => p.kind === "human").length;
    const delta = participantMemberDelta(original, [...selected.values()]);
    dialog.querySelector("[data-count]").textContent = `${humans} 位真人 · ${selected.size - humans} 个 Agent（含发起人）`;
    save.disabled = pending || conflicted || !draft || !(delta.add.length || delta.remove.length);
    save.textContent = pending ? "正在保存…" : command ? "重试保存" : "保存修改";
    more.hidden = cursor == null;
  };
  async function load(append = false, reset = false) {
    const requestSerial = ++serial;
    status.textContent = "正在加载…";
    try {
      const result = await fetchJson(participantEditorUrl(scope, "candidates")
        + `&kind=${tab}&query=${encodeURIComponent(search.value)}&cursor=${append ? cursor : 0}`);
      if (!alive() || requestSerial !== serial) return;
      if (!draft || reset) {
        draft = result.draft;
        original = draft.participants.map(p => ({kind:p.kind, id:p.directoryId, displayName:p.displayName}));
        // Invalidated selected Agents still belong to the persisted selection.
        for (const id of draft.selectedAgentIds || []) if (!original.some(p => p.kind === "agent" && p.id === id)) original.push({kind:"agent", id, displayName:id});
        selected = new Map(original.map(p => [key(p), p]));
        conflicted = false; command = null; reload.hidden = true;
      } else if (Number(result.draft.revision) !== Number(draft.revision)) {
        conflicted = true; reload.hidden = false;
      }
      rows = append ? [...rows, ...result.items] : result.items;
      cursor = result.nextCursor;
      status.textContent = conflicted ? "名单已在其他对话中更新。本地选择已保留，请载入最新名单后重新选择。"
        : tab === "agent" ? "仅展示可用且符合权限、安全条件的 Agent；普通 Agent 数量需求随手动名单更新，严格目标和硬上限仍保留。" : "当前群可见成员；发起人不可移除。";
      render();
    } catch (error) { if (alive() && requestSerial === serial) status.textContent = error.message; }
  }
  dialog.addEventListener("cancel", event => {event.preventDefault(); close();});
  dialog.querySelectorAll("[data-close]").forEach(button => button.addEventListener("click", close));
  dialog.querySelectorAll("nav button").forEach(button => button.addEventListener("click", () => {
    if (pending) return;
    tab = button.dataset.kind; search.value = "";
    search.placeholder = tab === "human" ? "搜索当前群成员的姓名、岗位或 ID" : "搜索 Agent 名称、能力或 ID";
    dialog.querySelectorAll("nav button").forEach(b => b.setAttribute("aria-pressed", String(b === button)));
    void load();
  }));
  search.addEventListener("input", () => { clearTimeout(debounce); serial++; debounce = setTimeout(() => load(), 200); });
  more.addEventListener("click", () => load(true));
  reload.addEventListener("click", () => load(false, true));
  list.addEventListener("change", event => {
    const input = event.target.closest("input[data-key]");
    if (!input || pending) return;
    const person = rows.find(p => key(p) === input.dataset.key);
    if (!person || person.locked) return;
    if (command) { status.textContent = "上次保存结果尚未确定，请先重试同一操作或载入最新名单。"; render(); return; }
    if (input.checked) selected.set(key(person), person); else selected.delete(key(person));
    render();
  });
  dialog.querySelector(".participant-editor-selection").addEventListener("click", event => {
    const button = event.target.closest("[data-unselect]");
    if (!button || pending || command) return;
    const person = selected.get(button.dataset.unselect);
    if (!person || (person.kind === "human" && person.id === requesterId)) return;
    selected.delete(button.dataset.unselect);
    render();
  });
  save.addEventListener("click", async () => {
    if (save.disabled || !alive()) return;
    command ||= {action:"update_members", draftId:draft.id, operationId:`member-edit-${crypto.randomUUID()}`,
      expectedRevision:draft.revision, ...participantMemberDelta(original, [...selected.values()]), removeReferences:[]};
    pending = true; render();
    try {
      await submitParticipantMemberCommand(scope, command, groupKey, requesterId);
      pending = false; close();
    } catch (error) {
      pending = false;
      conflicted = Boolean(error.status && error.status < 500);
      reload.hidden = false;
      status.textContent = conflicted ? `${error.message} 本地选择已保留，请载入最新名单后调整。` : "保存结果未确定。请重试保存（不会重复执行），或载入最新名单核对。";
      render();
    }
  });
  await load();
}

function participantContinuationDormant(draft, nowSeconds = Date.now() / 1000) {
  if (!draft || ["created", "cancelled"].includes(draft.status)) return false;
  if (draft.dialogueState === "paused") return true;
  // Legacy cards do not have continuation timestamps and must keep their original behaviour.
  const lastRelatedAt = Number(draft.lastRelatedAt);
  const windowSeconds = Number(draft.continuationWindowSeconds ?? 180);
  return draft.dialogueState === "active" && Number.isFinite(lastRelatedAt) && lastRelatedAt > 0
    && Number.isFinite(windowSeconds) && windowSeconds >= 0
    && nowSeconds >= lastRelatedAt + windowSeconds;
}

function isLatestWorkflowMessage(message, kind, id) {
  const latestId = latestWorkflowOutboxId(kind, id);
  return latestId != null && latestId === String(message.metadata?.outboxId);
}

function latestWorkflowOutboxId(kind, id) {
  if (!id) return null;
  const field = kind === "provisioning" ? "groupProvisioningPlan" : "groupFormationSession";
  const idField = kind === "provisioning" ? "planId" : "sessionId";
  const latest = [...appState.outboxItems].reverse().find(
    (item) => item.payload?.[field]?.[idField] === id,
  );
  return latest ? String(latest.id) : null;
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
  const parserLabel = interpretationTrace.executionMode === "mock"
    ? "Mock 测试 · 未调用真实模型"
    : interpretationTrace.mode === "deterministic_fallback"
    ? "LLM 降级 · 规则兜底"
    : interpretationTrace.mode === "deterministic"
      ? "本轮规则解析"
      : session.brief?.extractionMode === "structured_llm"
        ? "LLM 语义增强"
        : "规则解析";
  const llmTraceTags = [];
  if (interpretationTrace.protocolVersion) {
    llmTraceTags.push(`协议 ${interpretationTrace.protocolVersion}`);
  }
  if (interpretationTrace.firstPassSchemaValid === false) {
    llmTraceTags.push("首轮结构化输出需修复");
  }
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
        ${workflowActionButton("feedback", "解释推荐", session.sourceMessageId, "为什么推荐这些 Agent？", "quiet")}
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
    const canConfirmSession = session.requesterId === appState.selectedMemberId
      && session.originGroupKey === appState.groupKey
      && (!session.expiresAt || Date.parse(session.expiresAt) > Date.now());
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
              <button type="button" class="formation-action primary" aria-label="确认建群" data-card-confirmation="legacy" data-instance-id="${escapeHtml(session.id)}" data-revision="${Number(session.revision)}" data-group-key="${escapeHtml(session.originGroupKey || "")}" data-requester-id="${escapeHtml(session.requesterId)}" data-unavailable="${canConfirmSession ? "false" : "true"}" ${appState.workflowRequesting || !canConfirmSession ? "disabled" : ""}>确认建群</button>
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
    <section class="formation-card" data-workflow-session-id="${escapeHtml(session.id)}" data-recommendation-revision="${escapeHtml(session.recommendationRevision || 1)}">
      <header class="formation-card-header">
        <div>
          <span class="formation-kicker">GM AGENT · 智能组队</span>
          <strong>${escapeHtml(session.brief?.groupNameSuggestion || "Agent 协作群")}</strong>
        </div>
        <span class="formation-status ${escapeHtml(session.status)}">${escapeHtml(statusLabels[session.status] || session.status)}</span>
      </header>
      <details class="formation-purpose"><summary>需求背景（当前限制以本卡条件为准）</summary><p>${escapeHtml(session.brief?.goal || session.rawPurpose || "")}</p></details>
      <strong>当前生效条件</strong>
      <div class="formation-constraints">${constraintTags.map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}</div>
      <p class="formation-purpose">人数上限不表示必须配满；需要固定人数时，请明确说明“恰好几位 Agent”。</p>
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
      <details class="formation-member-reasons">
        <summary>查看成员分工和推荐理由</summary>
        ${(team.agents || []).map((agent) => `<p><strong>${escapeHtml(agent.displayName)}</strong>：${escapeHtml(agent.reason || (agent.roles || []).join("、"))}</p>`).join("")}
      </details>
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

function planCardConfirmationButton(plan, label = "确认建群") {
  if (appState.selectedMemberId !== plan.requesterId) return '<span class="formation-linked-plan">请发起人在卡片上确认执行。</span>';
  const session = appState.formationSession;
  if (!session || session.id !== plan.sessionId) return workflowActionButton("load-plan-session", "载入确认信息", "", "", "quiet");
  const approved = plan.adapterPayload?.approvedInput?.session;
  const current = session.originGroupKey === appState.groupKey && session.requesterId === plan.requesterId
    && !!plan.id && Number.isInteger(Number(plan.revision)) && Number(plan.revision) >= 1
    && session.status === "selected" && Number(session.revision) >= 1
    && Number(approved?.revision) === Number(session.revision)
    && session.selectedRecommendationId === plan.selectedRecommendationId
    && JSON.stringify(session.selectedAgentIds || []) === JSON.stringify(plan.selectedAgentIds || [])
    && (!session.expiresAt || Date.parse(session.expiresAt) > Date.now());
  if (!current) return '<span class="formation-linked-plan">计划与当前方案版本不一致或已失效，请重新核对方案；尚未建群。</span>';
  return `<button type="button" class="formation-action primary" data-card-confirmation="legacy" data-instance-id="${escapeHtml(session.id)}" data-revision="${Number(session.revision)}" data-group-key="${escapeHtml(session.originGroupKey)}" data-requester-id="${escapeHtml(session.requesterId)}" data-plan-id="${escapeHtml(plan.id)}" data-plan-revision="${Number(plan.revision)}" data-unavailable="false" ${appState.workflowRequesting ? "disabled" : ""}>${escapeHtml(label)}</button>`;
}

function provisioningPlanCardHtml(context) {
  const plan = appState.provisioningPlan;
  if (!plan || plan.id !== context.planId) {
    return workflowLoadingCardHtml("正在载入建群计划…");
  }
  const statusLabels = {
    pending_approval: plan.highRisk ? "等待审批" : "等待确认",
    approved: "已批准",
    queued: "等待执行",
    provisioning: "创建中",
    needs_reconciliation: "需要核对结果",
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
      ${plan.requiredApprovalPermission
        ? (canApprove ? workflowActionButton("approve-plan", "审批通过（不创建群）", "", "", "primary") : "")
        : planCardConfirmationButton(plan)}
      ${workflowActionButton("cancel-plan", "取消计划", "", "", "danger")}
    `;
  } else if (plan.status === "approved") {
    callout = '<div class="provisioning-callout"><strong>审批已通过，尚未建群</strong><p>请发起人核对名单后，在本卡片上点击确认建群。</p></div>';
    actions = planCardConfirmationButton(plan);
  } else if (plan.status === "failed") {
    const compensation = (plan.steps || []).find((step) => step.name === "compensate_external_group");
    const failureTitle = compensation?.status === "succeeded" ? "建群失败，外部群已补偿处理"
      : compensation?.status === "failed" ? "建群失败，补偿未完成"
        : "建群执行失败";
    callout = `<div class="provisioning-callout risk"><strong>${escapeHtml(failureTitle)}</strong><p>${escapeHtml(plan.lastError || "未知错误")}</p></div>`;
    actions = `
      ${planCardConfirmationButton(plan, "确认重试建群")}
      ${workflowActionButton("cancel-plan", "取消计划", "", "", "danger")}
    `;
  } else if (plan.status === "needs_reconciliation") {
    callout = `<div class="provisioning-callout risk"><strong>外部执行结果尚待核对</strong><p>${escapeHtml(plan.lastError || "请核对实际群组状态，系统不会重复创建。")}</p></div>`;
    actions = planCardConfirmationButton(plan, "确认核对结果");
  } else if (plan.status === "queued") {
    callout = '<div class="provisioning-callout"><strong>建群请求已受理</strong><p>后台执行完成后会自动更新结果，可继续聊天。</p></div>';
    actions = workflowActionButton("cancel-plan", "取消计划", "", "", "danger");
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
    aliases: Array.isArray(member.aliases) ? member.aliases.filter(value => typeof value === "string") : [],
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
    aliases: member.aliases || [],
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
      participantDraft: payload.groupDraft || null,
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
