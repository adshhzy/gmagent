function html(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function chips(values) {
  return values.length
    ? `<div class="call-context-chips">${values.map((value) => `<span>${html(value)}</span>`).join("")}</div>`
    : '<p class="call-result-empty">无</p>';
}

function roleFacts(delta) {
  const roleFields = new Set([
    "owner", "accountable_owner", "execution_owner", "participants",
    "reviewers", "approvers", "delivery_recipients",
  ]);
  return (delta.field_ops || [])
    .filter((operation) => roleFields.has(operation.field))
    .map((operation) => `${operation.field}: ${operation.value || "remove"}`);
}

export function renderV65CallPhases(call) {
  const observation = call.semantic_observation || call.observation;
  const decision = call.action_decision;
  if (!observation && !decision) return "";
  const deltas = observation?.task_deltas || [];
  const acts = observation?.message_acts || [];
  const readiness = decision?.work_readiness || [];
  const proposals = decision?.proposals || {};
  const plan = call.validated_plan || call.action_plan || {};
  const states = plan.state_actions || [];
  const executions = proposals.execution || [];
  const interaction = proposals.interaction;
  const outcome = call.effective_outcome || {};
  const violations = (plan.verdicts || []).flatMap((verdict) =>
    (verdict.violations || []).map((violation) =>
      `${verdict.proposal_kind}/${verdict.action}: ${violation.code}`,
    ),
  );
  const phaseJson = {
    semantic_observation: observation,
    action_decision: decision,
    validated_plan: plan,
    effective_outcome: outcome,
  };
  return `
    <section class="call-event-section v65-phase-section">
      <h4>V6.5 四阶段审计</h4>
      <div class="call-result-metrics">
        <div><span>Observation</span><strong>${acts.length} acts / ${deltas.length} deltas</strong></div>
        <div><span>ActionDecision</span><strong>${html(decision?.participation?.disposition || decision?.participation?.timing || "none")}</strong></div>
        <div><span>ActionPlan</span><strong>${html(plan.status || "—")}</strong></div>
        <div><span>Outcome</span><strong>${(outcome.state_effects || []).length} state / ${(outcome.execution_effects || []).length} execution</strong></div>
      </div>
      <h4>语义事实</h4>
      ${chips([
        ...acts.map((act) => `${act.act_type || "unknown"} · ${act.semantic_kind || "none"} · ${act.durability || "—"}`),
        ...deltas.map((delta, index) => `#${index} ${delta.intent_key} · ${delta.formation_signal} · ${(delta.commitment_evidence || []).join("+") || "none"}`),
        ...deltas.flatMap(roleFacts),
      ])}
      <h4>动作判断与就绪性</h4>
      ${chips([
        `participation: ${decision?.participation?.necessity || "none"} / ${decision?.participation?.basis || "—"}`,
        ...readiness.map((item) => `#${item.source_delta_index} ${item.status}${(item.gaps || []).length ? ` · 缺 ${item.gaps.join("、")}` : ""}`),
        ...(interaction ? [`interaction: ${interaction.action}`] : []),
        ...states.map((item) => `projected state: ${item.action} #${(item.source_delta_indexes || []).join(",")}`),
        ...executions.map((item) => `execution: ${item.action} → ${(item.target_agent_refs || []).join("、") || "—"}`),
      ])}
      ${violations.length ? `<h4>有限协议拒绝</h4>${chips(violations)}` : ""}
      <details class="structured-json">
        <summary>查看四阶段完整 JSON</summary>
        <pre>${html(JSON.stringify(phaseJson, null, 2))}</pre>
      </details>
    </section>
  `;
}
