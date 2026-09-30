import test from "node:test";
import assert from "node:assert/strict";
import { buildWorkstreamBrief, buildWorkstreamCardContent } from "../web/workstream-brief.js";
import { workstreamDetailHtml } from "../web/state-map-panel.js";

const quote = (overrides = {}) => ({
  id: "msg-example", text: "先等对方确认具体时间。", author: "小周",
  timestamp: "2026-08-18T10:00:00+08:00", source: "human", ...overrides,
});
const workstream = (data = {}, overrides = {}) => ({
  id: "workstream-internal-481", kind: "workstream", label: "快闪活动改期",
  recordRef: { type: "task", id: "task-internal-582" },
  canonicalStatus: "confirmed",
  data: {
    progressStatus: { value: "unknown", label: "进展待明确", source: "unavailable" },
    recognitionStatus: { value: "confirmed", label: "已确认", source: "task.status" },
    executionStatus: { value: "not_requested", label: "未发现执行记录", items: [] },
    ...data,
  },
  ...overrides,
});

// Closed source drawers must not put their inner text on the first reading
// surface. Remove nested <details> sections without depending on a DOM package.
function withoutClosedDetails(html) {
  let depth = 0;
  let previous = 0;
  let visible = "";
  for (const match of html.matchAll(/<\/?details\b[^>]*>/g)) {
    if (depth === 0) visible += html.slice(previous, match.index);
    depth += match[0].startsWith("</") ? -1 : 1;
    assert.ok(depth >= 0, "details elements are balanced");
    previous = match.index + match[0].length;
  }
  assert.equal(depth, 0, "details elements are closed");
  return visible + html.slice(previous);
}

test("summary is the accepted objective, not the last scope sentence or latestUpdate", () => {
  const brief = buildWorkstreamBrief(workstream({
    objective: "把活动改到双方都能到场的周末。",
    deliverable: "一份确认后的时间与会场安排。",
    scope: ["确认合作方档期。", "那就辛苦你再问一下。"],
    latestUpdate: "那就辛苦你再问一下。",
    evidence: [quote()],
  }));
  assert.deepEqual(brief.summary, {
    text: "把活动改到双方都能到场的周末。", label: "讨论目标",
    source: "task.objective", evidenceId: "",
  });
  assert.ok(brief.points.includes("一份确认后的时间与会场安排。"));
});

test("deliverable wins over scope when objective is absent or merely repeats the title", () => {
  for (const objective of [undefined, "", "快闪活动改期"]) {
    const brief = buildWorkstreamBrief(workstream({
      objective, deliverable: "确认一份场地和人员都可行的改期安排。",
      scope: ["咨询场地方。", "好的。"],
    }));
    assert.equal(brief.summary.text, "确认一份场地和人员都可行的改期安排。");
    assert.equal(brief.summary.label, "交付目标");
    assert.equal(brief.summary.source, "task.deliverable");
  }
});

test("scope fallback is honestly labelled as an excerpt rather than a generated conclusion", () => {
  const brief = buildWorkstreamBrief(workstream({ scope: ["确认会场改期是否有空档。", "收到。"] }));
  assert.equal(brief.summary.text, "确认会场改期是否有空档。");
  assert.equal(brief.summary.label, "讨论要点 · 记录摘取");
});

test("quote fallback keeps the message provenance and is not labelled a summary", () => {
  const latest = quote({ id: "msg-latest", text: "会场那边说周日可以，等小林确认。" });
  const brief = buildWorkstreamBrief(workstream({ evidence: [quote(), latest] }));
  assert.equal(brief.summary.text, latest.text);
  assert.equal(brief.summary.label, "最近关联原话");
  assert.equal(brief.summary.source, "message");
  assert.equal(brief.summary.evidenceId, latest.id);
});

test("missing accepted content and evidence produces an honest unknown fallback", () => {
  const brief = buildWorkstreamBrief(workstream());
  assert.equal(brief.summary.source, "unavailable");
  assert.equal(brief.summary.evidenceId, "");
  assert.match(brief.summary.text, /还没有足够/);
  assert.equal(brief.attention.kind, "unknown");
  assert.match(brief.attention.text, /不代表工作受阻/);
  assert.equal(brief.owner, "");
  assert.equal(brief.deadline, "");
});

test("an unavailable exact latest message never falls back to another associated quote", () => {
  const brief = buildWorkstreamBrief(workstream({
    latestDiscussionMessageId: "msg-deleted-exact",
    latestDiscussion: null,
    evidence: [quote({ text: "这是早先关联的话，不是指定的最新发言。" })],
  }));
  assert.equal(brief.latest, null);
  assert.equal(brief.summary.source, "unavailable");
  assert.doesNotMatch(brief.summary.text, /早先关联/);
});

test("an exact latest message is used even when another evidence happens to sort later", () => {
  const latest = quote({ id: "msg-change-anchor", text: "这条才是变更记录关联的发言。" });
  const brief = buildWorkstreamBrief(workstream({
    latestDiscussionMessageId: latest.id, latestDiscussion: latest,
    evidence: [latest, quote({ id: "msg-other", text: "不能只按数组尾部取这条。" })],
  }));
  assert.equal(brief.latest, latest);
  assert.equal(brief.summary.evidenceId, latest.id);
});

test("risk and dependency records invite verification, never infer current blockage", () => {
  for (const fields of [
    { risks: ["合规审批可能来不及。"] },
    { dependencies: ["需等待场地方盖章。"] },
  ]) {
    const brief = buildWorkstreamBrief(workstream({ objective: "调整活动时间。", ...fields }));
    assert.equal(brief.attention.kind, "verification");
    assert.notEqual(brief.attention.tone, "danger");
    assert.match(brief.attention.suggestion, /未核实前不判为当前阻塞/);
  }
});

test("ID-only record objects never become a summary, risk headline or execution content", () => {
  const brief = buildWorkstreamBrief(workstream({
    scope: [{ id: "scope-internal-137" }],
    risks: [{ id: "risk-internal-248" }],
    dependencies: [{ id: "dependency-internal-359" }],
    executionSteps: [{ id: "execution-internal-460" }],
    constraints: [{ id: "constraint-internal-571" }],
  }));
  assert.equal(brief.summary.source, "unavailable");
  assert.equal(brief.attention.kind, "unknown");
  assert.deepEqual(brief.points, []);
  assert.deepEqual(brief.risks, []);
  assert.deepEqual(brief.dependencies, []);
  assert.deepEqual(brief.arrangements, []);
  assert.deepEqual(brief.constraints, []);
});

test("objects retain human-readable labels without showing their technical IDs", () => {
  const brief = buildWorkstreamBrief(workstream({
    scope: [{ id: "scope-internal-137", text: "确认场地改期空档。" }],
    risks: [{ id: "risk-internal-248", label: "审批时间可能不够。" }],
    dependencies: [{ id: "dependency-internal-359", title: "等待场地方的书面确认。" }],
    executionSteps: [{ id: "execution-internal-460", name: "联系场地方。" }],
  }));
  assert.equal(brief.summary.text, "确认场地改期空档。");
  assert.equal(brief.attention.text, "风险记录：审批时间可能不够。");
  assert.deepEqual(brief.dependencies, ["等待场地方的书面确认。"]);
  assert.deepEqual(brief.arrangements, ["联系场地方。"]);
  assert.doesNotMatch(JSON.stringify(brief), /-internal-/);
});

test("explicitly resolved risks and dependencies never remain the priority attention item", () => {
  const brief = buildWorkstreamBrief(workstream({
    risks: ["审批时间可能不足。", { id: "risk-2", text: "露天区域可能下雨。" }],
    resolvedRisks: [{ text: "审批时间可能不足。" }, "露天区域可能下雨。"],
    dependencies: ["等待场地授权。", { title: "等待讲师确认。" }],
    resolvedDependencies: ["等待场地授权。", { label: "等待讲师确认。" }],
  }));
  assert.deepEqual(brief.risks, []);
  assert.deepEqual(brief.dependencies, []);
  assert.equal(brief.attention.kind, "unknown");
  assert.doesNotMatch(brief.attention.text, /审批|下雨|场地|讲师/);
});

test("condition objects with explicit inactive statuses are not resurrected", () => {
  for (const status of ["resolved", "completed", "superseded", "withdrawn", "rejected", "cancelled"]) {
    const brief = buildWorkstreamBrief(workstream({
      risks: [{ text: "早期审批问题。", status }],
      dependencies: [{ text: "早期场地授权条件。", status }],
    }));
    assert.deepEqual(brief.risks, [], status);
    assert.deepEqual(brief.dependencies, [], status);
    assert.notEqual(brief.attention.kind, "verification", status);
  }
});

test("removing a resolved condition does not hide other still-unverified conditions", () => {
  const brief = buildWorkstreamBrief(workstream({
    risks: ["审批时间不足。", "天气变化。"], resolvedRisks: ["审批时间不足。"],
    dependencies: [{ text: "等待授权。", status: "resolved" }, { text: "等待讲师确认。", status: "open" }],
  }));
  assert.deepEqual(brief.risks, ["天气变化。"]);
  assert.deepEqual(brief.dependencies, ["等待讲师确认。"]);
  assert.equal(brief.attention.kind, "verification");
  assert.equal(brief.attention.text, "风险记录：天气变化。");
});

test("positive or alarming natural-language words cannot determine business progress", () => {
  for (const sentence of ["这件事已经完成了。", "正在推进，下午交付。", "审批被卡住了。", "都解决了，可以上线。"] ) {
    const brief = buildWorkstreamBrief(workstream({
      objective: "协调改期安排。", scope: [sentence], evidence: [quote({ text: sentence })],
    }));
    assert.equal(brief.attention.kind, "unknown", sentence);
    assert.notEqual(brief.attention.kind, "closed", sentence);
    assert.notEqual(brief.attention.kind, "blocker", sentence);
  }
});

test("explicit blocked status shows its recorded business reason above generic risks", () => {
  const brief = buildWorkstreamBrief(workstream({
    progressStatus: { value: "blocked", label: "已受阻" },
    blockingReason: "场地方尚未提供盖章版授权书。",
    risks: ["早期曾担心天气不佳。"],
  }));
  assert.equal(brief.attention.kind, "blocker");
  assert.equal(brief.attention.tone, "danger");
  assert.equal(brief.attention.text, "场地方尚未提供盖章版授权书。");
  assert.match(brief.attention.title, /记录中的原因/);
});

test("blocked status without a human-readable reason requests clarification, not an invented blocker", () => {
  for (const reason of [undefined, "", "missing_required_fields", "gm.awaiting_approval"]) {
    const brief = buildWorkstreamBrief(workstream({
      progressStatus: { value: "blocked", label: "已受阻" },
      blockingReason: reason, risks: ["早期审批风险，不应被替换成当前原因。"],
    }));
    assert.equal(brief.attention.kind, "blocker");
    assert.match(brief.attention.title, /具体原因待确认/);
    assert.doesNotMatch(brief.attention.text, /missing_required_fields|gm\.awaiting_approval|早期审批/);
  }
});

test("terminal work is never reopened by old risks, reasons or GM wait records", () => {
  for (const value of ["completed", "cancelled", "superseded"]) {
    const brief = buildWorkstreamBrief(workstream({
      progressStatus: { value, label: "结束状态" },
      blockingReason: "旧审批阻塞。", risks: ["旧风险。"], dependencies: ["旧依赖。"],
      executionStatus: { value: "awaiting_authorization", label: "待授权", items: [] },
    }));
    assert.equal(brief.attention.kind, "closed", value);
    assert.match(brief.attention.text, /历史风险不代表当前仍然阻塞/);
    assert.equal(brief.attention.suggestion, "");
  }
});

test("GM authorization attention is separate from business-progress status", () => {
  const brief = buildWorkstreamBrief(workstream({
    executionStatus: { value: "awaiting_authorization", label: "待授权", items: [] },
  }));
  assert.equal(brief.attention.kind, "execution");
  assert.match(brief.attention.title, /GM 执行正在等待授权/);
  assert.match(brief.attention.text, /不等于群内工作整体受阻/);
  assert.notEqual(brief.attention.kind, "blocker");
});

test("GM mixed execution records do not hide an item that awaits human authorization", () => {
  const brief = buildWorkstreamBrief(workstream({
    executionStatus: { value: "mixed", label: "执行状态不一致", items: [
      { value: "completed" }, { value: "awaiting_authorization" },
    ] },
  }));
  assert.equal(brief.attention.kind, "execution");
  assert.match(brief.attention.title, /等待授权/);
});

test("unconfirmed intentions do not present a proposal as an accepted arrangement", () => {
  for (const value of ["forming", "awaiting_confirmation"]) {
    const brief = buildWorkstreamBrief(workstream({ recognitionStatus: { value } }));
    assert.equal(brief.attention.kind, "confirmation");
    assert.match(brief.attention.text, /不能把提议当作已经确定/);
  }
});

test("reading order is goal, priority attention, logistics, then folded source material", () => {
  const html = workstreamDetailHtml(workstream({
    objective: "先确认改期方案。", owner: "小林", deadline: "周五下班前",
    evidence: [quote()], discussionChanges: [{ evidence: quote() }],
  }));
  const markers = ['class="brief-summary"', 'aria-label="优先关注"', 'class="brief-logistics"', 'data-brief-fold="evidence"', 'data-brief-fold="source"'];
  let previous = -1;
  for (const marker of markers) {
    const index = html.indexOf(marker);
    assert.ok(index > previous, `${marker} appears after previous section`);
    previous = index;
  }
  assert.doesNotMatch(html, /<details\b[^>]*\bopen(?:\s|>|=)/);
  assert.match(html, /建议核对/);
  assert.match(html, /时间沿用原始记录的说法，未换算为今天的日期/);
});

test("technical source and record IDs stay behind collapsed provenance drawers", () => {
  const html = workstreamDetailHtml(workstream({
    objective: "确认改期方案。", owner: "小林",
    evidence: [quote({ id: "message-internal-693" })],
    lifecycle: [{ id: "candidate-internal-704", type: "candidate", status: "confirmed" }],
    statusWarnings: ["canonical_task-internal-815 尚无明确状态。"],
    missingFields: ["missing_internal_field_926"],
  }));
  const firstReadText = withoutClosedDetails(html).replace(/<[^>]+>/g, "");
  assert.doesNotMatch(firstReadText, /workstream-internal|task-internal|message-internal|candidate-internal|missing_internal_field/);
  assert.doesNotMatch(firstReadText, /task\.status|sourceRecordKind|recordRef|三维状态/);
  assert.match(html, /message-internal-693/);
  assert.match(html, /candidate-internal-704/);
});

test("all user-facing record fields and evidence attributes are HTML-escaped", () => {
  const attack = '<script>alert("x")</script><img src=x onerror="alert(1)">';
  const badQuote = quote({
    id: '\" autofocus onfocus="alert(1)', text: attack, author: attack,
    timestamp: attack, source: attack,
  });
  const html = workstreamDetailHtml(workstream({
    objective: attack, owner: attack, deadline: attack, blockingReason: attack,
    progressStatus: { value: "blocked", label: attack, source: attack },
    deliverable: attack, scope: [attack], risks: [attack], dependencies: [attack],
    constraints: [attack], acceptanceCriteria: [attack], executionSteps: [attack],
    evidence: [badQuote], latestDiscussion: badQuote,
    latestDiscussionMessageId: badQuote.id,
    discussionChanges: [{ evidence: badQuote }],
    lifecycle: [{ id: attack, status: attack, type: attack }],
    statusWarnings: [attack],
  }, { label: attack }));
  assert.doesNotMatch(html, /<script\b|<img\b|<svg\b|<iframe\b/);
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /&quot;/);
  assert.doesNotMatch(html, /data-brief-evidence="" autofocus/);
  assert.doesNotMatch(html, /data-evidence-id="" autofocus/);
});

test("execution steps stay recorded arrangements rather than newly assigned actions", () => {
  const html = workstreamDetailHtml(workstream({
    objective: "确认新档期。", executionSteps: ["联系场地方核对余位。"],
  }));
  assert.match(html, /记录中的执行安排/);
  assert.match(html, /安排不等于已执行，也不代表这些步骤当前仍未完成/);
  assert.match(html, /没有新增任务或派发 GM 动作/);
  assert.match(html, /“建议核对”只是阅读建议，尚未被指派或执行/);
});

test("CRM UAT: saved dependency replaces the placeholder without claiming a confirmed reason", () => {
  const latest = quote({ id: "crm_035", text: "UAT 现在还是卡住的，116 条用例已过，只剩合同审批后税率回写这个 P0，补丁明晚出，外贸区随后复验。" });
  const dependency = "等待税率回写补丁（明晚出），外贸区随后复验；该P0仍是UAT放行卡点";
  const node = workstream({ progressStatus: { value: "blocked", label: "受阻" }, blockingReason: null,
    objective: "清零 P0/P1 缺陷。", dependencies: [dependency], risks: ["早期报价税率风险。"],
    latestDiscussion: latest, latestDiscussionMessageId: latest.id, evidence: [latest] });
  const before = structuredClone(node);
  const brief = buildWorkstreamBrief(node);
  const card = buildWorkstreamCardContent(node);
  assert.equal(brief.attention.text, dependency);
  assert.equal(brief.attention.source, "dependency");
  assert.equal(brief.attention.tone, "warning");
  assert.deepEqual(brief.attention.evidenceIds, [], "latest task message cannot back every legacy dependency");
  assert.match(brief.attention.note, /尚未逐项核实/);
  assert.equal(card.summary, latest.text);
  assert.equal(card.attention, `依赖记录｜${dependency}`);
  const visible = withoutClosedDetails(workstreamDetailHtml(node));
  assert.doesNotMatch(visible, /具体原因待确认|没有可直接说明业务卡点/);
  assert.ok(visible.indexOf(latest.text) < visible.indexOf(dependency));
  assert.ok(visible.indexOf(dependency) < visible.indexOf("清零 P0/P1 缺陷。"));
  assert.deepEqual(node, before, "reading does not patch the accepted business state");
});

test("CRM release gate: preserves work that can continue instead of calling the entire task stopped", () => {
  const dependency = "切换计划照常准备，但最终go/no-go必须等税率回写缺陷验收通过（外贸区重跑）";
  const node = workstream({ progressStatus: { value: "blocked" }, dependencies: [dependency] });
  const card = buildWorkstreamCardContent(node);
  assert.equal(card.attention, `依赖记录｜${dependency}`);
  assert.doesNotMatch(card.attention, /整体停滞|全部停止|已确认原因/);
  assert.equal(node.data.progressStatus.value, "blocked");
});

test("missing reason with only a recent quote stays attributed, without duplicating the quote", () => {
  const latest = quote({ text: "补丁已经合并，复验结果下午再发。" });
  const node = workstream({ objective: "清零所有测试缺陷。", progressStatus: { value: "blocked" }, latestDiscussion: latest,
    latestDiscussionMessageId: latest.id, evidence: [latest] });
  const brief = buildWorkstreamBrief(node);
  assert.equal(brief.attention.source, "message");
  assert.equal(brief.attention.text, latest.text);
  assert.deepEqual(brief.attention.evidenceIds, [latest.id]);
  assert.equal(buildWorkstreamCardContent(node).attention, "");
  assert.equal(buildWorkstreamCardContent(node).summary, latest.text, "the old objective never displaces a current quote");
  const visible = withoutClosedDetails(workstreamDetailHtml(node));
  assert.equal(visible.split(latest.text).length - 1, 1);
  assert.match(visible, /不等同于已经确认的阻塞原因/);
});

test("explicit current quote is first even when a stale accepted goal or scope exists", () => {
  const latest = quote({ text: "安全这边已经做完了，SSO 和渗透复测全部通过。" });
  const node = workstream({ objective: "完成安全验证。", scope: ["助理越权尚待修复。"],
    latestDiscussion: latest, latestDiscussionMessageId: latest.id, evidence: [latest] });
  const brief = buildWorkstreamBrief(node);
  const card = buildWorkstreamCardContent(node);
  assert.equal(brief.summary.text, "完成安全验证。", "accepted target contract remains available");
  assert.equal(brief.current.source, "message");
  assert.equal(card.summary, latest.text);
  assert.equal(card.summaryLabel, "最近关联原话");
  assert.equal(card.attention, "", "do not occupy the card with a generic unknown-state warning");
  assert.equal(brief.attention.kind, "unknown", "quote does not classify completion");
  const visible = withoutClosedDetails(workstreamDetailHtml(node));
  assert.ok(visible.indexOf(latest.text) < visible.indexOf("完成安全验证。"));
  assert.doesNotMatch(visible, /尚不能确认实际推进到哪一步/);
  assert.doesNotMatch(visible, /助理越权尚待修复/);
  assert.match(workstreamDetailHtml(node), /讨论背景与历史要点/);
});

test("exact latest message missing does not pick another message for the current surface", () => {
  const node = workstream({ objective: "完成安全验证。", latestDiscussionMessageId: "removed",
    latestDiscussion: null, evidence: [quote({ text: "旧消息，不是最近状态。" })] });
  assert.equal(buildWorkstreamBrief(node).current, null);
  assert.equal(buildWorkstreamCardContent(node).summary, "完成安全验证。");
});

test("resolved field facts override stale legacy dependency text, including duplicate active facts", () => {
  for (const status of ["resolved", "withdrawn", "superseded", "RESOLVED"]) {
    const node = workstream({ progressStatus: { value: "blocked" }, dependencies: ["旧容量问题。"],
      conditionFacts: { dependencies: [{ text: "旧容量问题。", status: "active" }, { text: "旧容量问题。", status }] } });
    const brief = buildWorkstreamBrief(node);
    assert.deepEqual(brief.dependencies, []);
    assert.match(brief.attention.title, /具体原因待确认/);
    assert.doesNotMatch(buildWorkstreamCardContent(node).attention, /旧容量/);
  }
});

test("exact current condition anchor is preferred and only its own evidence is cited", () => {
  const latest = quote({ id: "latest" });
  const node = workstream({ progressStatus: { value: "blocked" }, latestDiscussion: latest,
    latestDiscussionMessageId: latest.id, evidence: [latest],
    conditionFacts: { dependencies: [
      { text: "其他长期依赖。", status: "active", evidenceMessageIds: ["old"] },
      { text: "等税率补丁后的复验。", status: "active", evidenceMessageIds: ["latest"], sourceMessageId: "latest" },
    ] } });
  const brief = buildWorkstreamBrief(node);
  assert.equal(brief.attention.text, "等税率补丁后的复验。");
  assert.deepEqual(brief.attention.evidenceIds, ["latest"]);
  const visible = withoutClosedDetails(workstreamDetailHtml(node));
  assert.match(visible, /data-brief-evidence="latest"/);
  assert.doesNotMatch(visible, /data-brief-evidence="old"/);
});

test("plain conditions and concrete reasons reach the real card with visible qualification", () => {
  assert.equal(buildWorkstreamCardContent(workstream({ risks: ["可能赶不上审批。"] })).attention, "风险记录｜可能赶不上审批。");
  assert.equal(buildWorkstreamCardContent(workstream({ dependencies: ["等合同盖章。"] })).attention, "依赖记录｜等合同盖章。");
  assert.equal(buildWorkstreamCardContent(workstream({ progressStatus: { value: "blocked" },
    blockingReason: "缺盖章授权书。" })).attention, "记录原因｜缺盖章授权书。");
});

test("new field provenance text and source attributes remain escaped in the detail", () => {
  const attack = '\"><img src=x onerror=alert(1)>';
  const node = workstream({ progressStatus: { value: "blocked" },
    conditionFacts: { dependencies: [{ text: attack, status: "active", evidenceMessageIds: [attack] }] },
    evidence: [quote({ id: attack, author: attack, text: attack })] });
  const html = workstreamDetailHtml(node);
  assert.doesNotMatch(html, /<img\b|data-brief-evidence=""/);
  assert.match(html, /&lt;img/);
});

function businessWorkstream(business = {}, data = {}) {
  const first = quote({ id: "business-1", text: "准备和演练都过了，最终放行还等 UAT。", timestamp: "2026-09-10T10:00:00+08:00" });
  const second = quote({ id: "business-2", text: "小周明天下午跟外贸复验。", timestamp: "2026-09-10T10:05:00+08:00" });
  return workstream({ objective: "完成 CRM 切换准备。", progressStatus: { value: "running", label: "进行中" },
    latestDiscussion: second, latestDiscussionMessageId: second.id, evidence: [first, second],
    businessState: { status: "accepted", observedAt: second.timestamp,
      currentSummary: { text: "切换准备就绪，最终放行等待 UAT。", evidenceMessageIds: [first.id], observedAt: first.timestamp },
      nextStep: { text: "安排外贸区复验。", owner: "小周", deadline: "明天下午", evidenceMessageIds: [second.id], observedAt: second.timestamp },
      gates: [{ id: "uat-gate", status: "active", scope: "stage", stage: "最终上线决策", reason: "UAT 尚未签字放行。",
        waitingFor: "外贸区复验结果", releaseCondition: "税率回写缺陷通过验收。", evidenceMessageIds: [first.id], observedAt: first.timestamp }],
      ...business }, ...data });
}

test("accepted evidence-backed current summary replaces a single quote on the real card", () => {
  const node = businessWorkstream();
  const original = structuredClone(node);
  const brief = buildWorkstreamBrief(node);
  const card = buildWorkstreamCardContent(node);
  assert.equal(brief.summary.text, "完成 CRM 切换准备。", "target contract is not changed");
  assert.equal(brief.current.source, "business_state.current_summary");
  assert.equal(card.summary, "切换准备就绪，最终放行等待 UAT。");
  assert.equal(card.summaryLabel, "当前结论 · 已接受简报");
  assert.deepEqual(brief.current.evidenceIds, ["business-1"]);
  assert.deepEqual(node, original);
});

test("a stage gate never claims that the whole running workstream has stopped", () => {
  const node = businessWorkstream();
  const brief = buildWorkstreamBrief(node);
  assert.equal(brief.attention.kind, "gate");
  assert.equal(brief.attention.title, "阶段放行条件");
  assert.equal(brief.attention.tone, "warning");
  assert.equal(brief.attention.stage, "最终上线决策");
  assert.equal(brief.attention.scope, "stage");
  assert.equal(brief.attention.gateId, "uat-gate");
  assert.equal(brief.attention.releaseCondition, "税率回写缺陷通过验收。");
  assert.equal(node.data.progressStatus.value, "running");
  assert.match(buildWorkstreamCardContent(node).attention, /^阶段待放行｜/);
  assert.match(workstreamDetailHtml(node), /不据此判断整项工作停止/);
});

test("workstream gates preserve explicit impact scope and cannot classify progress", () => {
  const node = businessWorkstream({ gates: [{ status: "active", scope: "workstream", reason: "缺少生产发布权限。", evidenceMessageIds: ["business-1"] }] },
    { progressStatus: { value: "unknown", label: "进展待明确" } });
  const brief = buildWorkstreamBrief(node);
  assert.equal(brief.attention.title, "已记录的推进条件");
  assert.equal(brief.attention.tone, "warning");
  assert.equal(node.data.progressStatus.value, "unknown");
});

test("four-question detail puts supported next step before background and cites its own message", () => {
  const html = workstreamDetailHtml(businessWorkstream());
  const visible = withoutClosedDetails(html);
  for (const text of ["现在怎么样？", "推进要满足什么？", "下一步做什么？", "负责人", "约定时间"]) assert.ok(visible.includes(text), text);
  assert.ok(visible.indexOf("UAT 尚未签字放行。") < visible.indexOf("安排外贸区复验。"));
  assert.ok(visible.indexOf("安排外贸区复验。") < visible.indexOf("完成 CRM 切换准备。"));
  assert.match(visible, /记录依据时点/);
  assert.match(visible, /data-brief-evidence="business-1"/);
  const nextSection = visible.match(/<section class="brief-next-step"[\s\S]*?<\/section>/)?.[0];
  assert.match(nextSection, /data-brief-evidence="business-2"/);
  assert.doesNotMatch(nextSection, /data-brief-evidence="business-1"/);
  assert.match(nextSection, /跟进 · 小周/);
  assert.match(nextSection, /本页没有新建或执行任务/);
});

test("draft business summaries and missing references fall back without guessing from text", () => {
  for (const business of [
    { status: "draft" },
    { currentSummary: { text: "都完成了。", evidenceMessageIds: [] } },
    { currentSummary: { text: "都完成了。", evidenceMessageIds: ["missing-message"] } },
    { currentSummary: { text: "都完成了。", evidenceMessageIds: ["business-1"], evidenceAvailable: false } },
    { currentSummary: { text: "都完成了。", evidenceMessageIds: ["business-1", "removed"] } },
  ]) {
    const node = businessWorkstream(business);
    assert.equal(buildWorkstreamBrief(node).current.source, "message");
    assert.equal(buildWorkstreamCardContent(node).summary, node.data.latestDiscussion.text);
    assert.equal(node.data.progressStatus.value, "running");
  }
});

test("unsupported current/next/gate fields do not borrow evidence from another field", () => {
  const brief = buildWorkstreamBrief(businessWorkstream({
    currentSummary: { text: "不能展示的简报。", evidenceMessageIds: [] },
    nextStep: { text: "不能展示的下一步。", evidenceMessageIds: ["removed"] },
    gates: [{ status: "active", scope: "stage", reason: "不能展示的卡点。", evidenceMessageIds: [] }],
  }));
  assert.equal(brief.next, null);
  assert.deepEqual(brief.gates, []);
  assert.doesNotMatch(brief.current.text, /不能展示/);
  assert.ok(brief.conflicts.some((item) => item.text.includes("缺少可核验")));
});

test("unknown next-step owner and date are not filled from workstream or message author", () => {
  const brief = buildWorkstreamBrief(businessWorkstream({ nextStep: { text: "进行复验。", evidenceMessageIds: ["business-2"] } },
    { owner: "轨迹负责人", deadline: "月底" }));
  assert.equal(brief.next.owner, "");
  assert.equal(brief.next.deadline, "");
  assert.equal(brief.next.observedAt, "", "whole-state update time is not a field timestamp");
});

test("an accepted resolved gate does not revive an old legacy condition on the card", () => {
  const node = businessWorkstream({ gates: [{ id: "old-gate", status: "resolved", scope: "stage", reason: "原容量不足。", evidenceMessageIds: ["business-1"] }] },
    { dependencies: ["旧容量问题尚待处理。"], risks: ["早期演练风险。"] });
  const brief = buildWorkstreamBrief(node);
  const card = buildWorkstreamCardContent(node);
  assert.equal(brief.attention.source, "business_gate_resolved");
  assert.match(card.attention, /解除/);
  assert.doesNotMatch(card.attention, /旧容量|早期演练/);
  assert.deepEqual(brief.dependencies, ["旧容量问题尚待处理。"], "legacy provenance is retained");
  assert.doesNotMatch(withoutClosedDetails(workstreamDetailHtml(node)), /旧容量问题尚待处理|早期演练风险/);
});

test("an unsupported active gate prevents declaring all recorded conditions resolved", () => {
  const brief = buildWorkstreamBrief(businessWorkstream({ gates: [
    { status: "resolved", scope: "stage", evidenceMessageIds: ["business-1"] },
    { status: "active", scope: "stage", reason: "新问题。", evidenceMessageIds: ["removed"] },
  ] }, { dependencies: ["旧记录仍待核对。"] }));
  assert.notEqual(brief.attention.source, "business_gate_resolved");
  assert.ok(brief.conflicts.length);
});

test("terminal status and conflicting active gates cannot be concealed by a fresh-looking summary", () => {
  const node = businessWorkstream({}, { progressStatus: { value: "cancelled", label: "已取消" } });
  const brief = buildWorkstreamBrief(node);
  assert.equal(brief.attention.kind, "closed");
  assert.equal(brief.next, null);
  assert.equal(brief.current.source, "message", "an attributed quote does not overrule the terminal state");
  assert.deepEqual(brief.gates, []);
  const visible = withoutClosedDetails(workstreamDetailHtml(node));
  assert.match(visible, /已取消/);
  assert.match(visible, /业务状态已结束，但结构化记录中仍有未解除/);
  assert.doesNotMatch(visible, /当前结论 · 已接受简报/);
});

test("newer discussion gets a qualified recency note, not a guessed conflict", () => {
  const node = businessWorkstream({ hasNewerDiscussion: true });
  const brief = buildWorkstreamBrief(node);
  assert.deepEqual(brief.conflicts, []);
  assert.equal(brief.current.observedAt, "2026-09-10T10:00:00+08:00");
  assert.match(workstreamDetailHtml(node), /此简报之后还有新发言，建议核对；不据此判定简报已失效/);
});

test("legacy arrangements are visibly weaker than an accepted next step", () => {
  const node = workstream({ executionSteps: ["老计划步骤一。", "老计划步骤二。", "老计划步骤三。"],
    latestDiscussion: quote(), latestDiscussionMessageId: "msg-example", evidence: [quote()] });
  const brief = buildWorkstreamBrief(node);
  assert.equal(brief.next, null);
  const visible = withoutClosedDetails(workstreamDetailHtml(node));
  assert.match(visible, /下一步做什么？/);
  assert.match(visible, /尚未单独确认/);
  assert.match(visible, /也不代表这些步骤当前仍未完成/);
  assert.doesNotMatch(visible, /老计划步骤三/);
});

test("legacy dependency clues use a muted surface and do not acquire false timestamps", () => {
  const node = workstream({ progressStatus: { value: "blocked" }, dependencies: ["等待场地批准。"],
    latestDiscussion: quote(), latestDiscussionMessageId: "msg-example", evidence: [quote()] });
  assert.equal(buildWorkstreamBrief(node).attention.observedAt, "");
  assert.match(workstreamDetailHtml(node), /class="brief-attention clue"/);
  assert.doesNotMatch(workstreamDetailHtml(node), /记录依据时点/);
});

test("all accepted business fields and conflicts remain escaped, even for very long text", () => {
  const attack = '<img src=x onerror="alert(1)">';
  const long = `${attack}${"长文本".repeat(1500)}`;
  const node = businessWorkstream({
    currentSummary: { text: long, evidenceMessageIds: ["business-1"], observedAt: attack },
    nextStep: { text: attack, owner: attack, deadline: attack, evidenceMessageIds: ["business-2"] },
    gates: [{ status: "active", scope: "stage", stage: attack, reason: attack, waitingFor: attack, releaseCondition: attack, evidenceMessageIds: ["business-1"] }],
    conflicts: [{ text: attack, evidenceMessageIds: ["business-1"] }],
  });
  const html = workstreamDetailHtml(node);
  assert.doesNotMatch(html, /<img\b|<script\b/);
  assert.match(html, /&lt;img/);
  assert.ok(html.includes("长文本".repeat(1500)), "detail does not silently clip the accepted statement");
});

test("empty business states and malformed optional fields are safe and never become content", () => {
  for (const businessState of [null, [], {}, { status: "draft" }, { status: "accepted", currentSummary: [], nextStep: "x", gates: {}, conflicts: {} }]) {
    assert.doesNotThrow(() => workstreamDetailHtml(workstream({ businessState })));
    assert.equal(buildWorkstreamBrief(workstream({ businessState })).current, null);
  }
});

test("explicit not-started progress remains a known neutral state", () => {
  const brief = buildWorkstreamBrief(workstream({ progressStatus: { value: "not_started", label: "尚未开始" } }));
  assert.equal(brief.attention.kind, "progress");
  assert.equal(brief.attention.tone, "neutral");
  assert.match(brief.attention.text, /尚未开始/);
});

test("separate stage gates with equal reason text remain available independently", () => {
  const node = businessWorkstream({ gates: [
    { id: "first", status: "active", scope: "stage", stage: "区域试点", reason: "等待授权。", evidenceMessageIds: ["business-1"] },
    { id: "second", status: "active", scope: "stage", stage: "全量发布", reason: "等待授权。", evidenceMessageIds: ["business-2"] },
  ] });
  const html = workstreamDetailHtml(node);
  assert.match(html, /还有 1 项已记录放行条件/);
  assert.match(html, /区域试点/);
  assert.match(html, /全量发布/);
});
