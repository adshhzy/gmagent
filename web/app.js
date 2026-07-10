const state = {
  activeTab: "decisions",
  lastRuntime: null,
  modelConfig: null,
  presets: [],
  selectedPresetId: "",
  presetMessages: [],
  presetIndex: -1,
  scenarioSource: "regular",
  scenarioEvaluation: null,
  evaluationRuntime: null,
  lastLoadedScenarioSource: null
};

const els = {
  runtimeLine: document.querySelector("#runtimeLine"),
  metrics: document.querySelector("#metrics"),
  agentTaskCount: document.querySelector("#agentTaskCount"),
  agentTaskList: document.querySelector("#agentTaskList"),
  taskCount: document.querySelector("#taskCount"),
  messageForm: document.querySelector("#messageForm"),
  authorInput: document.querySelector("#authorInput"),
  textInput: document.querySelector("#textInput"),
  messageList: document.querySelector("#messageList"),
  taskList: document.querySelector("#taskList"),
  decisionList: document.querySelector("#decisionList"),
  candidateList: document.querySelector("#candidateList"),
  loadPresetBtn: document.querySelector("#loadPresetBtn"),
  presetSelect: document.querySelector("#presetSelect"),
  prevPresetBtn: document.querySelector("#prevPresetBtn"),
  nextPresetBtn: document.querySelector("#nextPresetBtn"),
  presetProgress: document.querySelector("#presetProgress"),
  presetCurrent: document.querySelector("#presetCurrent"),
  evaluationPanel: document.querySelector("#evaluationPanel"),
  evaluationProgress: document.querySelector("#evaluationProgress"),
  evaluationBody: document.querySelector("#evaluationBody"),
  llmSummary: document.querySelector("#llmSummary"),
  llmCallList: document.querySelector("#llmCallList"),
  modelSelect: document.querySelector("#modelSelect"),
  applyModelBtn: document.querySelector("#applyModelBtn"),
  modelStatus: document.querySelector("#modelStatus"),
  realDemoBtn: document.querySelector("#realDemoBtn"),
  demoBtn: document.querySelector("#demoBtn"),
  resetBtn: document.querySelector("#resetBtn")
};

els.messageForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = els.textInput.value.trim();
  if (!text) return;
  const author = els.authorInput.value.trim() || "anonymous";
  const currentPreset = state.presetMessages[state.presetIndex];
  const payload = {
    author,
    text,
    groupId: state.presetMessages.length ? getSelectedPresetId() : "web"
  };
  const isCurrentPresetMessage = Boolean(
    currentPreset && currentPreset.author === author && currentPreset.text === text
  );
  if (isCurrentPresetMessage) {
    payload.id = currentPreset.id;
  }
  const result = await postJson("/api/messages", payload);
  if (state.scenarioSource === "golden" && isCurrentPresetMessage) {
    state.evaluationRuntime = {
      messageId: currentPreset.id,
      result
    };
  }
  els.textInput.value = "";
  advancePresetAfterSend();
  await refresh();
});

els.demoBtn.addEventListener("click", async () => {
  await postJson("/api/demo", {
    forceMock: true,
    presetId: getSelectedPresetId(),
    presetSource: state.scenarioSource
  });
  await refresh();
});

els.realDemoBtn.addEventListener("click", async () => {
  await postJson("/api/demo", {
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

els.presetSelect.addEventListener("change", async () => {
  state.selectedPresetId = getSelectedPresetId();
  await loadSelectedPresetMessages();
});

document.querySelectorAll("[data-scenario-source]").forEach((button) => {
  button.addEventListener("click", async () => {
    const source = button.dataset.scenarioSource;
    if (!source || source === state.scenarioSource) return;
    state.scenarioSource = source;
    state.selectedPresetId = "";
    state.presetMessages = [];
    state.presetIndex = -1;
    state.scenarioEvaluation = null;
    state.evaluationRuntime = null;
    renderScenarioSourceToggle();
    await loadPresetCatalog();
  });
});

els.prevPresetBtn.addEventListener("click", () => {
  if (!state.presetMessages.length) return;
  state.presetIndex = Math.max(0, state.presetIndex - 1);
  loadCurrentPresetMessage();
});

els.nextPresetBtn.addEventListener("click", () => {
  if (!state.presetMessages.length) return;
  state.presetIndex = Math.min(state.presetMessages.length - 1, state.presetIndex + 1);
  loadCurrentPresetMessage();
});

els.resetBtn.addEventListener("click", async () => {
  await postJson("/api/reset", {});
  await refresh();
});

els.candidateList.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-candidate-action]");
  if (!button) return;
  const candidateId = button.dataset.candidateId;
  const action = button.dataset.candidateAction;
  if (!candidateId || !action) return;
  button.disabled = true;
  try {
    await postJson(`/api/candidates/${encodeURIComponent(candidateId)}/${action}`, {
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

await loadModelConfig();
await loadPresetCatalog();
await refresh();
setInterval(refresh, 5000);

async function refresh() {
  const snapshot = await fetchJson("/api/state");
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
  renderAgentTasks(snapshot.agentTasks || snapshot.agent_tasks || []);
  renderMessages(snapshot.messages || []);
  renderTasks(snapshot.tasks || []);
  renderDecisions(snapshot.decisions || [], llmCalls);
  renderCandidates(snapshot.candidates || []);
  renderLlmCalls(llmCalls);
  renderEvaluationPanel(snapshot);
  updateRuntime(snapshot.decisions || [], modelConfig);
}

async function loadModelConfig() {
  const config = await fetchJson("/api/models");
  state.modelConfig = config;
  renderModelConfig(config);
}

function renderModelConfig(config = {}) {
  const models = config.available_models || config.availableModels || [];
  const current = config.current_model || config.currentModel || "";
  const options = models.includes(current) ? models : [current, ...models].filter(Boolean);
  const existingOptions = Array.from(els.modelSelect.options).map((option) => option.value);
  if (existingOptions.join("\n") !== options.join("\n")) {
    els.modelSelect.innerHTML = options.map((model) => `
      <option value="${escapeHtml(model)}">${escapeHtml(model)}</option>
    `).join("");
  }
  if (document.activeElement !== els.modelSelect) {
    els.modelSelect.value = current;
  }
  const apiReady = Boolean(config.api_key_configured ?? config.apiKeyConfigured);
  els.modelStatus.textContent = apiReady
    ? `OpenAI 已配置 · ${options.length} 个模型`
    : `无 API Key · ${options.length} 个模型`;
  els.modelStatus.classList.toggle("ready", apiReady);
  els.modelStatus.title = current ? `当前模型：${current}` : "";
}

function renderMetrics(metrics) {
  const items = [
    ["总消息", metrics.totalMessages || 0],
    ["已分析", metrics.analyzedMessages || 0],
    ["已跳过", metrics.skippedMessages || 0],
    ["已提交", metrics.committedEvents || 0],
    ["待确认", metrics.candidateEvents || 0],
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
  els.agentTaskCount.textContent = String(agentTasks.length);
  const recent = [...agentTasks].slice(-10).reverse();
  if (!recent.length) {
    els.agentTaskList.innerHTML = `<div class="empty compact-empty">暂无可派发 Agent 任务</div>`;
    return;
  }
  els.agentTaskList.innerHTML = recent.map((task) => `
    <article class="agent-task">
      <div class="task-title">
        <strong>${escapeHtml(task.title || "未命名 Agent 任务")}</strong>
        <span class="status">${escapeHtml(formatAgentTaskStatus(task.status || "ready"))}</span>
      </div>
      <div class="chips">
        ${chip("action", task.decision_action || "create_agent_task", "amber")}
        ${chip("agent", task.target_agent || "未指定 Agent", "blue")}
        ${chip("deadline", task.deadline || "未定", "amber")}
        ${chip("readiness", readinessLabel(task), readinessColor(task))}
        ${chip("confidence", percent(task.confidence), "green")}
        ${chip("source", task.source || "unknown", "blue")}
      </div>
      <pre class="agent-task-draft">${escapeHtml(task.description || "")}</pre>
      ${renderList("参与", task.participants)}
      ${renderList("依赖", task.dependencies, "amber")}
      ${renderList("风险", task.risks, "red")}
      ${renderReadinessNotice(task)}
      ${renderList("证据", task.evidence_message_ids, "blue")}
      <div class="decision-line"><span>理由</span><div>${escapeHtml(task.decision_reason || "")}</div></div>
    </article>
  `).join("");
}

function renderMessages(messages) {
  const recent = [...messages].slice(-30).reverse();
  if (!recent.length) {
    els.messageList.innerHTML = `<div class="empty">暂无消息</div>`;
    return;
  }
  els.messageList.innerHTML = recent.map((message) => `
    <article class="message">
      <div class="message-meta">
        <span class="message-author">${escapeHtml(message.author)}</span>
        <span class="message-time">${formatTime(message.timestamp)}</span>
        <span class="chip">${escapeHtml(message.id)}</span>
      </div>
      <div class="message-text">${escapeHtml(message.text)}</div>
    </article>
  `).join("");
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
        ${chip("runnable", task.is_runnable ? "可执行" : "待补齐", task.is_runnable ? "green" : "amber")}
        ${chip("readiness", readinessLabel(task), readinessColor(task))}
      </div>
      ${task.description ? `<div class="message-text">${escapeHtml(task.description)}</div>` : ""}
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

function renderDecisions(decisions, calls = []) {
  const recent = [...decisions].slice(-30).reverse();
  const callsByMessage = new Map(calls.map((call) => [call.message_id, call]));
  if (!recent.length) {
    els.decisionList.innerHTML = `<div class="empty">暂无决策</div>`;
    return;
  }
  els.decisionList.innerHTML = recent.map((decision) => {
    const linkedCall = callsByMessage.get(decision.message_id) || null;
    return `
      <article class="decision">
        <div class="item-meta">
          ${chip("external", formatExternalAction(decision), externalActionColor(decision))}
          ${chip("policy", formatInternalPolicy(decision), internalPolicyColor(decision))}
          ${chip(decision.source, decision.used_mock ? "mock" : decision.source, "blue")}
          ${decision.decision_override ? chip("override", decision.decision_override, "amber") : ""}
          ${chip("confidence", percent(decision.confidence), "green")}
        </div>
        <div class="decision-line"><span>外部动作</span><strong>${escapeHtml(formatExternalAction(decision))}</strong></div>
        <div class="decision-line"><span>内部策略</span><strong>${escapeHtml(formatInternalPolicy(decision))}</strong></div>
        <div class="decision-line"><span>理由</span><div>${escapeHtml(decision.reason || "")}</div></div>
        ${renderDecisionIntentContext(decision, linkedCall)}
        ${decision.message_draft ? `<div class="muted">${escapeHtml(decision.message_draft)}</div>` : ""}
      </article>
    `;
  }).join("");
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
        ${chip(candidate.event.event_type, candidate.event.event_type, "amber")}
        ${chip("state", formatIntentTrackStatus(candidate), intentTrackStatusColor(candidate))}
        ${chip("confidence", percent(candidate.event.confidence), "green")}
      </div>
      <strong>${escapeHtml(candidate.event.task_title)}</strong>
      ${renderIntentTrackNotice(candidate)}
      <div class="candidate-reason">${escapeHtml(formatIntentTrackReason(candidate.reason))}</div>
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

function renderLlmCalls(calls) {
  const totalTokens = calls.reduce((sum, call) => sum + Number(call.total_tokens || call.usage?.total_tokens || 0), 0);
  const latencies = calls.map((call) => Number(call.latency_ms || 0)).filter((value) => value > 0);
  const avgLatency = latencies.length
    ? Math.round(latencies.reduce((sum, value) => sum + value, 0) / latencies.length)
    : 0;
  els.llmSummary.textContent = `${calls.length} 次 / ${totalTokens} tokens / avg ${avgLatency}ms`;

  const recent = [...calls].slice(-30).reverse();
  if (!recent.length) {
    els.llmCallList.innerHTML = `<div class="empty">暂无 LLM 调用</div>`;
    return;
  }

  els.llmCallList.innerHTML = recent.map((call) => {
    const usage = call.usage || {};
    const gmReason = call.gm_reason || call.intent_result?.gm_agent_decision?.reason || "";
    const gmAction = call.gm_action || call.intent_result?.gm_agent_decision?.action || "silence";
    const gmDecision = {
      action: gmAction,
      external_action: call.external_action || call.intent_result?.gm_agent_decision?.external_action,
      internal_policy: call.internal_policy || call.intent_result?.gm_agent_decision?.internal_policy,
      should_speak: call.should_speak
    };
    const resultJson = JSON.stringify(call.intent_result || {}, null, 2);
    return `
      <article class="llm-call">
        <div class="item-meta">
          ${chip("provider", call.used_mock ? "mock" : call.provider, call.used_mock ? "amber" : "blue")}
          ${chip("model", call.model || "unknown", "blue")}
          ${chip("latency", `${call.latency_ms || 0}ms`, "green")}
          ${chip("tokens", `${usage.total_tokens || call.total_tokens || 0} tokens`, "amber")}
          ${chip("events", `${call.event_count || 0} events`, "green")}
          ${call.decision_override ? chip("override", call.decision_override, "amber") : ""}
          ${chip("task", formatTaskEffectLabel(call), call.task_modified ? "green" : call.task_effect_type === "candidate" ? "amber" : "blue")}
        </div>
        <div class="message-text">${escapeHtml(call.author || "")}: ${escapeHtml(call.text || "")}</div>
        <div class="chips">
          ${chip("input", `in ${usage.input_tokens || call.input_tokens || 0}`, "blue")}
          ${chip("output", `out ${usage.output_tokens || call.output_tokens || 0}`, "blue")}
          ${chip("operation", call.operation || "none", "amber")}
          ${chip("external", formatExternalAction(gmDecision), externalActionColor(gmDecision))}
          ${chip("policy", formatInternalPolicy(gmDecision), internalPolicyColor(gmDecision))}
        </div>
        <div class="decision-line"><span>外部动作</span><strong>${escapeHtml(formatExternalAction(gmDecision))}</strong></div>
        <div class="decision-line"><span>内部策略</span><strong>${escapeHtml(formatInternalPolicy(gmDecision))}</strong></div>
        <div class="decision-line"><span>决策理由</span><div>${escapeHtml(gmReason)}</div></div>
        ${renderTaskEffect(call)}
        <details>
          <summary>查看结构化返回</summary>
          <pre>${escapeHtml(resultJson)}</pre>
        </details>
      </article>
    `;
  }).join("");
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
        ${group.candidate_updated ? chip("track", "续写已有轨迹", "amber") : ""}
        ${Array.isArray(group.resolved_candidate_ids) && group.resolved_candidate_ids.length ? chip("merged", `并入 ${group.resolved_candidate_ids.length} 条变更`, "green") : ""}
        ${group.task_title ? chip("task", group.task_title, "blue") : ""}
        ${group.candidate_id ? chip("change", group.candidate_id, "amber") : ""}
        ${Number(group.match_score || 0) > 0 ? chip("match", `匹配 ${group.match_score}`, "blue") : ""}
        ${group.confidence !== undefined && group.confidence !== null ? chip("confidence", percent(group.confidence), "green") : ""}
      </div>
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
  return ["pending_new_intent", "pending_task_change", "reopened_task_change", "pending"].includes(getIntentTrackState(candidate));
}

function formatIntentTrackStatus(candidate = {}) {
  const state = typeof candidate === "string" ? candidate : getIntentTrackState(candidate);
  const labels = {
    pending_new_intent: "新意图待确认",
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
  if (state === "reopened_task_change" || state === "pending_task_change") return "amber";
  return "blue";
}

function renderIntentTrackNotice(candidate = {}) {
  const state = getIntentTrackState(candidate);
  const targetTask = candidate.target_task_id || candidate.merged_task_id;
  const notices = {
    pending_new_intent: "这是一条尚未合入正式任务的新意图轨迹。",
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
  return `
    <div class="track-note ${Number(item.readiness_score || 0) >= 75 ? "" : "attention"}">
      ${escapeHtml(summary || `可执行性 ${readinessLabel(item)}`)}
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
  const selectedModel = modelConfig?.current_model || modelConfig?.currentModel || "";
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
    await loadSelectedPresetMessages();
  } else {
    state.scenarioEvaluation = null;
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
  const shouldReset = state.scenarioSource === "golden"
    || (state.lastLoadedScenarioSource && state.lastLoadedScenarioSource !== state.scenarioSource);
  if (shouldReset) {
    await postJson("/api/reset", {});
  }
  await postJson("/api/scenario-context", { groupMembers: data.group_members || [] });
  state.selectedPresetId = presetId;
  state.presetMessages = data.messages || [];
  state.presetIndex = state.presetMessages.length ? 0 : -1;
  state.scenarioEvaluation = data.evaluation || null;
  state.evaluationRuntime = null;
  state.lastLoadedScenarioSource = state.scenarioSource;
  loadCurrentPresetMessage(data.preset);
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
  els.textInput.value = current.text || "";
  els.presetProgress.textContent = `${state.presetIndex + 1}/${state.presetMessages.length}`;
  els.presetCurrent.textContent = `${selectedPreset?.title || "预设对话"} · ${current.author}: ${current.text}`;
  renderEvaluationPanel();
}

function advancePresetAfterSend() {
  if (!state.presetMessages.length || state.presetIndex < 0) return;
  if (state.presetIndex >= state.presetMessages.length - 1) {
    els.presetProgress.textContent = "已完成";
    els.presetCurrent.textContent = "预设对话已发送完。";
    return;
  }
  state.presetIndex += 1;
  loadCurrentPresetMessage();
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

  const expectedDecision = checkpoint?.decision || null;
  const expectedTrackStates = checkpoint?.track_states || [];
  const expectedFormalTasks = checkpoint?.formal_tasks || [];
  const actualCandidates = actualSnapshot.candidates || [];
  const actualTasks = actualSnapshot.tasks || [];
  const decisionComparison = compareGoldenDecision(expectedDecision, actualDecision);
  const trackComparison = compareGoldenTrackStates(expectedTrackStates, actualCandidates);
  const taskComparison = compareGoldenTaskCount(expectedFormalTasks, actualTasks);
  const agentComparison = compareGoldenAgentAction(checkpoint?.agent_action, actualAgentTask, actualDecision);
  const checkpointStatus = checkpoint ? "当前句存在 checkpoint" : "当前句无 checkpoint";

  els.evaluationProgress.textContent = runtime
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
        <strong>${escapeHtml(candidate.event?.task_title || candidate.id || "未命名轨迹")}</strong>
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

  const humanActionMarkup = checkpoint?.human_action
    ? `<div class="evaluation-next-step"><strong>黄金后续人工动作</strong><span>${escapeHtml(formatGoldenHumanAction(checkpoint.human_action, trackByKey))}</span></div>`
    : "";

  els.evaluationBody.innerHTML = `
    <div class="evaluation-summary">
      ${chip("难度", formatGoldenDifficulty(evaluation.difficulty), goldenDifficultyColor(evaluation.difficulty))}
      ${chip("消息", messageId || "未选择", "blue")}
      ${message ? chip("发言人", message.author || "anonymous", "blue") : ""}
      ${checkpoint ? chip("checkpoint", "是", "green") : chip("checkpoint", "否", "amber")}
    </div>
    <section class="evaluation-turn">
      <div>
        <h3>本句黄金标签</h3>
        ${expectedMessageMarkup}
      </div>
      <div>
        <h3>本次实际结果</h3>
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

function compareGoldenDecision(expected, actual) {
  if (!expected) return {state: "not_applicable", text: "无硬性期望"};
  if (!actual) return {state: "pending", text: "等待实际调用"};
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
    mismatch: "red",
    pending: "amber",
    not_applicable: "blue"
  };
  const labels = {
    matched: "匹配",
    mismatch: "不匹配",
    pending: "待运行",
    not_applicable: "无断言"
  };
  return chip("comparison", labels[comparison.state] || comparison.state, colors[comparison.state] || "blue");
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

function formatTrackNames(trackKeys, trackByKey) {
  if (!Array.isArray(trackKeys) || !trackKeys.length) return "无明确轨迹，应澄清或忽略";
  return trackKeys.map((key) => trackByKey.get(key)?.canonical_title || key).join("；");
}

function formatActualEvents(events) {
  if (!events.length) return "无任务事件";
  return events.map((event) => event.task_title || event.event_type || "未命名事件").join("；");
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

function formatAgentTaskStatus(status) {
  const labels = {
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
