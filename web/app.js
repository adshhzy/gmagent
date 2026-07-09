const state = {
  activeTab: "decisions",
  lastRuntime: null,
  presets: [],
  selectedPresetId: "",
  presetMessages: [],
  presetIndex: -1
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
  llmSummary: document.querySelector("#llmSummary"),
  llmCallList: document.querySelector("#llmCallList"),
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
  if (currentPreset && currentPreset.author === author && currentPreset.text === text) {
    payload.id = currentPreset.id;
  }
  await postJson("/api/messages", payload);
  els.textInput.value = "";
  advancePresetAfterSend();
  await refresh();
});

els.demoBtn.addEventListener("click", async () => {
  await postJson("/api/demo", { forceMock: true, presetId: getSelectedPresetId() });
  await refresh();
});

els.realDemoBtn.addEventListener("click", async () => {
  await postJson("/api/demo", { forceMock: false, presetId: getSelectedPresetId() });
  await refresh();
});

els.loadPresetBtn.addEventListener("click", async () => {
  await loadSelectedPresetMessages();
});

els.presetSelect.addEventListener("change", async () => {
  state.selectedPresetId = getSelectedPresetId();
  await loadSelectedPresetMessages();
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

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    state.activeTab = tab.dataset.tab;
    document.querySelectorAll(".tab").forEach((item) => item.classList.toggle("active", item === tab));
    els.decisionList.classList.toggle("hidden", state.activeTab !== "decisions");
    els.candidateList.classList.toggle("hidden", state.activeTab !== "candidates");
  });
});

await loadPresetCatalog();
await refresh();
setInterval(refresh, 5000);

async function refresh() {
  const snapshot = await fetchJson("/api/state");
  render(snapshot);
}

function render(snapshot) {
  const llmCalls = snapshot.llmCalls || snapshot.llm_calls || [];
  renderMetrics(snapshot.metrics || {});
  renderAgentTasks(snapshot.agentTasks || snapshot.agent_tasks || []);
  renderMessages(snapshot.messages || []);
  renderTasks(snapshot.tasks || []);
  renderDecisions(snapshot.decisions || [], llmCalls);
  renderCandidates(snapshot.candidates || []);
  renderLlmCalls(llmCalls);
  updateRuntime(snapshot.decisions || []);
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
        ${chip("confidence", percent(task.confidence), "green")}
        ${chip("source", task.source || "unknown", "blue")}
      </div>
      <pre class="agent-task-draft">${escapeHtml(task.description || "")}</pre>
      ${renderList("参与", task.participants)}
      ${renderList("依赖", task.dependencies, "amber")}
      ${renderList("风险", task.risks, "red")}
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
      </div>
      ${task.description ? `<div class="message-text">${escapeHtml(task.description)}</div>` : ""}
      ${renderList("参与", task.participants)}
      ${renderList("要求", task.constraints, "blue")}
      ${renderList("风险", task.risks, "red")}
      ${renderList("依赖", task.dependencies)}
      ${renderList("证据", task.evidence_message_ids, "blue")}
    </article>
  `).join("");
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
    </article>
  `).join("");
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
    const gmDecision = { action: gmAction, should_speak: call.should_speak };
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
        ${group.confidence !== undefined && group.confidence !== null ? chip("confidence", percent(group.confidence), "green") : ""}
      </div>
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
  return `
    <div class="field-change">
      <span>${escapeHtml(label)}</span>
      <div>${escapeHtml(body)}</div>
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
    ignored: "忽略"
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

function formatInternalPolicy(source = {}) {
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

function externalActionColor(source = {}) {
  const action = getGmAction(source);
  if (["silence", "hold", "update_task"].includes(action)) return "blue";
  if (["create_agent_task", "suggest_agent_task"].includes(action)) return "green";
  return "amber";
}

function internalPolicyColor(source = {}) {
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
    merged_into_task: "当前轨迹内容已写入正式任务。"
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

function updateRuntime(decisions) {
  const latest = [...decisions].reverse().find((item) => item.model || item.source);
  if (!latest) {
    els.runtimeLine.textContent = "Intent monitor";
    return;
  }
  const mode = latest.used_mock ? "mock" : latest.source;
  els.runtimeLine.textContent = `${mode}${latest.model ? ` / ${latest.model}` : ""}`;
}

async function loadPresetCatalog() {
  const data = await fetchJson("/api/presets");
  state.presets = data.presets || [];
  state.selectedPresetId = state.presets[0]?.id || "";
  els.presetSelect.innerHTML = state.presets.map((preset) => `
    <option value="${escapeHtml(preset.id)}">${escapeHtml(preset.title)} (${preset.message_count})</option>
  `).join("");
  if (state.selectedPresetId) {
    els.presetSelect.value = state.selectedPresetId;
    await loadSelectedPresetMessages();
  }
}

async function loadSelectedPresetMessages() {
  const presetId = getSelectedPresetId();
  if (!presetId) return;
  const data = await fetchJson(`/api/preset-messages?presetId=${encodeURIComponent(presetId)}`);
  state.selectedPresetId = presetId;
  state.presetMessages = data.messages || [];
  state.presetIndex = state.presetMessages.length ? 0 : -1;
  loadCurrentPresetMessage(data.preset);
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
