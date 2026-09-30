// A read model, not a second intent classifier. Every displayed statement is
// either an accepted field, a attributed quote, or an explicitly labelled UI
// suggestion. In particular risks and old scope entries never infer progress.
const terminal = new Set(["completed", "cancelled", "superseded"]);
const text = (value) => typeof value === "string" ? value.trim() : "";
const itemText = (value) => text(value) || text(value?.text) || text(value?.label) || text(value?.title) || text(value?.name) || text(value?.value);
const unique = (values) => [...new Set(values.map(itemText).filter(Boolean))];
const inactiveConditions = new Set(["resolved", "completed", "superseded", "withdrawn", "rejected", "cancelled"]);

// Keep field-level provenance when available. Plain legacy strings are clues,
// not evidence that a dependency is still blocking the whole workstream.
function conditionRecords(data, field, resolvedField) {
  const supplied = data.conditionFacts?.[field];
  const records = Array.isArray(supplied) ? supplied : (Array.isArray(data[field]) ? data[field] : []);
  const resolved = new Set(unique(Array.isArray(data[resolvedField]) ? data[resolvedField] : []));
  for (const record of records) {
    if (inactiveConditions.has(text(record?.status).toLowerCase())) resolved.add(itemText(record));
  }
  const seen = new Set();
  return records.flatMap((record) => {
    const value = itemText(record);
    if (!value || resolved.has(value) || seen.has(value)) return [];
    seen.add(value);
    return [{ text: value, status: text(record?.status) || "unverified",
      source: text(record?.source) || `${data.sourceRecordKind || "task"}.${field}`,
      evidenceMessageIds: unique(Array.isArray(record?.evidenceMessageIds) ? record.evidenceMessageIds : []),
      sourceMessageId: text(record?.sourceMessageId), observedAt: text(record?.observedAt) }];
  });
}

function chooseCondition(records, latestId) {
  // An exact field-level anchor is stronger than list order. Do not assign the
  // task's latest message to an unrelated historical condition.
  return records.find((record) => latestId && (record.sourceMessageId === latestId || record.evidenceMessageIds.includes(latestId)))
    || records.find((record) => record.status === "active") || records[0];
}

// A business brief is an accepted, evidence-backed input, not a conclusion
// inferred in the browser. Unsupported/draft fields stay out of the first read.
function acceptedBusinessState(data, latest, evidence) {
  const state = data.businessState;
  const empty = { current: null, next: null, nextLifecycle: null, summaryLifecycle: null, gates: [], resolvedGates: [], closedGates: [], hasUnresolvedGate: false, conflicts: [], hasNewerDiscussion: false };
  if (!state || typeof state !== "object" || Array.isArray(state) || state.status !== "accepted") return empty;
  const availableIds = new Set([...evidence, latest].filter((item) => text(item?.text)).map((item) => item.id));
  const supported = (record) => record && typeof record === "object" && !Array.isArray(record)
    && record.evidenceAvailable !== false
    && Array.isArray(record.evidenceMessageIds) && record.evidenceMessageIds.length > 0
    && record.evidenceMessageIds.every((id) => typeof id === "string" && availableIds.has(id));
  const attribution = (record) => ({ evidenceIds: unique(record.evidenceMessageIds),
    evidenceId: record.evidenceMessageIds[0], observedAt: text(record.observedAt) });
  const conflicts = (Array.isArray(state.conflicts) ? state.conflicts : []).flatMap((item) => {
    const value = typeof item === "string" ? text(item) : text(item?.text);
    return value ? [{ text: value, evidenceIds: Array.isArray(item?.evidenceMessageIds)
      ? unique(item.evidenceMessageIds).filter((id) => availableIds.has(id)) : [] }] : [];
  });
  const lifecycleFact = (record) => record?.lifecycleEvidenceAvailable === true
    ? { ...record, evidenceAvailable: true, evidenceMessageIds: record.lifecycleEvidenceMessageIds || [] } : record;
  const summaryState = lifecycleFact(state.factLifecycle?.summary);
  const nextState = lifecycleFact(state.factLifecycle?.nextStep);
  const summaryLifecycle = supported(summaryState) ? summaryState : null;
  const nextLifecycle = supported(nextState) ? nextState : null;
  const summary = state.currentSummary;
  const current = summaryLifecycle?.lifecycleStatus === "withdrawn"
    ? { text: "原先的业务结论已撤回，新的结论尚未记录。", label: "业务结论已撤回", source: "business_state.summary_withdrawn", ...attribution(summaryLifecycle) }
    : text(summary?.text) && supported(summary) && !inactiveConditions.has(summary.lifecycleStatus)
    ? { text: summary.text.trim(), label: "当前结论 · 已接受简报", source: "business_state.current_summary", ...attribution(summary) } : null;
  const step = state.nextStep;
  const next = text(step?.text) && supported(step) && !inactiveConditions.has(step.lifecycleStatus)
    && !inactiveConditions.has(nextLifecycle?.lifecycleStatus)
    ? { text: step.text.trim(), owner: text(step.owner), deadline: text(step.deadline),
      label: "已记录的下一步", source: "business_state.next_step", ...attribution(step) } : null;
  const gateRecords = Array.isArray(state.gates) ? state.gates : [];
  const normalizeGate = (gate) => ({ id: text(gate.id), scope: gate.scope, stage: text(gate.stage), reason: text(gate.reason),
    releaseCondition: text(gate.releaseCondition), waitingFor: text(gate.waitingFor), ...attribution(gate) });
  const gates = gateRecords.filter((gate) => gate?.status === "active" && ["stage", "workstream"].includes(gate.scope)
    && supported(gate) && [gate.reason, gate.releaseCondition, gate.waitingFor].some((value) => text(value)))
    .map(normalizeGate);
  const resolvedGates = gateRecords.filter((gate) => gate?.status === "resolved"
    && ["stage", "workstream"].includes(gate.scope) && supported(gate)).map(normalizeGate);
  const closedGates = gateRecords.filter((gate) => ["resolved", "cancelled", "withdrawn"].includes(gate?.status)
    && ["stage", "workstream"].includes(gate.scope) && supported(lifecycleFact(gate)))
    .map((gate) => ({ ...normalizeGate(lifecycleFact(gate)), status: gate.status }));
  if ((text(summary?.text) && !current) || (text(step?.text) && !next && !inactiveConditions.has(nextLifecycle?.lifecycleStatus) && !inactiveConditions.has(step.lifecycleStatus))
      || gateRecords.some((gate) => gate?.status === "active" && !supported(gate))) {
    conflicts.push({ text: "部分结构化简报缺少可核验的原话依据，暂未作为当前结论展示。", evidenceIds: [] });
  }
  if (terminal.has(data.progressStatus?.value) && gates.length) {
    conflicts.push({ text: "业务状态已结束，但结构化记录中仍有未解除的放行条件；请核对两处记录。", evidenceIds: [] });
  }
  const terminalConflict = terminal.has(data.progressStatus?.value) && conflicts.length > 0;
  return { current: terminalConflict && current?.source !== "business_state.summary_withdrawn" ? null : current, next: terminalConflict ? null : next,
    nextLifecycle: nextLifecycle ? { ...nextLifecycle, ...attribution(nextLifecycle) } : null,
    summaryLifecycle: summaryLifecycle ? { ...summaryLifecycle, ...attribution(summaryLifecycle) } : null,
    gates: terminal.has(data.progressStatus?.value) ? [] : gates, resolvedGates, closedGates, conflicts,
    hasUnresolvedGate: gateRecords.some((gate) => gate?.status === "active"),
    hasNewerDiscussion: state.hasNewerDiscussion === true };
}

export function buildWorkstreamBrief(node) {
  const data = node.data || {};
  const source = data.sourceRecordKind || node.recordRef?.type || "task";
  const scope = unique(Array.isArray(data.scope) ? data.scope : []);
  const evidence = Array.isArray(data.evidence) ? data.evidence : [];
  // A quoted latest update is a fallback, not a comprehensive summary.
  const latest = data.latestDiscussionMessageId ? data.latestDiscussion : data.latestDiscussion || evidence.at(-1);
  const candidates = [
    [text(data.objective), "讨论目标", `${source}.objective`],
    [text(data.deliverable), "交付目标", `${source}.deliverable`],
    [scope[0], "讨论要点 · 记录摘取", `${source}.scope`],
    [text(latest?.text), "最近关联原话", "message"],
  ];
  const selected = candidates.find(([value]) => value && value !== node.label);
  const summary = selected ? { text: selected[0], label: selected[1], source: selected[2],
    evidenceId: selected[2] === "message" ? latest.id : "" }
    : { text: "还没有足够的内容记录，可以先查看关联原话。", label: "讨论内容待补充", source: "unavailable", evidenceId: "" };
  // The original summary remains the accepted goal/excerpt contract. A current
  // reading surface is separate and explicitly attributed, never a new status.
  const business = acceptedBusinessState(data, latest, evidence);
  const current = business.current || (text(data.latestDiscussion?.text) && latest === data.latestDiscussion
    ? { text: latest.text, label: "最近关联原话", source: "message", evidenceId: latest.id || "" } : null);
  const progress = data.progressStatus?.value || "unknown";
  const execution = data.executionStatus?.value;
  const executionValues = new Set([execution, ...(data.executionStatus?.items || []).map((item) => item.value)]);
  const riskRecords = conditionRecords(data, "risks", "resolvedRisks");
  const dependencyRecords = conditionRecords(data, "dependencies", "resolvedDependencies");
  const risks = riskRecords.map((record) => record.text);
  const dependencies = dependencyRecords.map((record) => record.text);
  const reason = text(data.blockingReason);
  const machineReason = /^[a-z][a-z0-9_:.\-]*$/.test(reason);
  let attention;
  if (terminal.has(progress)) {
    attention = { kind: "closed", tone: progress === "completed" ? "positive" : "neutral", title: progress === "completed" ? "这条工作已记录完成" : "这条工作已结束", text: "可核对最终交付与变更经过；历史风险不代表当前仍然阻塞。", suggestion: "" };
  } else if (["blocked", "failed"].includes(progress)) {
    const failed = progress === "failed";
    attention = { kind: "blocker", tone: "danger", title: reason && !machineReason ? (failed ? "失败原因 · 记录中的说明" : "当前卡点 · 记录中的原因") : `已记录${failed ? "失败" : "受阻"}，具体原因待确认`,
      text: reason && !machineReason ? reason : `状态已标记${failed ? "失败" : "受阻"}，但没有可直接说明${failed ? "失败原因" : "业务卡点"}的原因记录。`,
      suggestion: failed ? "核对失败原因，以及是否需要重试或调整安排。" : "先核对具体卡点、解除条件，以及由谁跟进。" };
    if (reason && !machineReason) {
      Object.assign(attention, { source: "blocking_reason", label: "记录原因", concrete: true });
    } else {
      const dependency = chooseCondition(dependencyRecords, latest?.id);
      if (dependency) {
        Object.assign(attention, { tone: "warning", title: "等待条件 · 依赖记录", text: dependency.text,
          source: "dependency", label: "依赖记录", concrete: true,
          evidenceIds: unique([...dependency.evidenceMessageIds, dependency.sourceMessageId]),
          note: dependency.status === "unverified" ? "依赖记录尚未逐项核实；不代表整项工作都已停滞。" : "这是记录中的依赖条件；影响哪些阶段仍需结合原话核对。",
          suggestion: "核对这项条件是否仍未满足，以及由谁跟进、满足后能推进哪一步。" });
      } else if (text(latest?.text)) {
        Object.assign(attention, { tone: "warning", title: "最近发言 · 核对当前卡点", text: latest.text,
          source: "message", label: "关联原话", concrete: true, evidenceIds: latest.id ? [latest.id] : [],
          note: "原话提供讨论线索，不等同于已经确认的阻塞原因。" });
      }
      attention.dataNote = `${failed ? "失败" : "阻塞"}原因尚未单独结构化，未据此补写业务状态。`;
    }
  } else if (["blocked", "failed", "awaiting_authorization", "awaiting_confirmation"].some((value) => executionValues.has(value))) {
    const authorization = executionValues.has("awaiting_authorization");
    attention = { kind: "execution", tone: "warning", title: authorization ? "GM 执行正在等待授权" : "GM 执行需要关注",
      text: `GM 执行记录：${data.executionStatus?.label || "待核对"}。这不等于群内工作整体受阻。`,
      suggestion: authorization ? "核对执行范围与授权条件，再决定是否授权。" : "查看 GM 执行记录，确认需要补充什么。" };
  } else if (data.recognitionStatus?.value === "awaiting_confirmation" || data.recognitionStatus?.value === "forming") {
    attention = { kind: "confirmation", tone: "warning", title: "这条意图还需要确认", text: "当前仍在形成或确认阶段，不能把提议当作已经确定的安排。", suggestion: "先确认是否要做，以及期望的交付结果。" };
  } else if (risks.length || dependencies.length) {
    attention = { kind: "verification", tone: "warning", title: "有条件需要核对", text: `${risks.length ? "风险记录" : "依赖记录"}：${risks[0] || dependencies[0]}`, suggestion: "确认这些条件是否仍然有效、是否已解除；未核实前不判为当前阻塞。" };
    const record = risks.length ? riskRecords[0] : dependencyRecords[0];
    Object.assign(attention, { source: risks.length ? "risk" : "dependency", label: risks.length ? "风险记录" : "依赖记录",
      concrete: true, evidenceIds: unique([...record.evidenceMessageIds, record.sourceMessageId]) });
  } else if (progress === "unknown") {
    attention = { kind: "unknown", tone: "neutral", title: "当前进展还需要确认", text: "已记录讨论内容，但尚不能确认实际推进到哪一步；这不代表工作受阻。", suggestion: "补充最近完成了什么、接下来准备做什么。" };
  } else {
    attention = { kind: "progress", tone: "neutral", title: "继续关注下一次交付", text: `工作进展记录为“${data.progressStatus?.label || progress}”；暂未记录明确的阻塞原因。`, suggestion: "按已有安排跟进下一次交付，并核对新的变化。" };
  }
  // An explicit stage gate describes only that stage. It never rewrites the
  // workstream progress or turns a recorded preparation into a stopped task.
  const gate = business.gates.find((item) => item.scope === "workstream") || business.gates[0];
  if (gate) {
    attention = { kind: "gate", tone: gate.scope === "workstream" && ["blocked", "failed"].includes(progress) ? "danger" : "warning",
      title: gate.scope === "stage" ? "阶段放行条件" : "已记录的推进条件", label: gate.scope === "stage" ? "阶段待放行" : "推进条件",
      text: gate.reason || gate.waitingFor || gate.releaseCondition, source: "business_gate", concrete: true,
      evidenceIds: gate.evidenceIds, observedAt: gate.observedAt, stage: gate.stage,
      scope: gate.scope, gateId: gate.id, gateIndex: business.gates.indexOf(gate),
      releaseCondition: gate.releaseCondition, waitingFor: gate.waitingFor,
      note: gate.scope === "stage" ? "该条件只影响标明的阶段，不据此判断整项工作停止。" : "影响范围来自已接受的业务记录，不代表 GM 执行状态。",
      suggestion: "" };
  } else if (business.closedGates.length && !business.hasUnresolvedGate && !terminal.has(progress)
      && ["blocker", "verification"].includes(attention.kind)) {
    const allResolved = business.closedGates.every((gate) => gate.status === "resolved");
    attention = { kind: "verification", tone: "neutral", title: allResolved ? "放行条件已记录解除" : "原有放行条件已结束", label: allResolved ? "已解除条件" : "已结束条件",
      text: allResolved ? `已有 ${business.closedGates.length} 项放行条件记录解除；整体进展仍以业务状态为准。`
        : `已有 ${business.closedGates.length} 项条件记录解除、取消或撤回，不再作为当前放行要求；整体进展仍以业务状态为准。`, source: "business_gate_resolved",
      evidenceIds: unique(business.closedGates.flatMap((item) => item.evidenceIds)), concrete: true,
      note: ["blocked", "failed"].includes(progress) ? "整体状态仍标为受阻或失败，请核对状态与已结束条件是否同步。" : "旧依赖与风险保留在历史条件区，不重新作为当前卡点。", suggestion: "" };
  }
  if (["dependency", "risk"].includes(attention.source)) {
    const record = [...dependencyRecords, ...riskRecords].find((item) => item.text === attention.text
      || attention.text === `${attention.label}：${item.text}`);
    attention.verification = record?.status === "active" ? "recorded_active" : "unverified";
    attention.observedAt = record?.observedAt || "";
  }
  const points = unique([data.deliverable, ...scope]).filter((value) => value !== summary.text);
  const arrangements = unique(Array.isArray(data.executionSteps) ? data.executionSteps : []);
  return { summary, current, attention, next: business.next, nextLifecycle: business.nextLifecycle,
    summaryLifecycle: business.summaryLifecycle, gates: business.gates, conflicts: business.conflicts,
    hasNewerDiscussion: business.hasNewerDiscussion,
    points, arrangements, risks, dependencies,
    conditionRecords: { risks: riskRecords, dependencies: dependencyRecords },
    owner: text(data.owner), deadline: text(data.deadline),
    latest, changes: Array.isArray(data.discussionChanges) ? data.discussionChanges : [],
    constraints: unique([...(Array.isArray(data.constraints) ? data.constraints : []), ...(Array.isArray(data.acceptanceCriteria) ? data.acceptanceCriteria : [])]),
  };
}

// Shared by the canvas and evaluation observer: never substitute a generic
// attention heading for the concrete, source-qualified content underneath it.
export function buildWorkstreamCardContent(node) {
  const brief = buildWorkstreamBrief(node);
  const { attention } = brief;
  const reading = brief.current || brief.summary;
  const omitAttention = (brief.current && ["unknown", "progress"].includes(attention.kind))
    || (attention.source === "message" && reading.text === attention.text);
  const label = attention.label || "";
  const body = label && attention.text.startsWith(`${label}：`) ? attention.text.slice(label.length + 1) : attention.text;
  return { summary: reading.text, summaryLabel: reading.label,
    attention: omitAttention ? "" : attention.concrete ? `${label}｜${body}` : attention.title,
    attentionLabel: omitAttention ? "" : label, attentionTone: attention.tone };
}
