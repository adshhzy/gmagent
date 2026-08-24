import { renderV65CallPhases } from "/v65-observability.js";

const TERMINAL_STATUSES = new Set(["completed", "failed", "superseded", "cancelled"]);
const POLL_INTERVAL_MS = 250;

const scenarios = {
  risk: {
    key: "risk",
    title: "客户风险排查",
    accent: "#0d655b",
    messages: [
      "华东区最近连续出现重点客户流失信号，请先梳理异常账户、合同金额和近期投诉。",
      "风险报告本周五上午提交，除数据分析外还要补充合规判断和客户挽回优先级。",
      "交付物调整为一页管理摘要和完整风险清单，所有结论必须能追溯到数据来源。",
      "高风险客户请单独给出处置负责人、首轮沟通时间和升级条件。",
      "最终版本发出前安排一次数据复核与合规审查。",
    ],
    agents: [
      ["risk-data-agent", "RiskDataAgent", ["data_analysis", "customer_risk"]],
      ["compliance-agent", "ComplianceAgent", ["compliance_review", "legal_review"]],
      ["report-agent", "ReportAgent", ["report_generation", "executive_summary"]],
    ],
  },
  release: {
    key: "release",
    title: "版本发布保障",
    accent: "#28647f",
    messages: [
      "下周三的新版本发布需要完成接口压测、核心链路巡检和容量风险评估。",
      "同时准备故障演练和回滚手册，发布前一天完成评审。",
      "压测结果要覆盖峰值流量两倍的场景，并明确每个瓶颈的负责人。",
      "如果支付或库存链路不达标，发布决策必须自动转为待确认。",
      "最终交付一份发布检查表、演练记录和回滚触发条件。",
    ],
    agents: [
      ["performance-agent", "PerformanceAgent", ["performance_test", "capacity_planning"]],
      ["sre-agent", "SREAgent", ["incident_drill", "release_safety"]],
      ["release-agent", "ReleaseManagerAgent", ["release_planning", "rollback_design"]],
    ],
  },
  supplier: {
    key: "supplier",
    title: "供应商履约恢复",
    accent: "#9a5a20",
    messages: [
      "核心供应商本周再次延期，请梳理延期原因、受影响订单和未来两周的交付缺口。",
      "需要同步评估替代供应商、加急运输和库存调拨三种恢复路径。",
      "合同违约和索赔条款也要审核，但不要影响现场先恢复供货。",
      "明天下午给出推荐方案，标明成本、时效、风险和决策依赖。",
      "最终方案需要采购、供应链和法务三方可以直接执行。",
    ],
    agents: [
      ["supply-agent", "SupplyChainAgent", ["supply_analysis", "recovery_planning"]],
      ["procurement-agent", "ProcurementAgent", ["supplier_sourcing", "cost_analysis"]],
      ["legal-agent", "ContractLegalAgent", ["contract_review", "claim_assessment"]],
    ],
  },
  campaign: {
    key: "campaign",
    title: "市场活动筹备",
    accent: "#75589b",
    messages: [
      "下月新品活动需要形成渠道预算、内容素材排期和核心效果指标。",
      "请把线上投放、合作伙伴和线下活动拆开测算，避免重复计算转化。",
      "素材初稿提前到本月二十五日，品牌和法务需要并行审核。",
      "预算方案增加保守、基准和进取三档，并写清调整触发条件。",
      "最终交付活动日历、预算表、指标看板定义和风险预案。",
    ],
    agents: [
      ["media-agent", "MediaPlanningAgent", ["channel_planning", "budget_modeling"]],
      ["content-agent", "ContentAgent", ["content_planning", "asset_scheduling"]],
      ["analytics-agent", "CampaignAnalyticsAgent", ["metric_design", "attribution_analysis"]],
    ],
  },
};

const scenarioOrder = ["risk", "release", "supplier", "campaign"];

const elements = {
  connectionStatus: document.querySelector("#connectionStatus"),
  runForm: document.querySelector("#runForm"),
  groupCount: document.querySelector("#groupCount"),
  messagesPerGroup: document.querySelector("#messagesPerGroup"),
  submitInterval: document.querySelector("#submitInterval"),
  scenarioMode: document.querySelector("#scenarioMode"),
  forceMock: document.querySelector("#forceMock"),
  modelModeHint: document.querySelector("#modelModeHint"),
  startRunBtn: document.querySelector("#startRunBtn"),
  stopRunBtn: document.querySelector("#stopRunBtn"),
  cleanupRunBtn: document.querySelector("#cleanupRunBtn"),
  runIdLabel: document.querySelector("#runIdLabel"),
  storageBackend: document.querySelector("#storageBackend"),
  workerCount: document.querySelector("#workerCount"),
  debounceValue: document.querySelector("#debounceValue"),
  intentBatchValue: document.querySelector("#intentBatchValue"),
  globalQueue: document.querySelector("#globalQueue"),
  systemAdvice: document.querySelector("#systemAdvice"),
  historyNotice: document.querySelector("#historyNotice"),
  historyNoticeTitle: document.querySelector("#historyNoticeTitle"),
  historyNoticeDetail: document.querySelector("#historyNoticeDetail"),
  metricProgress: document.querySelector("#metricProgress"),
  metricProgressHint: document.querySelector("#metricProgressHint"),
  metricQueued: document.querySelector("#metricQueued"),
  metricProcessing: document.querySelector("#metricProcessing"),
  metricPeak: document.querySelector("#metricPeak"),
  metricPeakHint: document.querySelector("#metricPeakHint"),
  metricRealLlm: document.querySelector("#metricRealLlm"),
  metricRealLlmHint: document.querySelector("#metricRealLlmHint"),
  metricMockSkipped: document.querySelector("#metricMockSkipped"),
  metricElapsed: document.querySelector("#metricElapsed"),
  metricThroughput: document.querySelector("#metricThroughput"),
  metricErrors: document.querySelector("#metricErrors"),
  concurrencyChart: document.querySelector("#concurrencyChart"),
  overlapBadge: document.querySelector("#overlapBadge"),
  eventLog: document.querySelector("#eventLog"),
  logCount: document.querySelector("#logCount"),
  llmCallBadge: document.querySelector("#llmCallBadge"),
  llmOverview: document.querySelector("#llmOverview"),
  groupGrid: document.querySelector("#groupGrid"),
  groupSummary: document.querySelector("#groupSummary"),
};

const runState = {
  runId: null,
  groups: [],
  logs: [],
  samples: [],
  startedAt: null,
  finishedAt: null,
  samplingTimer: null,
  elapsedTimer: null,
  stopped: false,
  running: false,
  localWorkerCount: 0,
  serviceInfo: null,
  restoredHistory: false,
};

elements.runForm.addEventListener("submit", (event) => {
  event.preventDefault();
  startRun().catch((error) => {
    logEvent("system", `运行失败：${error.message}`, "error");
    finishRun();
  });
});

elements.stopRunBtn.addEventListener("click", () => {
  runState.stopped = true;
  stopTimers();
  setRunning(false);
  logEvent("system", "已停止前端观察；已经进入队列的任务仍会继续执行。");
});

elements.cleanupRunBtn.addEventListener("click", () => {
  cleanupGroups().catch((error) => {
    logEvent("system", `清理失败：${error.message}`, "error");
  });
});

elements.forceMock.addEventListener("change", renderModelMode);

initialize().catch((error) => {
  setConnection("error", `连接失败：${error.message}`);
});

async function initialize() {
  renderModelMode();
  const [serviceInfo, health] = await Promise.all([
    fetchJson("/api/v1/service/info"),
    fetchJson("/healthz"),
  ]);
  runState.serviceInfo = serviceInfo;
  runState.localWorkerCount = Number(serviceInfo.localWorkerCount || 0);
  elements.storageBackend.textContent = formatStorage(health.storage);
  elements.workerCount.textContent = String(runState.localWorkerCount);
  elements.debounceValue.textContent = `${serviceInfo.debounceMs ?? "—"} ms`;
  const intentBatching = serviceInfo.intentBatching || {};
  elements.intentBatchValue.textContent = intentBatching.enabled
    ? `≤ ${intentBatching.maxMessages || "—"} 条 · ${intentBatching.quietWindowMs || 0} ms`
    : "关闭 · 严格串行";
  updateGlobalQueue(health.asyncProcessing);
  renderSystemAdvice();
  setConnection("ready", "异步服务已连接");

  const previous = loadPreviousRun();
  const cleanupKeys = previous?.cleanupGroupKeys || previous?.groupKeys || [];
  if (cleanupKeys.length) {
    elements.cleanupRunBtn.disabled = false;
    elements.cleanupRunBtn.dataset.groupKeys = JSON.stringify(cleanupKeys);
  }
  await restoreLatestRun(previous);
}

async function restoreLatestRun(previous) {
  let records;
  try {
    const response = await fetchJson("/api/v1/groups");
    records = (response.groups || []).filter(
      (group) => group.platform === "gm-web-concurrency-lab"
        && String(group.groupId || "").startsWith("multi-sim-"),
    );
  } catch (error) {
    logEvent("system", `最近运行读取失败：${error.message}`, "error");
    return;
  }
  if (!records.length) return;

  const latestRecord = [...records].sort(
    (left, right) => Date.parse(right.createdAt || right.updatedAt || 0)
      - Date.parse(left.createdAt || left.updatedAt || 0),
  )[0];
  // The browser manifest is only a cleanup aid. The persisted backend is the
  // source of truth for "latest run", including runs started in another tab.
  const runId = extractRunId(latestRecord?.groupId);
  if (!runId) return;

  const runRecords = records
    .filter((record) => extractRunId(record.groupId) === runId)
    .sort((left, right) => historyGroupIndex(left.groupId) - historyGroupIndex(right.groupId));
  const groups = (await Promise.all(
    runRecords.map((record, index) => hydrateHistoryGroup(record, index + 1)),
  )).filter(Boolean);
  if (!groups.length) return;

  runState.runId = runId;
  runState.groups = groups;
  runState.startedAt = minimumTimestamp(
    groups.flatMap((group) => group.events.map((event) => event.acceptedAt)),
  );
  runState.finishedAt = maximumTimestamp(runRecords.map((record) => record.updatedAt))
    || maximumTimestamp(groups.flatMap((group) => group.events.map((event) => event.completedAt)));
  runState.restoredHistory = true;
  elements.runIdLabel.textContent = `${runId} · 历史`;
  elements.groupCount.value = String(groups.length);
  elements.messagesPerGroup.value = String(
    Math.max(1, ...groups.map((group) => group.events.length)),
  );
  elements.historyNotice.hidden = false;
  elements.historyNoticeTitle.textContent = `已恢复最近一次运行 ${runId}`;
  elements.historyNoticeDetail.textContent = `${groups.length} 个群、${totalEventCount()} 条消息；LLM 与意图数据来自服务端持久化快照。`;
  renderGroups();
  renderMetrics();
  renderLlmOverview();
  elements.metricProgressHint.textContent = "最近一次历史运行";
  elements.metricPeakHint.textContent = "历史快照不保存采样曲线";
  elements.overlapBadge.textContent = "历史运行";
  elements.concurrencyChart.innerHTML = '<div class="chart-empty">已恢复运行结果；Worker 并发曲线仅在实时运行期间采样。</div>';
  logEvent("system", `已恢复最近一次运行：${groups.length} 个群，${totalEventCount()} 条消息。`, "success");

  const restoredKeys = groups.map((group) => group.groupKey).filter(Boolean);
  const cleanupKeys = [
    ...new Set([
      ...(previous?.cleanupGroupKeys || previous?.groupKeys || []),
      ...restoredKeys,
    ]),
  ];
  elements.cleanupRunBtn.dataset.groupKeys = JSON.stringify(cleanupKeys);
  elements.cleanupRunBtn.disabled = cleanupKeys.length === 0;
  persistRunManifest();
}

async function hydrateHistoryGroup(record, fallbackIndex) {
  try {
    const snapshot = await fetchJson(
      `/api/v1/groups/${encodeURIComponent(record.groupKey)}/state`,
    );
    const index = historyGroupIndex(record.groupId) || fallbackIndex;
    const scenario = scenarioForHistory(record.displayName, index);
    const members = snapshot.groupMembers || snapshot.group_members || [];
    const callsByMessage = new Map(
      (snapshot.llmCalls || snapshot.llm_calls || []).map((call) => [call.message_id, call]),
    );
    const decisionsByMessage = new Map(
      (snapshot.decisions || []).map((decision) => [decision.message_id, decision]),
    );
    const events = [...(snapshot.messages || [])]
      .sort(
        (left, right) => Number(left.metadata?.simulatorSequence || 0)
          - Number(right.metadata?.simulatorSequence || 0),
      )
      .map((message, messageIndex) => {
        const modelResult = callsByMessage.get(message.id) || decisionsByMessage.get(message.id);
        return {
          sequence: Number(message.metadata?.simulatorSequence || messageIndex + 1),
          text: message.text || "",
          status: "completed",
          receiptId: null,
          eventId: null,
          messageId: message.id,
          acceptedAt: message.timestamp || null,
          availableAt: message.timestamp || null,
          startedAt: message.timestamp || null,
          completedAt: modelResult?.at || message.timestamp || record.updatedAt || null,
          workerId: null,
          attempts: 0,
          error: null,
          restored: true,
          payload: {
            members: members.map((member) => ({
              actorType: member.actorType || member.actor_type,
            })),
          },
        };
      });
    const group = {
      index,
      groupId: record.groupId,
      groupKey: record.groupKey,
      name: record.displayName || `${scenario.title} · 群 ${String(index).padStart(2, "0")}`,
      scenario,
      events,
      status: "completed",
      summary: null,
      intentDetails: null,
      stateLoadedAt: Date.now(),
      restored: true,
      agentCount: members.filter(
        (member) => (member.actorType || member.actor_type) === "agent",
      ).length,
    };
    applyGroupSnapshot(group, snapshot);
    return group;
  } catch (error) {
    logEvent("system", `群 ${record.groupKey} 的历史状态读取失败：${error.message}`, "error");
    return null;
  }
}

async function startRun() {
  if (runState.running) return;
  const groupCount = clampNumber(elements.groupCount.value, 2, 12);
  const messagesPerGroup = clampNumber(elements.messagesPerGroup.value, 1, 5);
  const intervalMs = clampNumber(elements.submitInterval.value, 0, 3000);
  const forceMock = elements.forceMock.checked;

  resetRunState();
  runState.runId = makeRunId();
  runState.startedAt = Date.now();
  runState.running = true;
  runState.restoredHistory = false;
  elements.historyNotice.hidden = true;
  elements.runIdLabel.textContent = runState.runId;
  setRunning(true);

  runState.groups = Array.from({ length: groupCount }, (_, index) => {
    const scenario = pickScenario(index, elements.scenarioMode.value);
    return buildGroup(index, scenario, messagesPerGroup, forceMock);
  });
  persistRunManifest();
  renderGroups();
  renderMetrics();
  logEvent("system", `开始运行：${groupCount} 个群，${groupCount * messagesPerGroup} 条消息。`);

  await sampleHealth();
  runState.samplingTimer = window.setInterval(() => {
    sampleHealth().catch(() => {});
  }, POLL_INTERVAL_MS);
  runState.elapsedTimer = window.setInterval(renderMetrics, 100);

  const submissionOrder = [];
  for (let sequence = 1; sequence <= messagesPerGroup; sequence += 1) {
    for (const group of runState.groups) {
      submissionOrder.push({ group, event: group.events[sequence - 1] });
    }
  }

  await Promise.all(
    submissionOrder.map(async ({ group, event }, position) => {
      if (intervalMs > 0) {
        await delay(position * intervalMs);
      }
      if (runState.stopped) return;
      await submitEvent(group, event);
    }),
  );

  if (runState.stopped) return;
  await pollUntilTerminal();
  if (runState.stopped) return;
  await loadFinalGroupStates();
  finishRun();
}

function buildGroup(index, scenario, messageCount, forceMock) {
  const ordinal = index + 1;
  const groupId = `multi-sim-${runState.runId}-g${ordinal}`;
  const senderId = `decision-owner-${ordinal}`;
  const members = buildMembers(scenario, ordinal, senderId);
  const events = scenario.messages.slice(0, messageCount).map((text, messageIndex) => ({
    sequence: messageIndex + 1,
    text,
    status: "preparing",
    receiptId: null,
    eventId: `evt-${runState.runId}-g${ordinal}-m${messageIndex + 1}`,
    messageId: `msg-${runState.runId}-g${ordinal}-m${messageIndex + 1}`,
    acceptedAt: null,
    availableAt: null,
    startedAt: null,
    completedAt: null,
    workerId: null,
    attempts: 0,
    batchId: null,
    analysisMode: null,
    batchSize: null,
    batchIndex: null,
    fallbackReason: null,
    error: null,
    payload: {
      schemaVersion: "1.0",
      eventId: `evt-${runState.runId}-g${ordinal}-m${messageIndex + 1}`,
      eventType: "message.created",
      tenantId: "multi-group-simulator",
      platform: "gm-web-concurrency-lab",
      conversation: {
        id: groupId,
        name: `${scenario.title} · 群 ${String(ordinal).padStart(2, "0")}`,
        conversationType: "group",
        metadata: {
          simulatorRunId: runState.runId,
          simulatorGroupIndex: ordinal,
          scenario: scenario.key,
        },
      },
      messageId: `msg-${runState.runId}-g${ordinal}-m${messageIndex + 1}`,
      messageVersion: 1,
      sequence: messageIndex + 1,
      sender: members[0],
      content: {
        contentType: "text",
        text,
        mentions: [],
        attachments: [],
        metadata: {
          simulatorRunId: runState.runId,
          simulatorSequence: messageIndex + 1,
        },
      },
      members,
      traceId: `trace-${runState.runId}-g${ordinal}`,
      forceMock,
    },
  }));
  return {
    index: ordinal,
    groupId,
    groupKey: null,
    name: `${scenario.title} · 群 ${String(ordinal).padStart(2, "0")}`,
    scenario,
    events,
    status: "preparing",
    summary: null,
    intentDetails: null,
    stateLoadedAt: null,
  };
}

function buildMembers(scenario, ordinal, senderId) {
  const human = {
    id: senderId,
    displayName: `业务负责人 ${ordinal}`,
    actorType: "human",
    roles: ["decision_maker"],
    metadata: {
      decision_authority: true,
      role: "decision_maker",
    },
  };
  const agents = scenario.agents.map(([id, name, capabilities]) => ({
    id: `${id}-${ordinal}`,
    displayName: `${name} ${ordinal}`,
    actorType: "agent",
    roles: ["specialist"],
    metadata: {
      capabilities: capabilities.map((capability) => ({
        id: capability,
        name: capability,
      })),
      execution: {
        backend: "hermes",
        agent_key: `${id}-${ordinal}`,
        agent_name: `${name} ${ordinal}`,
        artifact_transfer_mode: "inline",
      },
    },
  }));
  return [human, ...agents];
}

async function submitEvent(group, event) {
  event.status = "submitting";
  group.status = deriveGroupStatus(group);
  renderGroup(group);
  try {
    const receipt = await fetchJson("/api/v1/im/events", {
      method: "POST",
      headers: { "Content-Type": "application/json; charset=utf-8" },
      body: JSON.stringify(event.payload),
    });
    applyReceipt(group, event, receipt);
    logEvent(group.name, `消息 ${event.sequence} 已入队，回执 ${shortId(receipt.receiptId)}。`);
  } catch (error) {
    event.status = "failed";
    event.error = error.message;
    group.status = deriveGroupStatus(group);
    logEvent(group.name, `消息 ${event.sequence} 提交失败：${error.message}`, "error");
  }
  renderGroup(group);
  renderMetrics();
}

async function pollUntilTerminal() {
  while (!runState.stopped) {
    const pending = [];
    for (const group of runState.groups) {
      for (const event of group.events) {
        if (event.receiptId && !TERMINAL_STATUSES.has(event.status)) {
          pending.push(refreshReceipt(group, event));
        }
      }
    }
    if (!pending.length) return;
    await Promise.allSettled(pending);
    renderMetrics();
    await delay(POLL_INTERVAL_MS);
  }
}

async function refreshReceipt(group, event) {
  try {
    const receipt = await fetchJson(
      `/api/v1/im/events/${encodeURIComponent(event.receiptId)}`,
    );
    const previousStatus = event.status;
    applyReceipt(group, event, receipt);
    if (receipt.status !== previousStatus) {
      const level = receipt.status === "completed"
        ? "success"
        : (receipt.status === "failed" || receipt.status === "superseded" ? "error" : "");
      logEvent(
        group.name,
        `消息 ${event.sequence}：${previousStatus} → ${receipt.status}${receipt.workerId ? `，Worker ${shortId(receipt.workerId)}` : ""}。`,
        level,
      );
    }
    if (receipt.status === "completed" && receipt.status !== previousStatus) {
      await refreshGroupState(group);
    }
    renderGroup(group);
  } catch (error) {
    event.pollError = error.message;
  }
}

function applyReceipt(group, event, receipt) {
  group.groupKey = receipt.groupKey || group.groupKey;
  event.receiptId = receipt.receiptId || event.receiptId;
  event.status = receipt.status || event.status;
  event.acceptedAt = receipt.acceptedAt || event.acceptedAt;
  event.availableAt = receipt.availableAt || event.availableAt;
  event.startedAt = receipt.startedAt || event.startedAt;
  event.completedAt = receipt.completedAt || event.completedAt;
  event.workerId = receipt.workerId || event.workerId;
  event.attempts = Number(receipt.attempts || 0);
  event.batchId = receipt.batchId || event.batchId;
  event.analysisMode = receipt.analysisMode || event.analysisMode;
  event.batchSize = receipt.batchSize ?? event.batchSize;
  event.batchIndex = receipt.batchIndex ?? event.batchIndex;
  event.fallbackReason = receipt.fallbackReason || event.fallbackReason;
  event.error = receipt.error || null;
  group.status = deriveGroupStatus(group);
  persistRunManifest();
}

async function sampleHealth() {
  const health = await fetchJson("/healthz");
  const processing = health.asyncProcessing || {};
  const counts = processing.counts || {};
  const sample = {
    at: Date.now(),
    queued: Number(counts.queued || 0),
    processing: Number(counts.processing || 0),
  };
  runState.samples.push(sample);
  if (runState.samples.length > 160) {
    runState.samples.splice(0, runState.samples.length - 160);
  }
  updateGlobalQueue(processing);
  renderChart();
  renderMetrics();
}

function updateGlobalQueue(processing) {
  const counts = processing?.counts || {};
  elements.globalQueue.textContent = `${Number(counts.queued || 0)} 排队 / ${Number(counts.processing || 0)} 处理`;
}

async function loadFinalGroupStates() {
  await Promise.all(runState.groups.map((group) => refreshGroupState(group)));
}

async function refreshGroupState(group) {
  if (!group.groupKey) return;
  try {
    const snapshot = await fetchJson(
      `/api/v1/groups/${encodeURIComponent(group.groupKey)}/state`,
    );
    applyGroupSnapshot(group, snapshot);
  } catch (error) {
    group.summaryError = error.message;
  }
  renderGroup(group);
  renderLlmOverview();
  renderMetrics();
}

function applyGroupSnapshot(group, snapshot) {
  const candidates = snapshot.candidates || [];
  const tasks = snapshot.tasks || [];
  const agentTasks = snapshot.agentTasks || snapshot.agent_tasks || [];
  const goalTracks = snapshot.goalTracks || snapshot.goal_tracks || [];
  const actionPlans = snapshot.actionPlans || snapshot.action_plans || [];
  const goalAttempts = snapshot.goalAttempts || snapshot.goal_attempts || [];
  const goalDiagnoses = snapshot.goalDiagnoses || snapshot.goal_diagnoses || [];
  const goalInquiries = snapshot.goalInquiries || snapshot.goal_inquiries || [];
  const batchFailureCalls = (snapshot.processingBatches || snapshot.processing_batches || [])
    .filter((batch) => (
      batch.failureMeta
      || batch.failure_meta
      || batch.fallbackReason
      || batch.fallback_reason
    ))
    .map(batchFailureCall);
  const llmCalls = [
    ...(snapshot.llmCalls || snapshot.llm_calls || []),
    ...batchFailureCalls,
  ].sort(
    (left, right) => Date.parse(left.at || left.completed_at || 0)
      - Date.parse(right.at || right.completed_at || 0),
  );
  const decisions = snapshot.decisions || [];
  const latestDecision = decisions.at(-1) || null;
  group.summary = {
    candidates: candidates.length,
    tasks: tasks.length,
    agentTasks: agentTasks.length,
    goalTracks: goalTracks.length,
    llmCalls: llmCalls.length,
    decisions: decisions.length,
    latestAction: latestDecision?.action || latestDecision?.effective_action || "—",
  };
  group.intentDetails = {
    metrics: snapshot.metrics || {},
    candidates,
    tasks,
    agentTasks,
    goalTracks,
    actionPlans,
    goalAttempts,
    goalDiagnoses,
    goalInquiries,
    llmCalls,
    decisions,
    latestDecision,
  };
  group.stateLoadedAt = Date.now();
  group.summaryError = null;
}

function batchFailureCall(batch) {
  const meta = batch.failureMeta || batch.failure_meta || {};
  const hasFailureMeta = Boolean(batch.failureMeta || batch.failure_meta);
  const usage = meta.usage || {};
  const attempts = meta.attempts || [];
  const lastAttempt = attempts.at(-1) || {};
  const fallbackReason = batch.fallbackReason || batch.fallback_reason || "—";
  return {
    at: meta.completed_at || batch.createdAt || batch.created_at,
    message_id: `批次 ${shortId(batch.batchId || batch.batch_id, 14)}`,
    provider: hasFailureMeta ? (meta.provider || "unknown") : "",
    model: meta.model || "—",
    used_mock: Boolean(meta.used_mock || meta.usedMock),
    latency_ms: Number(meta.latency_ms || 0),
    attempt_count: Number(meta.attempt_count || attempts.length || 0),
    retry_count: Number(meta.retry_count || 0),
    attempts,
    ...(hasFailureMeta ? {
      provider_call_count: meta.llm_called
        ? Number(meta.attempt_count || attempts.length || 1)
        : 0,
    } : {}),
    response_id: meta.response_id || lastAttempt.response_id || null,
    response_ids: meta.response_ids || [],
    finish_reason: meta.finish_reason || lastAttempt.failure_category || "failed",
    input_tokens: Number(usage.input_tokens || 0),
    output_tokens: Number(usage.output_tokens || 0),
    total_tokens: Number(
      usage.total_tokens
        || Number(usage.input_tokens || 0) + Number(usage.output_tokens || 0),
    ),
    cache_read_tokens: Number(usage.cache_read_tokens || 0),
    cache_hit_ratio: Number(usage.cache_hit_ratio || 0),
    batch_id: batch.batchId || batch.batch_id,
    batch_size: batch.batchSize || batch.batch_size,
    batch_shared_call: true,
    call_failed: true,
    request_count_unknown: !hasFailureMeta,
    failure_category: lastAttempt.failure_category
      || String(fallbackReason).split(":")[0]
      || "batch_validation_error",
    fallback_mode: batch.analysisMode || batch.analysis_mode,
    fallback_reason: fallbackReason,
    error: lastAttempt.error || fallbackReason,
  };
}

function finishRun() {
  if (!runState.startedAt) return;
  runState.finishedAt = Date.now();
  stopTimers();
  setRunning(false);
  renderMetrics();
  renderChart();
  const overlap = calculatePeakOverlap();
  elements.overlapBadge.textContent = overlap > 1
    ? `已验证 ${overlap} 群重叠处理`
    : "未观测到跨群重叠";
  elements.metricPeakHint.textContent = overlap > 1
    ? `本次回执时间线重叠 ${overlap}`
    : "可增加 Worker 或使用真实模型";
  logEvent(
    "system",
    `运行结束：${terminalCount()} 条结束，峰值跨群重叠 ${overlap}。`,
    terminalCount() === totalEventCount() ? "success" : "error",
  );
  persistRunManifest();
}

async function cleanupGroups() {
  const manifestKeys = safeJsonParse(elements.cleanupRunBtn.dataset.groupKeys, []);
  const currentKeys = runState.groups.map((group) => group.groupKey).filter(Boolean);
  const groupKeys = [...new Set([...manifestKeys, ...currentKeys])];
  if (!groupKeys.length) return;
  if (!window.confirm(`确认删除本次模拟创建的 ${groupKeys.length} 个群及其队列和状态吗？`)) {
    return;
  }
  elements.cleanupRunBtn.disabled = true;
  const results = await Promise.allSettled(
    groupKeys.map((groupKey) => fetchJson(
      `/api/v1/groups/${encodeURIComponent(groupKey)}`,
      { method: "DELETE" },
    )),
  );
  const deleted = results.filter((item) => item.status === "fulfilled").length;
  window.localStorage.removeItem("gmagent.multiGroup.lastRun");
  elements.cleanupRunBtn.dataset.groupKeys = "[]";
  logEvent("system", `已清理 ${deleted} / ${groupKeys.length} 个模拟群。`, deleted === groupKeys.length ? "success" : "error");
}

function renderGroups() {
  elements.groupSummary.textContent = `${runState.groups.length} 个群`;
  elements.groupGrid.innerHTML = runState.groups.map(groupCardHtml).join("");
}

function renderGroup(group) {
  const target = document.querySelector(`[data-group-index="${group.index}"]`);
  if (!target) {
    renderGroups();
    return;
  }
  target.outerHTML = groupCardHtml(group);
}

function groupCardHtml(group) {
  const summary = group.summary || {
    candidates: "—",
    tasks: "—",
    agentTasks: "—",
    goalTracks: "—",
    llmCalls: "—",
    decisions: "—",
  };
  const completed = group.events.filter((event) => event.status === "completed").length;
  const stage = currentIntentStage(group);
  return `
    <article
      class="group-card"
      data-group-index="${group.index}"
      style="--group-accent:${group.scenario.accent}"
    >
      <header class="group-card-head">
        <div class="group-title">
          <span class="group-index">G${String(group.index).padStart(2, "0")}</span>
          <span>
            <strong>${escapeHtml(group.name)}</strong>
            <small>${escapeHtml(group.groupKey ? shortId(group.groupKey, 18) : group.groupId)}</small>
          </span>
        </div>
        <span class="state-chip ${statusClass(group.status)}">${escapeHtml(group.status)}</span>
      </header>
      <div class="message-stack">
        ${group.events.map((event) => messageRowHtml(event)).join("")}
      </div>
      <div class="intent-summary">
        ${summaryItem("Goal", summary.goalTracks)}
        ${summaryItem("Candidate", summary.candidates)}
        ${summaryItem("Task", summary.tasks)}
        ${summaryItem("AgentTask", summary.agentTasks)}
        ${summaryItem("LLM 逻辑调用", summary.llmCalls)}
        ${summaryItem("决策", summary.decisions)}
      </div>
      <div class="intent-stage">
        <span>当前意图状态</span>
        <strong class="state-chip ${statusClass(stage.tone)}">${escapeHtml(stage.label)}</strong>
        <small>${escapeHtml(stage.detail)}</small>
      </div>
      ${intentDetailsHtml(group)}
      <footer class="group-card-foot">
        <span>进度 <strong>${completed}/${group.events.length}</strong></span>
        <span>最新动作 <strong>${escapeHtml(summary.latestAction || "—")}</strong></span>
        <span>Agent <strong>${group.agentCount ?? group.events[0]?.payload?.members?.filter((member) => member.actorType === "agent").length ?? 0}</strong></span>
      </footer>
    </article>
  `;
}

function messageRowHtml(event) {
  const worker = event.workerId
    ? `Worker ${shortId(event.workerId)}`
    : (event.restored ? "历史状态快照" : "尚未领取");
  return `
    <div class="message-row">
      <span class="message-sequence">${event.sequence}</span>
      <div class="message-copy">
        <p title="${escapeHtml(event.text)}">${escapeHtml(event.text)}</p>
        <small>
          ${escapeHtml(worker)} · attempts ${event.attempts}
          ${event.batchId ? ` · 批次 ${escapeHtml(shortId(event.batchId, 12))} [${Number(event.batchIndex || 0) + 1}/${event.batchSize || "?"}]` : ""}
          ${event.analysisMode ? ` · ${escapeHtml(event.analysisMode)}` : ""}
        </small>
        ${event.fallbackReason
    ? `<small class="batch-fallback" title="${escapeHtml(event.fallbackReason)}">回退：${escapeHtml(event.fallbackReason)}</small>`
    : ""}
      </div>
      <div class="message-meta">
        <span class="message-status ${statusClass(event.status)}">${escapeHtml(event.status)}</span>
        <span class="message-duration">${formatEventDuration(event)}</span>
      </div>
    </div>
  `;
}

function summaryItem(label, value) {
  return `<div><span>${label}</span><strong>${escapeHtml(String(value))}</strong></div>`;
}

function currentIntentStage(group) {
  const details = group.intentDetails;
  if (!details) {
    return {
      label: group.summaryError ? "状态读取失败" : "等待状态快照",
      detail: group.summaryError || "消息完成后自动刷新",
      tone: group.summaryError ? "failed" : "queued",
    };
  }
  const activeAgentTask = [...details.agentTasks].reverse().find(
    (item) => !["cancelled", "completed", "failed"].includes(String(item.status || "")),
  ) || details.agentTasks.at(-1);
  if (activeAgentTask) {
    return {
      label: `AgentTask · ${activeAgentTask.status || "unknown"}`,
      detail: `${activeAgentTask.title || "未命名任务"} → ${activeAgentTask.target_agent || "待分配 Agent"}`,
      tone: activeAgentTask.dispatch_ready ? "completed" : "processing",
    };
  }
  const activeGoal = [...details.goalTracks].reverse().find(
    (item) => !["cancelled", "completed", "failed"].includes(String(item.status || "")),
  ) || details.goalTracks.at(-1);
  if (activeGoal) {
    return {
      label: `Goal · ${activeGoal.status || "unknown"}`,
      detail: `${activeGoal.goal || "未命名目标"} · ${activeGoal.semantic_kind || "unknown"}`,
      tone: ["completed", "cancelled"].includes(activeGoal.status) ? "completed" : "processing",
    };
  }
  const activeTask = [...details.tasks].reverse().find(
    (item) => !["cancelled", "completed"].includes(String(item.status || "")),
  ) || details.tasks.at(-1);
  if (activeTask) {
    return {
      label: `正式 Task · ${activeTask.status || "active"}`,
      detail: `${activeTask.title || "未命名任务"} · readiness ${formatPercent(activeTask.readiness_score)}`,
      tone: activeTask.dispatch_ready ? "completed" : "processing",
    };
  }
  const activeCandidate = [...details.candidates].reverse().find(
    (item) => item.status === "pending",
  ) || details.candidates.at(-1);
  if (activeCandidate) {
    const trackState = activeCandidate.track_state || activeCandidate.trackState || activeCandidate.status || "pending";
    const promotion = activeCandidate.promotion_status || activeCandidate.promotionStatus || "collecting";
    return {
      label: `Candidate · ${trackState}`,
      detail: `${candidateTitle(activeCandidate)} · ${promotion}`,
      tone: promotion === "ready_to_promote" ? "processing" : "queued",
    };
  }
  const action = details.latestDecision?.action || details.latestDecision?.effective_action;
  return {
    label: "无活跃任务意图",
    detail: action ? `最新 GM 动作：${action}` : "尚未识别出 Candidate、Task 或 AgentTask",
    tone: "completed",
  };
}

function intentDetailsHtml(group) {
  const details = group.intentDetails;
  if (!details) {
    return `
      <details class="intent-details" ${group.summaryError ? "open" : ""}>
        <summary>查看意图与模型明细</summary>
        <p class="intent-details-empty">${escapeHtml(group.summaryError || "状态快照将在首条消息处理完成后显示。")}</p>
      </details>
    `;
  }
  const latestDecision = details.latestDecision;
  const latestCall = details.llmCalls.at(-1);
  return `
    <details class="intent-details">
      <summary>
        查看 Goal / Candidate / Task / AgentTask / LLM 明细
        <span>${details.llmCalls.length} 次逻辑调用</span>
      </summary>
      <div class="intent-detail-grid">
        <section>
          <h3>最新 GM 决策</h3>
          ${latestDecision ? `
            <dl class="detail-list">
              ${detailItem("动作", latestDecision.action || latestDecision.effective_action || "—")}
              ${detailItem("外部动作", latestDecision.external_action || latestDecision.effective_external_action || "none")}
              ${detailItem("内部策略", latestDecision.internal_policy || latestDecision.effective_internal_policy || "none")}
              ${detailItem("来源", `${latestDecision.source || "unknown"} / ${latestDecision.model || "—"}${latestDecision.used_mock ? " · Mock" : ""}`)}
              ${detailItem("理由", latestDecision.reason || "—")}
            </dl>
          ` : '<p class="intent-details-empty">暂无决策记录。</p>'}
        </section>
        <section>
          <h3>最近一次 LLM 调用</h3>
          ${latestCall ? llmCallDetailHtml(latestCall) : '<p class="intent-details-empty">消息被预过滤或尚无模型调用。</p>'}
        </section>
      </div>
      <div class="intent-entity-grid">
        ${intentEntitySection("Goal", details.goalTracks, goalRecordHtml)}
        ${intentEntitySection("GoalAttempt", details.goalAttempts, goalAttemptRecordHtml)}
        ${intentEntitySection("GoalDiagnosis", details.goalDiagnoses, goalDiagnosisRecordHtml)}
        ${intentEntitySection("GoalInquiry", details.goalInquiries, goalInquiryRecordHtml)}
        ${intentEntitySection("ActionPlan", details.actionPlans, actionPlanRecordHtml)}
        ${intentEntitySection("Candidate", details.candidates, candidateRecordHtml)}
        ${intentEntitySection("Task", details.tasks, taskRecordHtml)}
        ${intentEntitySection("AgentTask", details.agentTasks, agentTaskRecordHtml)}
      </div>
    </details>
  `;
}

function intentEntitySection(label, records, renderer) {
  const latestRecords = records.slice(-3).reverse();
  return `
    <section class="intent-entity-section">
      <h3>${label} <span>${records.length}</span></h3>
      ${latestRecords.length
    ? latestRecords.map(renderer).join("")
    : '<p class="intent-details-empty">无记录</p>'}
    </section>
  `;
}

function candidateRecordHtml(candidate) {
  const state = candidate.track_state || candidate.trackState || candidate.status || "pending";
  const promotion = candidate.promotion_status || candidate.promotionStatus || "collecting";
  const missing = candidate.promotion_blockers || candidate.missing_fields || [];
  return `
    <article class="intent-record">
      <strong>${escapeHtml(candidateTitle(candidate))}</strong>
      <span class="record-chips">
        <i>${escapeHtml(state)}</i>
        <i>${escapeHtml(promotion)}</i>
        <i>readiness ${escapeHtml(formatPercent(candidate.readiness_score))}</i>
      </span>
      ${missing.length ? `<small>阻塞：${escapeHtml(missing.join("、"))}</small>` : ""}
    </article>
  `;
}

function goalRecordHtml(goal) {
  const capabilities = goal.required_capabilities || [];
  return `
    <article class="intent-record">
      <strong>${escapeHtml(goal.goal || "未命名目标")}</strong>
      <span class="record-chips">
        <i>${escapeHtml(goal.status || "unknown")}</i>
        <i>${escapeHtml(goal.semantic_kind || "unknown")}</i>
        <i>revision ${escapeHtml(String(goal.revision || 0))}</i>
      </span>
      <small>持久性：${escapeHtml(goal.durability || "—")} · 副作用：${escapeHtml(goal.requested_effect || "none")} · 能力：${escapeHtml(capabilities.join("、") || "自动匹配")}</small>
    </article>
  `;
}

function actionPlanRecordHtml(plan) {
  const executions = plan.effective_execution_commands
    || plan.execution_commands
    || [];
  const interactions = plan.effective_interaction_commands
    || plan.interaction_commands
    || [];
  const suppressed = plan.suppressed_commands || [];
  const executionText = executions.map((command) => {
    const executor = command.executor?.name || command.executor?.id;
    const supersedes = command.supersedes_command_ids
      || [command.payload?.supersedes_command_id].filter(Boolean);
    return `${command.command_type || "execute"}${executor ? ` → ${executor}` : ""}`
      + `${supersedes.length ? `（替代 ${supersedes.join("、")}）` : ""}`;
  });
  const interactionText = interactions.map(
    (command) => command.interaction_type || "interaction",
  );
  const commands = [...executionText, ...interactionText];
  return `
    <article class="intent-record">
      <strong>${escapeHtml(shortId(plan.id || "ActionPlan", 28))}</strong>
      <span class="record-chips">
        <i>${executions.length} execution</i>
        <i>${interactions.length} interaction</i>
        <i>${suppressed.length} suppressed</i>
      </span>
      <small>${escapeHtml(commands.join("；") || "本轮没有外部动作")} · ${plan.batch_finalized ? "已完成批末仲裁" : "单消息计划"}</small>
      ${(plan.goal_mutations || []).length ? `<small>Goal 修订：${escapeHtml(
        plan.goal_mutations.map((item) => (
          `${item.change_type || "change"}/${item.materiality || "unknown"}`
          + `${(item.changed_fields || []).length ? `(${item.changed_fields.join("、")})` : ""}`
        )).join("；"),
      )}</small>` : ""}
    </article>
  `;
}

function goalAttemptRecordHtml(attempt) {
  return `
    <article class="intent-record">
      <strong>${escapeHtml(shortId(attempt.id || "GoalAttempt", 28))}</strong>
      <span class="record-chips">
        <i>${escapeHtml(attempt.stage || "unknown")}</i>
        <i>${escapeHtml(attempt.outcome || "unknown")}</i>
        <i>revision ${escapeHtml(String(attempt.based_on_revision || 0))}</i>
      </span>
      <small>Goal：${escapeHtml(shortId(attempt.goal_id || "—", 24))} · Diagnosis：${escapeHtml(shortId(attempt.diagnosis_id || "无", 24))}</small>
    </article>
  `;
}

function goalDiagnosisRecordHtml(diagnosis) {
  const missing = (diagnosis.missing_inputs || [])
    .map((item) => item.description || item.type)
    .filter(Boolean);
  const capabilities = diagnosis.required_capability_concepts
    || diagnosis.required_capabilities
    || [];
  const candidates = (diagnosis.agent_matches || [])
    .filter((item) => (item.matched || []).length)
    .map((item) => `${item.name || item.agent_id}(${(item.matched || []).join("、")})`);
  const nextSteps = (diagnosis.recommended_actions || [])
    .map((item) => item.description || item.action)
    .filter(Boolean);
  return `
    <article class="intent-record">
      <strong>${escapeHtml(diagnosis.summary || diagnosis.code || "目标诊断")}</strong>
      <span class="record-chips">
        <i>${escapeHtml(diagnosis.stage || "unknown")}</i>
        <i>${escapeHtml(diagnosis.code || "unknown")}</i>
        <i>${diagnosis.retryable ? "可恢复" : "需变更条件"}</i>
      </span>
      ${missing.length ? `<small>缺少输入：${escapeHtml(missing.join("、"))}</small>` : ""}
      ${capabilities.length ? `<small>所需能力：${escapeHtml(capabilities.join("、"))}</small>` : ""}
      ${candidates.length ? `<small>候选 Agent：${escapeHtml(candidates.join("；"))}</small>` : ""}
      ${nextSteps.length ? `<small>下一步：${escapeHtml(nextSteps.join("；"))}</small>` : ""}
    </article>
  `;
}

function goalInquiryRecordHtml(inquiry) {
  return `
    <article class="intent-record">
      <strong>${escapeHtml((inquiry.query_types || []).join("、") || "目标状态询问")}</strong>
      <span class="record-chips">
        <i>read only</i>
        <i>revision ${escapeHtml(String(inquiry.based_on_revision || 0))}</i>
      </span>
      <small>Goal：${escapeHtml(shortId(inquiry.goal_id || "—", 24))} · Diagnosis：${escapeHtml(shortId(inquiry.diagnosis_id || "无", 24))}</small>
    </article>
  `;
}

function taskRecordHtml(task) {
  return `
    <article class="intent-record">
      <strong>${escapeHtml(task.title || "未命名任务")}</strong>
      <span class="record-chips">
        <i>${escapeHtml(task.status || "active")}</i>
        <i>${task.dispatch_ready ? "dispatch ready" : "not dispatch ready"}</i>
        <i>readiness ${escapeHtml(formatPercent(task.readiness_score))}</i>
      </span>
      <small>Owner：${escapeHtml(task.owner || "待确认")} · Deadline：${escapeHtml(task.deadline || "未设置")}</small>
    </article>
  `;
}

function agentTaskRecordHtml(task) {
  return `
    <article class="intent-record">
      <strong>${escapeHtml(task.title || "未命名 AgentTask")}</strong>
      <span class="record-chips">
        <i>${escapeHtml(task.status || "unknown")}</i>
        <i>${task.planning_ready ? "planning ready" : "planning pending"}</i>
        <i>${task.dispatch_ready ? "dispatch ready" : "dispatch pending"}</i>
      </span>
      <small>目标 Agent：${escapeHtml(task.target_agent || "待分配")} · 缺失：${escapeHtml((task.missing_fields || []).join("、") || "无")}</small>
    </article>
  `;
}

function candidateTitle(candidate) {
  return candidate?.event?.task_description?.title
    || candidate?.event?.taskDescription?.title
    || candidate?.task_title
    || candidate?.title
    || "未命名候选意图";
}

function detailItem(label, value) {
  return `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`;
}

function llmCallDetailHtml(call) {
  const attempts = providerAttemptCount(call);
  const mode = callMode(call);
  const cacheRatio = normalizeRatio(call.cache_hit_ratio);
  const result = describeCallResult(call);
  return `
    <dl class="detail-list">
      ${detailItem("Provider / 模型", `${call.provider || "unknown"} / ${call.model || "—"}`)}
      ${detailItem("调用类型", `${mode}${attempts ? ` · ${attempts} 次实际请求` : ""}`)}
      ${call.batch_id ? detailItem(
    "微批投影",
    `${shortId(call.batch_id, 18)} · 第 ${Number(call.batch_index || 0) + 1}/${call.batch_size || "?"} 条${call.batch_shared_call ? " · 共享 Provider 结果" : ""}`,
  ) : ""}
      ${detailItem("延迟", formatDuration(Number(call.latency_ms || 0)))}
      ${detailItem("Token", `${numberText(call.input_tokens)} in / ${numberText(call.output_tokens)} out / ${numberText(call.total_tokens)} total`)}
      ${detailItem("缓存", `${numberText(call.cache_read_tokens)} read · 命中 ${formatPercent(cacheRatio)}`)}
      ${detailItem("结果", result.label)}
      ${detailItem("结束原因", `${call.finish_reason || "—"} · ${result.explanation}`)}
      ${detailItem("响应标识", call.response_id || (call.response_ids || []).at(-1) || "—")}
    </dl>
    <details class="call-result-details">
      <summary>查看模型解析结果与状态影响</summary>
      ${callResultDetailsHtml(call)}
    </details>
  `;
}

function collectLlmMetrics() {
  const calls = runState.groups.flatMap((group) =>
    (group.intentDetails?.llmCalls || []).map((call) => ({
      ...call,
      groupName: group.name,
      groupIndex: group.index,
    })),
  );
  const skipped = runState.groups.reduce(
    (total, group) => total + Number(group.intentDetails?.metrics?.skippedMessages || 0),
    0,
  );
  const providerAttempts = calls.reduce(
    (total, call) => total + providerAttemptCount(call),
    0,
  );
  const mockCalls = calls.filter((call) => call.used_mock || call.usedMock).length;
  const unknownProviderAttempts = calls.filter(
    (call) => call.request_count_unknown,
  ).length;
  const totalTokens = calls.reduce((total, call) => total + Number(call.total_tokens || 0), 0);
  const cacheReadTokens = calls.reduce(
    (total, call) => total + Number(call.cache_read_tokens || 0),
    0,
  );
  const inputTokens = calls.reduce((total, call) => total + Number(call.input_tokens || 0), 0);
  const realLatencies = calls
    .filter((call) => providerAttemptCount(call) > 0 && Number(call.latency_ms) >= 0)
    .map((call) => Number(call.latency_ms));
  const averageLatency = realLatencies.length
    ? realLatencies.reduce((total, latency) => total + latency, 0) / realLatencies.length
    : 0;
  return {
    calls,
    logicalCalls: calls.length,
    providerAttempts,
    unknownProviderAttempts,
    mockCalls,
    skipped,
    totalTokens,
    cacheReadTokens,
    cacheHitRatio: inputTokens > 0 ? cacheReadTokens / inputTokens : 0,
    averageLatency,
  };
}

function providerAttemptCount(call) {
  const provider = String(call?.provider || "").trim().toLowerCase();
  const pureMock = (call?.used_mock || call?.usedMock)
    && ["", "mock", "deterministic"].includes(provider)
    && !(call?.fallback_from || call?.fallbackFrom);
  if (pureMock) return 0;
  if (Object.prototype.hasOwnProperty.call(call || {}, "provider_call_count")) {
    return Math.max(0, Number(call.provider_call_count || 0));
  }
  if (!provider && !(call?.fallback_from || call?.fallbackFrom)) return 0;
  return Math.max(1, Number(call?.attempt_count || call?.attempts?.length || 1));
}

function callMode(call) {
  if (call.request_count_unknown) return "历史失败批次 · 请求数未记录";
  const attempts = providerAttemptCount(call);
  if ((call.used_mock || call.usedMock) && attempts > 0) return "Provider 失败后 Mock 降级";
  if (call.used_mock || call.usedMock) return "纯 Mock";
  if (attempts > 0) return "真实 Provider";
  return "未发起 Provider 请求";
}

function renderLlmOverview() {
  const metrics = collectLlmMetrics();
  elements.llmCallBadge.textContent = metrics.logicalCalls
    ? `${metrics.logicalCalls} 次逻辑调用`
    : "等待调用";
  if (!metrics.logicalCalls && !metrics.skipped) {
    elements.llmOverview.innerHTML = `
      <div class="llm-empty">
        运行后显示真实 Provider 请求次数、重试、Token、缓存命中和逐次调用延迟。
      </div>
    `;
    return;
  }
  const sortedCalls = [...metrics.calls]
    .sort((left, right) => String(right.at || "").localeCompare(String(left.at || "")));
  // Keep failures visible even when many later serial fallback calls would
  // otherwise push them out of the 20-row audit table.
  const rows = [
    ...sortedCalls.filter((call) => call.call_failed),
    ...sortedCalls.filter((call) => !call.call_failed),
  ].slice(0, 20);
  elements.llmOverview.innerHTML = `
    <div class="llm-summary-grid">
      ${llmSummaryItem("逻辑调用", metrics.logicalCalls, "成功消息调用 + 失败批次调用")}
      ${llmSummaryItem(
    "Provider 实际请求",
    metrics.providerAttempts,
    metrics.unknownProviderAttempts
      ? `已知精确值；另 ${metrics.unknownProviderAttempts} 个旧失败批次未保存请求数`
      : "包含 retry；纯 Mock 不计",
  )}
      ${llmSummaryItem("总 Token", numberText(metrics.totalTokens), `${numberText(metrics.cacheReadTokens)} cache read`)}
      ${llmSummaryItem("缓存命中", formatPercent(metrics.cacheHitRatio), "按 cache read / input token")}
      ${llmSummaryItem("平均模型延迟", formatDuration(metrics.averageLatency), "仅真实 Provider 调用")}
      ${llmSummaryItem("预过滤跳过", metrics.skipped, "未进入 LLM")}
    </div>
    ${rows.length ? `
      <div class="llm-table-wrap">
        <table class="llm-call-table">
          <thead>
            <tr>
              <th>群 / 消息</th>
              <th>Provider / 模型</th>
              <th>调用类型</th>
              <th>实际请求</th>
              <th>延迟</th>
              <th>Token / Cache</th>
              <th>结果</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map(llmCallRowHtml).join("")}
          </tbody>
        </table>
      </div>
    ` : '<p class="llm-prefilter-note">所有已处理消息均在预过滤阶段跳过，没有产生 LLM 调用。</p>'}
  `;
}

function llmSummaryItem(label, value, hint) {
  return `
    <div>
      <span>${escapeHtml(label)}</span>
      <strong>${escapeHtml(String(value))}</strong>
      <small>${escapeHtml(hint)}</small>
    </div>
  `;
}

function llmCallRowHtml(call) {
  const attempts = providerAttemptCount(call);
  const attemptText = call.request_count_unknown ? "未记录" : String(attempts);
  const retryText = call.request_count_unknown
    ? "旧版审计缺失"
    : `retry ${Number(call.retry_count || Math.max(0, attempts - 1))}`;
  const cache = Number(call.cache_read_tokens || 0);
  const result = describeCallResult(call);
  return `
    <tr>
      <td><strong>G${String(call.groupIndex).padStart(2, "0")}</strong><small>${escapeHtml(shortId(call.message_id, 14))}</small></td>
      <td><strong>${escapeHtml(call.provider || "unknown")}</strong><small>${escapeHtml(call.model || "—")}</small></td>
      <td><span class="call-mode ${attempts ? "real" : "mock"}">${escapeHtml(callMode(call))}</span></td>
      <td>${attemptText}<small>${retryText}</small></td>
      <td>${escapeHtml(formatDuration(Number(call.latency_ms || 0)))}</td>
      <td>${numberText(call.total_tokens)}<small>${numberText(cache)} cached</small></td>
      <td class="${result.tone}">
        <strong>${escapeHtml(result.label)}</strong>
        <small>finish_reason: ${escapeHtml(call.finish_reason || "—")}</small>
        <details class="table-call-details">
          <summary>查看解析结果</summary>
          ${callResultDetailsHtml(call)}
        </details>
      </td>
    </tr>
  `;
}

function describeCallResult(call) {
  if (call.call_failed) {
    return {
      label: `失败 · ${call.failure_category || call.fallback_mode || "unknown"}`,
      explanation: "Provider 请求或结构化解析未成功完成",
      tone: "call-failed",
    };
  }
  if (call.used_mock || call.usedMock) {
    return {
      label: providerAttemptCount(call) ? "Provider 失败，已由 Mock 降级完成" : "Mock 解析完成",
      explanation: "结果由本地 Mock 逻辑生成",
      tone: "call-mock",
    };
  }
  const reason = String(call.finish_reason || "").toLowerCase();
  if (reason === "tool_calls" || reason === "function_call") {
    return {
      label: "成功 · 结构化工具调用",
      explanation: "模型通过意图结果工具提交了结构化 JSON，并非报错",
      tone: "call-success",
    };
  }
  if (reason === "stop" || !reason) {
    return {
      label: "成功 · 正常结束",
      explanation: "模型完成输出并通过结构化解析",
      tone: "call-success",
    };
  }
  if (reason === "length") {
    return {
      label: "警告 · 达到输出长度限制",
      explanation: "输出可能被截断，需要结合解析与校验结果判断",
      tone: "call-warning",
    };
  }
  if (reason === "content_filter") {
    return {
      label: "警告 · 内容过滤终止",
      explanation: "Provider 的安全过滤器提前终止了输出",
      tone: "call-warning",
    };
  }
  return {
    label: `完成 · ${call.finish_reason}`,
    explanation: "Provider 返回了非标准结束原因",
    tone: "call-success",
  };
}

function callResultDetailsHtml(call) {
  if (call.call_failed) {
    const attemptErrors = (call.attempts || [])
      .map((attempt) => `#${attempt.attempt}: ${attempt.failure_category || "failed"} · ${attempt.error || "—"}`)
      .join("\n");
    return `
      <div class="call-result-body">
        <dl class="detail-list call-audit-list">
          ${detailItem("失败类别", call.failure_category || "unknown")}
          ${detailItem("批次", `${shortId(call.batch_id, 18)} · ${call.batch_size || "?"} 条`)}
          ${detailItem("安全回退", call.fallback_reason || "strict_serial_fallback")}
          ${detailItem("错误", call.error || "—")}
          ${detailItem("逐次请求", attemptErrors || "无请求明细")}
        </dl>
      </div>
    `;
  }
  const result = call.intent_result || {};
  const messageActs = result.message_acts || call.message_acts || [];
  const events = result.task_events || [];
  const contextLinks = result.context_links || [];
  const collaborations = result.collaboration_intents || [];
  const repairs = call.schema_repairs || [];
  const modelAction = call.model_action || call.gm_action || "—";
  const effectiveAction = call.effective_action || call.gm_action || "—";
  const actionChanged = modelAction !== effectiveAction;
  return `
    <div class="call-result-body">
      <div class="call-result-metrics">
        ${callResultMetric("任务相关", result.is_task_related ? "是" : "否")}
        ${callResultMetric("消息角色", result.message_role_in_task || "—")}
        ${callResultMetric("任务事件", events.length)}
        ${callResultMetric("MessageAct", messageActs.length)}
        ${callResultMetric("上下文关联", contextLinks.length)}
        ${callResultMetric("状态影响", call.state_effect || "none")}
        ${callResultMetric("是否发言", call.should_speak ? "是" : "否")}
      </div>
      <dl class="detail-list call-audit-list">
        ${detailItem("GM 动作", actionChanged ? `${modelAction} → ${effectiveAction}` : effectiveAction)}
        ${detailItem("外部 / 内部", `${call.effective_external_action || call.external_action || "none"} / ${call.effective_internal_policy || call.internal_policy || "none"}`)}
        ${detailItem("状态操作", call.operation || result.state_delta?.operation || "none")}
        ${detailItem("合并方式", (call.merge_modes || []).join("、") || "none")}
        ${detailItem("任务影响", `${call.task_effect_type || "none"}${call.task_change_summary ? ` · ${call.task_change_summary}` : ""}`)}
        ${detailItem("决策理由", call.gm_reason || result.gm_agent_decision?.reason || "—")}
        ${detailItem("理由代码", (call.gm_reason_codes || result.gm_agent_decision?.reason_codes || []).join("、") || "—")}
        ${detailItem("结构修复", repairs.length ? repairs.join("、") : "无")}
        ${detailItem("请求追踪", `response ${call.response_id || "—"} · retry ${Number(call.retry_count || 0)} · attempts ${Number(call.attempt_count || 1)}`)}
      </dl>
      ${renderV65CallPhases(call)}
      ${events.length ? `
        <section class="call-event-section">
          <h4>识别出的任务事件</h4>
          ${events.map(callEventHtml).join("")}
        </section>
      ` : '<p class="call-result-empty">本次结果没有生成任务事件。</p>'}
      ${messageActs.length ? `
        <section class="call-context-section">
          <h4>识别出的语义动作</h4>
          <div class="call-context-chips">
            ${messageActs.map((act) => `
              <span>${escapeHtml(act.act_type || "unknown")} · ${escapeHtml(act.semantic_kind || "none")} · ${escapeHtml(act.operation || "none")} · ${escapeHtml(act.goal_key || "—")}</span>
            `).join("")}
          </div>
        </section>
      ` : ""}
      ${contextLinks.length ? `
        <section class="call-context-section">
          <h4>上下文关联</h4>
          <div class="call-context-chips">
            ${contextLinks.map((link) => `
              <span>${escapeHtml(link.link_type || "unknown")} · ${escapeHtml(shortId(link.link_id, 18))} · ${escapeHtml(link.relation || "references")}</span>
            `).join("")}
          </div>
        </section>
      ` : ""}
      ${collaborations.length ? `
        <section class="call-context-section">
          <h4>协作意图</h4>
          <div class="call-context-chips">
            ${collaborations.map((intent) => `
              <span>${escapeHtml(intent.intent_type || "unknown")} · ${escapeHtml(intent.target_scope || "group")} · urgency ${escapeHtml(intent.urgency || "—")}</span>
            `).join("")}
          </div>
        </section>
      ` : ""}
      <details class="structured-json">
        <summary>查看完整结构化结果 JSON</summary>
        <pre>${escapeHtml(JSON.stringify(result, null, 2))}</pre>
      </details>
    </div>
  `;
}

function callResultMetric(label, value) {
  return `<div><span>${escapeHtml(label)}</span><strong>${escapeHtml(String(value))}</strong></div>`;
}

function callEventHtml(event) {
  const description = event.task_description || event.taskDescription || {};
  const fields = event.affected_fields || event.affectedFields || [];
  return `
    <article class="call-event-card">
      <header>
        <strong>${escapeHtml(description.title || "未命名任务事件")}</strong>
        <span>${escapeHtml(event.event_type || "update")}</span>
      </header>
      <dl class="detail-list">
        ${detailItem("操作", event.operation || "—")}
        ${detailItem("关联", `${event.link_type || "new_intent"}${event.link_id ? ` · ${shortId(event.link_id, 22)}` : ""}`)}
        ${detailItem("置信度", formatPercent(event.confidence))}
        ${detailItem("影响字段", fields.join("、") || "—")}
        ${detailItem("形成信号", event.formation_signal || "none")}
        ${detailItem("原因", event.reason_summary || "—")}
      </dl>
    </article>
  `;
}

function renderMetrics() {
  const events = allEvents();
  const statusCounts = events.reduce((accumulator, event) => {
    accumulator[event.status] = (accumulator[event.status] || 0) + 1;
    return accumulator;
  }, {});
  const finished = events.filter((event) => TERMINAL_STATUSES.has(event.status)).length;
  const elapsedMs = runState.startedAt
    ? (runState.finishedAt || Date.now()) - runState.startedAt
    : 0;
  const peakSample = Math.max(0, ...runState.samples.map((sample) => sample.processing));
  const errors = Number(statusCounts.failed || 0)
    + Number(statusCounts.superseded || 0)
    + Number(statusCounts.cancelled || 0);
  const llmMetrics = collectLlmMetrics();
  elements.metricProgress.textContent = `${finished} / ${events.length}`;
  elements.metricProgressHint.textContent = runState.running
    ? "异步处理中"
    : (events.length ? "本次运行已停止" : "等待开始");
  elements.metricQueued.textContent = String(statusCounts.queued || 0);
  elements.metricProcessing.textContent = String(statusCounts.processing || 0);
  elements.metricPeak.textContent = String(peakSample);
  elements.metricRealLlm.textContent = String(llmMetrics.providerAttempts);
  elements.metricRealLlmHint.textContent = llmMetrics.unknownProviderAttempts
    ? `已知精确值 · ${llmMetrics.unknownProviderAttempts} 个旧失败批次未记录`
    : `${llmMetrics.logicalCalls} 次逻辑调用 · 含重试`;
  elements.metricMockSkipped.textContent = `${llmMetrics.mockCalls} / ${llmMetrics.skipped}`;
  elements.metricElapsed.textContent = formatDuration(elapsedMs);
  elements.metricThroughput.textContent = elapsedMs > 0
    ? `${(finished / (elapsedMs / 1000)).toFixed(2)} msg/s`
    : "0 msg/s";
  elements.metricErrors.textContent = String(errors);
}

function renderChart() {
  if (!runState.samples.length) {
    elements.concurrencyChart.innerHTML = '<div class="chart-empty">运行后每 250ms 采样全局 processing 数量。</div>';
    return;
  }
  const maxValue = Math.max(
    1,
    runState.localWorkerCount,
    ...runState.samples.map((sample) => sample.processing + sample.queued),
  );
  elements.concurrencyChart.innerHTML = runState.samples.map((sample) => {
    const total = sample.processing + sample.queued;
    const processingHeight = `${Math.max(2, (total / maxValue) * 100)}%`;
    const queuedHeight = `${total > 0 ? (sample.queued / total) * 100 : 0}%`;
    const title = `${new Date(sample.at).toLocaleTimeString()} processing=${sample.processing}, queued=${sample.queued}`;
    return `<span class="chart-sample" style="--processing-height:${processingHeight};--queued-height:${queuedHeight}" title="${escapeHtml(title)}"></span>`;
  }).join("");
}

function logEvent(group, message, level = "") {
  runState.logs.push({
    at: new Date(),
    group,
    message,
    level,
  });
  if (runState.logs.length > 120) runState.logs.shift();
  elements.logCount.textContent = String(runState.logs.length);
  elements.eventLog.innerHTML = runState.logs.slice().reverse().map((item) => `
    <div class="log-line ${item.level}">
      <span class="log-time">${item.at.toLocaleTimeString([], { hour12: false })}</span>
      <span class="log-group">${escapeHtml(shortGroupName(item.group))}</span>
      <span class="log-message">${escapeHtml(item.message)}</span>
    </div>
  `).join("");
}

function renderSystemAdvice() {
  const workers = runState.localWorkerCount;
  const requestedGroups = clampNumber(elements.groupCount.value, 2, 12);
  if (workers <= 1) {
    elements.systemAdvice.textContent = "当前只有 1 个本地 Worker，群组会排队但不会出现跨群并发。请将 GM_AGENT_EMBEDDED_WORKERS 调高后重启。";
    elements.systemAdvice.classList.add("warning");
  } else if (requestedGroups < workers) {
    elements.systemAdvice.textContent = `当前有 ${workers} 个本地 Worker。把群数设置为 ${workers} 或更多，更容易观察满并发。`;
    elements.systemAdvice.classList.remove("warning");
  } else {
    elements.systemAdvice.textContent = `当前最多可由 ${workers} 个本地 Worker 同时处理不同群；同群仍保持串行。`;
    elements.systemAdvice.classList.remove("warning");
  }
}

function renderModelMode() {
  if (elements.forceMock.checked) {
    elements.modelModeHint.textContent = "适合先验证队列、隔离和状态流转；处理较快，峰值可能一闪而过";
  } else {
    elements.modelModeHint.textContent = "将调用当前真实模型，更容易观察并发，但会产生 token 费用";
  }
}

function setRunning(running) {
  runState.running = running;
  elements.startRunBtn.disabled = running;
  elements.stopRunBtn.disabled = !running;
  elements.cleanupRunBtn.disabled = running || !hasCleanupTargets();
  for (const field of [
    elements.groupCount,
    elements.messagesPerGroup,
    elements.submitInterval,
    elements.scenarioMode,
    elements.forceMock,
  ]) {
    field.disabled = running;
  }
}

function setConnection(mode, label) {
  elements.connectionStatus.className = `status-pill ${mode}`;
  elements.connectionStatus.innerHTML = `<span class="status-dot"></span>${escapeHtml(label)}`;
}

function resetRunState() {
  stopTimers();
  runState.runId = null;
  runState.groups = [];
  runState.logs = [];
  runState.samples = [];
  runState.startedAt = null;
  runState.finishedAt = null;
  runState.stopped = false;
  elements.eventLog.innerHTML = '<div class="log-empty">提交、领取、完成和错误会显示在这里。</div>';
  elements.logCount.textContent = "0";
  elements.overlapBadge.textContent = "正在采样";
  elements.metricPeakHint.textContent = "正在观察";
  elements.concurrencyChart.innerHTML = '<div class="chart-empty">正在等待第一个 Worker 样本…</div>';
  elements.llmCallBadge.textContent = "等待调用";
  elements.llmOverview.innerHTML = `
    <div class="llm-empty">
      运行后显示真实 Provider 请求次数、重试、Token、缓存命中和逐次调用延迟。
    </div>
  `;
}

function stopTimers() {
  if (runState.samplingTimer) window.clearInterval(runState.samplingTimer);
  if (runState.elapsedTimer) window.clearInterval(runState.elapsedTimer);
  runState.samplingTimer = null;
  runState.elapsedTimer = null;
}

function deriveGroupStatus(group) {
  const statuses = group.events.map((event) => event.status);
  if (statuses.some((status) => status === "processing")) return "processing";
  if (statuses.some((status) => status === "submitting")) return "submitting";
  if (statuses.some((status) => status === "queued")) return "queued";
  if (statuses.every((status) => status === "completed")) return "completed";
  if (statuses.some((status) => status === "failed")) return "failed";
  if (statuses.some((status) => status === "superseded")) return "superseded";
  return "preparing";
}

function calculatePeakOverlap() {
  const intervals = runState.groups.flatMap((group) =>
    group.events
      .filter((event) => event.startedAt && event.completedAt)
      .map((event) => ({
        groupKey: group.groupKey,
        start: Date.parse(event.startedAt),
        end: Date.parse(event.completedAt),
      })),
  );
  const points = intervals.flatMap((interval) => [
    { at: interval.start, delta: 1, groupKey: interval.groupKey },
    { at: interval.end, delta: -1, groupKey: interval.groupKey },
  ]).sort((left, right) => left.at - right.at || left.delta - right.delta);
  const active = new Map();
  let peakGroups = 0;
  for (const point of points) {
    active.set(point.groupKey, (active.get(point.groupKey) || 0) + point.delta);
    if (active.get(point.groupKey) <= 0) active.delete(point.groupKey);
    peakGroups = Math.max(peakGroups, active.size);
  }
  return peakGroups;
}

function persistRunManifest() {
  const previous = loadPreviousRun();
  const previousKeys = previous?.cleanupGroupKeys || previous?.groupKeys || [];
  const currentKeys = runState.groups.map((group) => group.groupKey).filter(Boolean);
  const cleanupGroupKeys = [...new Set([...previousKeys, ...currentKeys])];
  window.localStorage.setItem("gmagent.multiGroup.lastRun", JSON.stringify({
    schemaVersion: 2,
    runId: runState.runId,
    groupKeys: currentKeys,
    currentGroupKeys: currentKeys,
    cleanupGroupKeys,
    groupRefs: runState.groups.map((group) => ({
      index: group.index,
      groupId: group.groupId,
      groupKey: group.groupKey,
      name: group.name,
      scenarioKey: group.scenario?.key,
    })),
    startedAt: runState.startedAt ? new Date(runState.startedAt).toISOString() : null,
    finishedAt: runState.finishedAt ? new Date(runState.finishedAt).toISOString() : null,
    savedAt: new Date().toISOString(),
  }));
  elements.cleanupRunBtn.dataset.groupKeys = JSON.stringify(cleanupGroupKeys);
  elements.cleanupRunBtn.disabled = runState.running || cleanupGroupKeys.length === 0;
}

function loadPreviousRun() {
  return safeJsonParse(
    window.localStorage.getItem("gmagent.multiGroup.lastRun"),
    null,
  );
}

function hasCleanupTargets() {
  const stored = safeJsonParse(elements.cleanupRunBtn.dataset.groupKeys, []);
  return stored.length > 0 || runState.groups.some((group) => group.groupKey);
}

function extractRunId(groupId) {
  return String(groupId || "").match(/^multi-sim-(.+)-g\d+$/)?.[1] || null;
}

function historyGroupIndex(groupId) {
  return Number(String(groupId || "").match(/-g(\d+)$/)?.[1] || 0);
}

function scenarioForHistory(displayName, index) {
  const name = String(displayName || "");
  return Object.values(scenarios).find((scenario) => name.includes(scenario.title))
    || pickScenario(Math.max(0, index - 1), "mixed");
}

function minimumTimestamp(values) {
  const timestamps = values
    .map((value) => Date.parse(value))
    .filter((value) => Number.isFinite(value));
  return timestamps.length ? Math.min(...timestamps) : null;
}

function maximumTimestamp(values) {
  const timestamps = values
    .map((value) => Date.parse(value))
    .filter((value) => Number.isFinite(value));
  return timestamps.length ? Math.max(...timestamps) : null;
}

function pickScenario(index, mode) {
  if (mode !== "mixed" && scenarios[mode]) return scenarios[mode];
  return scenarios[scenarioOrder[index % scenarioOrder.length]];
}

function allEvents() {
  return runState.groups.flatMap((group) => group.events);
}

function totalEventCount() {
  return allEvents().length;
}

function terminalCount() {
  return allEvents().filter((event) => TERMINAL_STATUSES.has(event.status)).length;
}

function formatStorage(storage) {
  if (!storage) return "—";
  const backend = storage.backend || "unknown";
  return storage.sharedAcrossReplicas ? `${backend} · 共享` : `${backend} · 本地`;
}

function formatEventDuration(event) {
  if (!event.acceptedAt) return "—";
  const start = event.startedAt ? Date.parse(event.startedAt) : Date.parse(event.acceptedAt);
  const end = event.completedAt ? Date.parse(event.completedAt) : Date.now();
  return formatDuration(Math.max(0, end - start));
}

function formatDuration(milliseconds) {
  if (!Number.isFinite(milliseconds)) return "—";
  if (milliseconds < 1000) return `${Math.round(milliseconds)}ms`;
  return `${(milliseconds / 1000).toFixed(1)}s`;
}

function formatPercent(value) {
  const normalized = normalizeRatio(value);
  return `${Math.round(normalized * 100)}%`;
}

function normalizeRatio(value) {
  const numeric = Number(value || 0);
  if (!Number.isFinite(numeric) || numeric <= 0) return 0;
  return numeric > 1 ? Math.min(1, numeric / 100) : Math.min(1, numeric);
}

function numberText(value) {
  const numeric = Number(value || 0);
  if (!Number.isFinite(numeric)) return "0";
  return Math.round(numeric).toLocaleString("zh-CN");
}

function statusClass(status) {
  return String(status || "preparing").replace(/[^a-z-]/g, "");
}

function shortId(value, length = 12) {
  const text = String(value || "");
  return text.length > length ? `${text.slice(0, length)}…` : text;
}

function shortGroupName(value) {
  const text = String(value || "system");
  if (text === "system") return "system";
  return text.split("·")[0].trim().slice(0, 8);
}

function makeRunId() {
  const now = new Date();
  const date = [
    now.getFullYear(),
    String(now.getMonth() + 1).padStart(2, "0"),
    String(now.getDate()).padStart(2, "0"),
  ].join("");
  const time = [
    String(now.getHours()).padStart(2, "0"),
    String(now.getMinutes()).padStart(2, "0"),
    String(now.getSeconds()).padStart(2, "0"),
  ].join("");
  return `${date}-${time}-${Math.random().toString(36).slice(2, 6)}`;
}

function clampNumber(value, minimum, maximum) {
  const parsed = Number.parseInt(value, 10);
  if (!Number.isFinite(parsed)) return minimum;
  return Math.min(maximum, Math.max(minimum, parsed));
}

function delay(milliseconds) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

async function fetchJson(url, options = {}) {
  const response = await fetch(url, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload?.detail;
    const message = typeof detail === "string"
      ? detail
      : (detail?.message || detail?.code || `HTTP ${response.status}`);
    throw new Error(message);
  }
  return payload;
}

function safeJsonParse(value, fallback) {
  if (!value) return fallback;
  try {
    return JSON.parse(value);
  } catch {
    return fallback;
  }
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}
