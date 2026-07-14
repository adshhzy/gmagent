const state = {
  activeTab: "decisions",
  lastRuntime: null,
  modelConfig: null,
  presets: [],
  selectedPresetId: "",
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
  goldenCaseCount: 0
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
  batchRepeats: document.querySelector("#batchRepeats"),
  batchHistorySelect: document.querySelector("#batchHistorySelect"),
  startBatchEvaluationBtn: document.querySelector("#startBatchEvaluationBtn"),
  cancelBatchEvaluationBtn: document.querySelector("#cancelBatchEvaluationBtn"),
  llmSummary: document.querySelector("#llmSummary"),
  llmCallList: document.querySelector("#llmCallList"),
  modelSelect: document.querySelector("#modelSelect"),
  applyModelBtn: document.querySelector("#applyModelBtn"),
  modelStatus: document.querySelector("#modelStatus"),
  realDemoBtn: document.querySelector("#realDemoBtn"),
  demoBtn: document.querySelector("#demoBtn"),
  resetBtn: document.querySelector("#resetBtn"),
  messageSubmitBtn: document.querySelector("#messageSubmitBtn")
};

els.startBatchEvaluationBtn.addEventListener("click", async () => {
  const model = els.batchModelSelect.value;
  const difficulties = [...document.querySelectorAll('input[name="batchDifficulty"]:checked')]
    .map((input) => input.value);
  if (!model || !difficulties.length) return;
  const repeats = Math.max(1, Math.min(5, Number(els.batchRepeats.value || 1)));
  els.startBatchEvaluationBtn.disabled = true;
  try {
    state.batchJob = await postJson("/api/evaluation/batch", {
      model,
      difficulties,
      repeats
    });
    await loadBatchEvaluationJobs(state.batchJob.id);
  } finally {
    renderBatchEvaluation();
  }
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
  await postJson("/api/reset", {});
  state.presetIndex = state.presetMessages.length ? 0 : -1;
  state.presetCompleted = false;
  state.evaluationRuntime = null;
  loadCurrentPresetMessage();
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
await loadBatchEvaluationJobs();
await refresh();
setInterval(refresh, 5000);
setInterval(refreshBatchEvaluation, 2000);

async function refresh() {
  const snapshot = await fetchJson("/api/state");
  if (state.scenarioSource === "golden" && getSelectedPresetId()) {
    try {
      state.evaluationScore = await fetchJson(`/api/evaluation?presetId=${encodeURIComponent(getSelectedPresetId())}`);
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
      openai: "OpenAI"
    };
    const grouped = modelOptions.reduce((result, option) => {
      const provider = option.provider || "openai";
      if (!result[provider]) result[provider] = [];
      result[provider].push(option);
      return result;
    }, {});
    els.modelSelect.innerHTML = ["deepseek", "modelarts", "bailian", "openai"]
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
  const apiReady = Boolean(config.api_key_configured ?? config.apiKeyConfigured);
  const providerStatus = config.provider_status || config.providerStatus || {};
  const currentStatus = providerStatus[currentProvider] || {};
  const providerNames = { deepseek: "DeepSeek 官方", modelarts: "ModelArts", bailian: "百炼", openai: "OpenAI" };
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
  els.batchRepeats.disabled = anyActive;
  document.querySelectorAll('input[name="batchDifficulty"]').forEach((input) => {
    input.disabled = anyActive;
  });

  if (!job) {
    els.batchEvaluationStatus.textContent = "未运行";
    const caseCount = state.goldenCaseCount ? ` ${state.goldenCaseCount} 个` : "";
    els.batchEvaluationBody.innerHTML = `<div class="evaluation-score-empty">选择模型后可一键并发运行全部${caseCount}黄金样本。</div>`;
    return;
  }

  const summary = job.summary || {};
  const operational = summary.operational || {};
  const caseResults = job.case_results || [];
  const validModelResults = caseResults.filter((item) => {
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
    const reliabilityClass = fallbackCalls || failedCalls ? "warning" : "ok";
    const reliabilityText = failedCalls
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
        <td>${escapeHtml(formatDuration(item.duration_ms || 0))}</td>
      </tr>
    `;
  }).join("");
  const jobError = job.error
    ? `<div class="batch-error"><strong>作业错误</strong><span>${escapeHtml(job.error)}</span></div>`
    : "";

  els.batchEvaluationBody.innerHTML = `
    <div class="batch-run-head">
      <div><strong>${escapeHtml(job.model)}</strong><span>${escapeHtml(formatBatchStatus(job.status))} · ${escapeHtml((job.difficulties || []).map(formatGoldenDifficulty).join("、"))} · 每例 ${escapeHtml(job.repeats || 1)} 次 · 并发 ${escapeHtml(job.concurrency || 1)}</span></div>
      <span>${escapeHtml(formatBatchTime(job.created_at))}</span>
    </div>
    <div class="batch-progress" aria-label="批量测评进度"><i style="width:${Math.round(progressRatio * 100)}%"></i></div>
    <div class="batch-current">${escapeHtml(currentLine)}</div>
    ${jobError}
    <div class="batch-summary-strip">
      ${batchSummaryMetric("平均分", formatScore(summary.average_score))}
      ${batchSummaryMetric("纯模型均分", formatScore(validModelAverage))}
      ${batchSummaryMetric("通过率", percent(summary.pass_rate || 0))}
      ${batchSummaryMetric("有效运行", `${validModelRuns}/${summary.scored_runs || caseResults.length}`)}
      ${batchSummaryMetric("Token", formatTokenCount(operational.total_tokens || 0))}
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
    </div>
    <section class="batch-case-section">
      <div class="batch-section-head"><h3>逐例结果</h3><span>${escapeHtml(`${(job.case_results || []).length} 条`)}</span></div>
      <div class="batch-table-scroll">
        <table class="batch-case-table">
          <thead><tr><th>样本</th><th>难度</th><th>得分</th><th>结果</th><th>未通过原因</th><th>调用可靠性</th><th>Token</th><th>耗时</th></tr></thead>
          <tbody>${caseRows || '<tr><td colspan="8" class="muted">等待首个样本完成</td></tr>'}</tbody>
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
    model_call_failed: "真实模型调用失败"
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
        ${chip("规格完整度", readinessLabel(task), readinessColor(task))}
        ${chip("建议", task.suggestion_ready ? "可建议" : "暂不建议", task.suggestion_ready ? "green" : "amber")}
        ${chip("派发", task.dispatch_ready ? "可派发" : "待确认", task.dispatch_ready ? "green" : "amber")}
        ${task.source_track_id ? chip("来源轨迹", `${task.source_track_id} · r${task.source_track_revision || 1}`, "blue") : ""}
        ${task.source_task_id ? chip("正式任务", task.source_task_id, "green") : ""}
        ${chip("confidence", percent(task.confidence), "green")}
        ${chip("source", task.source || "unknown", "blue")}
      </div>
      <pre class="agent-task-draft">${escapeHtml(task.description || "")}</pre>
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
        ${renderReasonCodes(decision.reason_codes)}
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
    const eventOperations = call.event_operations || (call.intent_result?.task_events || []).map((event) => event.operation);
    const eventLinks = call.event_links || (call.intent_result?.task_events || []).map((event) => ({ link_type: event.link_type, link_id: event.link_id }));
    const contextLinks = call.intent_result?.context_links || [];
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
          ${Number(call.attempt_count || 1) > 1 ? chip("attempts", `${call.attempt_count} 次`, "amber") : ""}
          ${call.failure_category ? chip("failure", formatLlmFailureCategory(call.failure_category), "amber") : ""}
          ${(call.schema_repairs || []).length ? chip("repairs", `${call.schema_repairs.length}`, "amber") : ""}
          ${call.decision_override ? chip("override", call.decision_override, "amber") : ""}
          ${chip("task", formatTaskEffectLabel(call), call.task_modified ? "green" : call.task_effect_type === "candidate" ? "amber" : "blue")}
        </div>
        ${fallbackWarning ? `<div class="llm-fallback-warning">${escapeHtml(fallbackWarning)}</div>` : ""}
        <div class="message-text">${escapeHtml(call.author || "")}: ${escapeHtml(call.text || "")}</div>
        <div class="chips">
          ${chip("input", `in ${usage.input_tokens || call.input_tokens || 0}`, "blue")}
          ${chip("output", `out ${usage.output_tokens || call.output_tokens || 0}`, "blue")}
          ${chip("operations", eventOperations.length ? eventOperations.join(" / ") : "none", "amber")}
          ${eventLinks.map((link) => chip("link", formatEventLink(link), "blue")).join("")}
          ${contextLinks.map((link) => chip("关联", `${link.task_title} · ${link.relation}`, "blue")).join("")}
          ${chip("external", formatExternalAction(gmDecision), externalActionColor(gmDecision))}
          ${chip("policy", formatInternalPolicy(gmDecision), internalPolicyColor(gmDecision))}
        </div>
        <div class="decision-line"><span>外部动作</span><strong>${escapeHtml(formatExternalAction(gmDecision))}</strong></div>
        <div class="decision-line"><span>内部策略</span><strong>${escapeHtml(formatInternalPolicy(gmDecision))}</strong></div>
        <div class="decision-line"><span>决策理由</span><div>${escapeHtml(gmReason)}</div></div>
        ${renderReasonCodes(call.gm_reason_codes || call.intent_result?.gm_agent_decision?.reason_codes)}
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
  return `
    <div class="track-note ${Number(item.readiness_score || 0) >= 75 ? "" : "attention"}">
      ${escapeHtml(summary || `规格完整度 ${readinessLabel(item)}`)}
      <span>建议：${item.suggestion_ready ? "可生成执行建议" : "暂不建议"} · 派发：${item.dispatch_ready ? "可以派发" : "仍需确认"}</span>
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
    await loadSelectedPresetMessages();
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
  const shouldReset = state.scenarioSource === "golden"
    || (state.lastLoadedScenarioSource && state.lastLoadedScenarioSource !== state.scenarioSource);
  if (shouldReset) {
    await postJson("/api/reset", {});
  }
  await postJson("/api/scenario-context", { groupMembers: data.group_members || [] });
  state.selectedPresetId = presetId;
  state.presetMessages = data.messages || [];
  state.presetGroupMembers = data.group_members || [];
  state.presetIndex = state.presetMessages.length ? 0 : -1;
  state.presetCompleted = false;
  state.scenarioEvaluation = data.evaluation || null;
  state.evaluationScore = state.scenarioSource === "golden"
    ? await fetchJson(`/api/evaluation?presetId=${encodeURIComponent(presetId)}`)
    : null;
  state.evaluationRuntime = null;
  state.lastLoadedScenarioSource = state.scenarioSource;
  loadCurrentPresetMessage(data.preset);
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
  els.textInput.value = current.text || "";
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
    if (currentPreset.timestamp) payload.timestamp = currentPreset.timestamp;
  }

  state.messageSubmitting = true;
  updateInteractionLocks();
  try {
    let result = await postJson("/api/messages", payload);
    if (automatic && state.scenarioSource === "golden" && isCurrentPresetMessage) {
      result = await applyGoldenHumanAction(currentPreset.id, result);
    }
    if (state.scenarioSource === "golden" && isCurrentPresetMessage) {
      state.evaluationRuntime = {
        messageId: currentPreset.id,
        result
      };
    }
    els.textInput.value = "";
    advancePresetAfterSend();
    await refresh();
    return result;
  } finally {
    state.messageSubmitting = false;
    updateInteractionLocks();
  }
}

async function runPresetToEnd() {
  if (!state.presetMessages.length) {
    await loadSelectedPresetMessages();
  }
  if (!state.presetMessages.length || state.presetIndex < 0) return;

  await postJson("/api/scenario-context", {
    groupMembers: state.presetGroupMembers || []
  });

  if (state.presetCompleted) {
    await postJson("/api/reset", {});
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
      els.textInput.value = current.text || "";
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

  const actionResult = await postJson("/api/evaluation/human-action", {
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
    els.authorInput,
    els.textInput,
    els.messageSubmitBtn
  ];
  controls.forEach((control) => {
    if (control) control.disabled = locked;
  });
  document.querySelectorAll("[data-scenario-source]").forEach((button) => {
    button.disabled = locked;
  });

  if (!els.autoRunPresetBtn) return;
  els.autoRunPresetBtn.disabled = (
    !state.presetMessages.length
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
