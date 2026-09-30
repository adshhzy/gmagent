import test from "node:test";
import assert from "node:assert/strict";
import { businessHistoryVersions, businessChangeIndex, createBusinessReadTracker, businessReadStorageKey, businessAttentionKinds, filterBusinessPayload, businessFactText, businessChangeLabel } from "../web/business-changes.js";
import { workstreamDetailHtml, businessHistoryHtml } from "../web/state-map-panel.js";
import { buildWorkstreamBrief, buildWorkstreamCardContent } from "../web/workstream-brief.js";

const fact = (text, more = {}) => ({ text, status: "accepted", lifecycleStatus: "active", evidenceAvailable: true, evidenceMessageIds: ["m1"], ...more });
const evidence = [{ id: "m1", text: "报价改为九千元，上一版不作数。", author: "小林", timestamp: "2026-09-10T10:00:00+08:00" }];
const version = (more = {}) => ({ id: "event-1", revision: 1, kind: "event", material: true, observedAt: "2026-09-10T10:00:00+08:00", evidence,
  state: { currentSummary: fact("预算九千元"), progress: fact("", { value: "in_progress" }), nextStep: fact("周五复核报价"), gates: [] },
  changes: [{ field: "summary", operation: "correct", before: fact("预算一万二"), after: fact("预算九千元"), evidenceMessageIds: ["m1"], evidenceAvailable: true }], ...more });
const node = (more = {}) => ({ id: "work-1", kind: "workstream", label: "活动预算", data: {
  owner: "当前负责人，不得出现在历史", objective: "未来目标，不得出现在历史", deadline: "2099-12-01",
  latestDiscussion: { id: "future", text: "未来消息，不得出现在历史" }, latestDiscussionMessageId: "future",
  progressStatus: { value: "completed", label: "已完成" }, evidence: [...evidence, { id: "future", text: "未来证据" }],
  businessState: { status: "accepted", history: { available: true, coverageStart: "2026-09-10T10:00:00+08:00", versions: [version()] } }, ...more,
} });
const entry = (eventId, workstreamId = "w", revision = 1) => ({ workstreamId, eventId, revision });
function storageFixture() {
  const values = new Map();
  return { values, getItem: (key) => values.get(key) || null, setItem: (key, value) => values.set(key, value) };
}

test("first view establishes a source-and-group baseline rather than historical unread", () => {
  const storage = storageFixture();
  const tracker = createBusinessReadTracker(storage);
  const result = tracker.inspect("db-a", "group-a", [entry("e1")]);
  assert.equal(result.firstVisit, true);
  assert.equal(result.unread.length, 0);
  assert.notEqual(businessReadStorageKey("a:b", "c"), businessReadStorageKey("a", "b:c"));
  assert.ok(storage.values.has(businessReadStorageKey("db-a", "group-a")));
});

test("only new stable event IDs become unread; refresh and ordering never acknowledge them", () => {
  const storage = storageFixture();
  const tracker = createBusinessReadTracker(storage);
  tracker.inspect("s", "g", [entry("e1")]);
  const refreshed = tracker.inspect("s", "g", [entry("e1"), entry("e2", "w", 2)]);
  assert.deepEqual(refreshed.unread.map((item) => item.eventId), ["e2"]);
  assert.equal(tracker.inspect("s", "g", [entry("e2", "w", 2), entry("e1")]).unread.length, 1);
  assert.equal(createBusinessReadTracker(storage).inspect("s", "g", [entry("e1"), entry("e2", "w", 2)]).unread.length, 1);
  assert.equal(tracker.inspect("s", "g", [entry("e1"), entry("e2", "w", 2)], { markRead: true }).unread.length, 0);
  assert.equal(tracker.inspect("s", "g", [entry("e2", "w", 2)]).unread.length, 0);
});

test("databases and groups never share seen state, even with equal event IDs", () => {
  const tracker = createBusinessReadTracker(storageFixture());
  tracker.inspect("a", "g", [entry("e1")]);
  assert.equal(tracker.inspect("a", "g", [entry("e2")]).unread.length, 1);
  assert.equal(tracker.inspect("b", "g", [entry("e2")]).unread.length, 0);
  assert.equal(tracker.inspect("a", "h", [entry("e2")]).unread.length, 0);
});

test("explicit acknowledgement in another tab merges monotonically; failed writes remain session-only", () => {
  const storage = storageFixture();
  const first = createBusinessReadTracker(storage);
  const second = createBusinessReadTracker(storage);
  first.inspect("s", "g", [entry("e1")]);
  assert.equal(second.inspect("s", "g", [entry("e1"), entry("e2")]).unread.length, 1);
  first.inspect("s", "g", [entry("e1"), entry("e2")], { markRead: true });
  assert.equal(second.inspect("s", "g", [entry("e1"), entry("e2")]).unread.length, 0);
  const quota = createBusinessReadTracker({ getItem: () => null, setItem() { throw new Error("quota"); } });
  assert.equal(quota.inspect("s", "g", [entry("e1")]).persisted, false);
  assert.equal(quota.inspect("s", "g", [entry("e1"), entry("e2")]).persisted, false);
});

test("denied or corrupt localStorage falls back safely without losing session acknowledgements", () => {
  for (const storage of [undefined, { getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); } }, { getItem: () => "{bad", setItem() {} }]) {
    const tracker = createBusinessReadTracker(storage);
    assert.equal(tracker.inspect("s", "g", [entry("e1")]).unread.length, 0);
    assert.equal(tracker.inspect("s", "g", [entry("e1"), entry("e2")]).unread.length, 1);
    tracker.inspect("s", "g", [entry("e1"), entry("e2")], { markRead: true });
    assert.equal(tracker.inspect("s", "g", [entry("e1"), entry("e2")]).unread.length, 0);
  }
});

test("full-group change index survives scope and node budgets; baseline and non-material updates are excluded", () => {
  const payload = { nodes: [{ kind: "group", data: { businessChangeIndex: { entries: [entry("old", "closed"), entry("new", "other"), entry("new", "other"), { eventId: "bad" }] } } }, node()] };
  assert.deepEqual(businessChangeIndex(payload), [entry("old", "closed"), entry("new", "other")]);
  const fallback = node({ businessState: { history: { versions: [version(), version({ id: "baseline", kind: "legacy_baseline" }), version({ id: "evidence-only", material: false })] } } });
  assert.deepEqual(businessChangeIndex({ nodes: [fallback] }).map((item) => item.eventId), ["event-1"]);
});

test("history order uses revisions, never message timestamp guesses or raw conversation history", () => {
  const record = node({ businessState: { history: { versions: [version({ revision: 1, observedAt: "2099-01-01" }), version({ id: "e2", revision: 2, observedAt: "2020-01-01" }), version({ id: "draft", kind: "draft", revision: 3 }), version({ id: "invalid", revision: -1 })] } } });
  assert.deepEqual(businessHistoryVersions(record).map((item) => item.id), ["e2", "event-1"]);
});

test("history is an isolated business snapshot and cannot borrow current owner goal progress or later evidence", () => {
  const html = businessHistoryHtml(node(), "event-1");
  assert.match(html, /业务简报历史/);
  assert.match(html, /左侧画布仍为当前状态/);
  assert.match(html, /预算九千元/);
  assert.match(html, /当时的工作进展 · 推进中/);
  assert.doesNotMatch(html, /当前负责人，不得|未来目标，不得|未来消息，不得|未来证据|2099/);
  assert.match(html, /data-brief-evidence="m1"/);
});

test("missing and legacy history have honest empty states instead of fabricated rewind", () => {
  const noHistory = node({ businessState: { status: "accepted" } });
  assert.match(workstreamDetailHtml(noHistory), /业务简报历史尚未记录/);
  const unavailable = businessHistoryHtml(node(), "no-longer-present");
  assert.match(unavailable, /所选历史版本已不可用/);
  assert.doesNotMatch(unavailable, /未来证据|预算九千元/);
  const baseline = node({ businessState: { history: { versions: [version({ kind: "legacy_baseline", changes: [] })] } } });
  assert.match(businessHistoryHtml(baseline, "event-1"), /没有可核验的前后变更记录/);
});

test("history does not display unsupported facts by laundering current or unrelated version evidence", () => {
  const historical = version({ state: { currentSummary: fact("不允许展示的结论", { evidenceMessageIds: ["future"] }), nextStep: fact("不允许展示的安排", { evidenceAvailable: false }), gates: [] }, changes: [] });
  const html = businessHistoryHtml(node({ businessState: { history: { versions: [historical] } } }), "event-1");
  assert.doesNotMatch(html, /不允许展示/);
  assert.match(html, /未保存可核验的业务结论/);
});

test("summary withdrawal cannot revive the earlier latest quote, including terminal conflicts", () => {
  const record = node({ businessState: { status: "accepted", currentSummary: null, factLifecycle: {
    summary: fact("", { lifecycleStatus: "withdrawn", evidenceAvailable: false, evidenceMessageIds: ["withdrawn-old"], lifecycleEvidenceAvailable: true, lifecycleEvidenceMessageIds: ["m1"] }),
  }, conflicts: [{ text: "另有记录待核对" }] } });
  const brief = buildWorkstreamBrief(record);
  assert.equal(brief.current.source, "business_state.summary_withdrawn");
  assert.match(buildWorkstreamCardContent(record).summary, /已撤回/);
  assert.doesNotMatch(buildWorkstreamCardContent(record).summary, /未来消息/);
});

test("completed cancelled and withdrawn next steps do not fall back to old execution arrangements", () => {
  for (const lifecycleStatus of ["completed", "cancelled", "withdrawn", "superseded"]) {
    const record = node({ executionSteps: ["已失效的旧执行安排"], businessState: { status: "accepted", nextStep: null, factLifecycle: { nextStep: fact("", { lifecycleStatus }) } } });
    const brief = buildWorkstreamBrief(record);
    assert.equal(brief.next, null);
    const html = workstreamDetailHtml(record);
    const withoutRaw = html.split('<details class="raw-json">')[0];
    assert.doesNotMatch(withoutRaw, /已失效的旧执行安排/);
    assert.match(withoutRaw, /不再作为当前待办/);
  }
});

test("unsupported lifecycle operations do not silently assert withdrawal or completion", () => {
  const record = node({ businessState: { status: "accepted", factLifecycle: { summary: fact("", { lifecycleStatus: "withdrawn", evidenceAvailable: false }) } } });
  assert.notEqual(buildWorkstreamBrief(record).current?.source, "business_state.summary_withdrawn");
});

test("attention categories keep gates separate from inferred whole-work block and include changed closed tracks", () => {
  const record = node({ businessState: { status: "accepted", gates: [{ status: "active", scope: "stage", evidenceAvailable: true }], conflicts: [] } });
  assert.deepEqual(businessAttentionKinds(record, new Set([record.id])), ["changes", "gates"]);
  assert.equal(record.data.progressStatus.value, "completed");
  record.data.businessState.gates[0].evidenceAvailable = false;
  assert.deepEqual(businessAttentionKinds(record), ["confirmation"]);
  record.data.businessState.conflicts = [{ text: "记录冲突" }];
  assert.deepEqual(businessAttentionKinds(record), ["conflicts", "confirmation"]);
});

test("accepted summary and progress withdrawals with their own readable operation evidence enter confirmation", () => {
  for (const field of ["summary", "progress"]) {
    const record = node({ progressStatus: { value: "in_progress" }, businessState: { status: "accepted", factLifecycle: {
      [field]: fact("", { lifecycleStatus: "withdrawn", evidenceAvailable: false, evidenceMessageIds: ["missing-old", "m1"],
        lifecycleEvidenceAvailable: true, lifecycleEvidenceMessageIds: ["m1"] }),
    } } });
    assert.deepEqual(businessAttentionKinds(record), ["confirmation"]);
    assert.equal(record.data.progressStatus.value, "in_progress", "attention is not a replacement progress inference");
  }
});

test("draft or unsupported withdrawal markers do not create confirmation from a cancelled-looking value", () => {
  const valid = fact("", { lifecycleStatus: "withdrawn", lifecycleEvidenceAvailable: true, lifecycleEvidenceMessageIds: ["m1"] });
  for (const invalid of [
    { ...valid, status: "draft" }, { ...valid, lifecycleEvidenceAvailable: false },
    { ...valid, lifecycleEvidenceMessageIds: [] }, { ...valid, lifecycleEvidenceMessageIds: ["missing"] },
    { ...valid, lifecycleEvidenceMessageIds: ["m1", "missing"] }, { ...valid, lifecycleEvidenceMessageIds: "m1" },
  ]) {
    const record = node({ progressStatus: { value: "in_progress" }, businessState: { status: "accepted", factLifecycle: { summary: invalid } } });
    assert.deepEqual(businessAttentionKinds(record), []);
  }
  const draft = node({ progressStatus: { value: "in_progress" }, businessState: { status: "draft", factLifecycle: { summary: valid } } });
  assert.deepEqual(businessAttentionKinds(draft), []);
});

test("active business facts with explicitly unavailable evidence enter confirmation, not unknown missing flags", () => {
  for (const field of ["currentSummary", "progress", "nextStep"]) {
    const state = { status: "accepted", [field]: fact("不可核验的当前值", { evidenceAvailable: false }) };
    const record = node({ progressStatus: { value: "in_progress" }, businessState: state });
    assert.deepEqual(businessAttentionKinds(record), ["confirmation"]);
    state[field].evidenceAvailable = undefined;
    assert.deepEqual(businessAttentionKinds(record), []);
    state[field].evidenceAvailable = false;
    state.status = "draft";
    assert.deepEqual(businessAttentionKinds(record), []);
  }
});

test("next-step terminal lifecycles and inactive gates are not automatically requests for confirmation", () => {
  for (const status of ["completed", "cancelled", "withdrawn", "superseded"]) {
    const record = node({ progressStatus: { value: "in_progress" }, businessState: { status: "accepted", nextStep: null,
      factLifecycle: { nextStep: fact("", { lifecycleStatus: status, evidenceAvailable: false, lifecycleEvidenceAvailable: true, lifecycleEvidenceMessageIds: ["m1"] }) },
      gates: [{ status: status === "completed" ? "resolved" : status, evidenceAvailable: false }],
    } });
    assert.deepEqual(businessAttentionKinds(record), []);
  }
});

test("focus filtering retains only matching tracks and their linked evidence without mutating payload", () => {
  const graph = { nodes: [{ id: "root", kind: "group" }, { ...node(), id: "A" }, { ...node(), id: "B" }, { id: "mA", kind: "message" }, { id: "mB", kind: "message" }],
    layoutEdges: [{ id: "a", source: "root", target: "A" }, { id: "b", source: "root", target: "B" }],
    relationEdges: [{ id: "ea", source: "mA", target: "A", kind: "evidence_for" }, { id: "eb", source: "mB", target: "B", kind: "evidence_for" }, { id: "dependency", source: "A", target: "B", kind: "depends_on" }] };
  const before = structuredClone(graph);
  const filtered = filterBusinessPayload(graph, "changes", new Set(["A"]));
  assert.deepEqual(filtered.nodes.map((item) => item.id), ["root", "A", "mA"]);
  assert.deepEqual(filtered.relationEdges.map((item) => item.id), ["ea"]);
  assert.deepEqual(graph, before);
  assert.deepEqual(filterBusinessPayload(graph, "changes").nodes.map((item) => item.id), ["root"]);
});

test("all history controls and before-after content escape HTML and never execute event text", () => {
  const attack = '<img src=x onerror="alert(1)">';
  const v = version({ id: attack, actor: { name: attack }, state: { currentSummary: fact(attack), gates: [] }, changes: [{ field: "summary", operation: "correct", before: fact(attack), after: fact(attack), reason: attack }] });
  const html = businessHistoryHtml(node({ businessState: { history: { versions: [v] } } }), attack);
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img/);
  assert.equal(businessChangeLabel({ field: "next_step", operation: "cancel" }), "下一步 · 取消");
  assert.equal(businessFactText(fact("旧值不可泄漏", { evidenceAvailable: false })), "原值依据不可用");
  assert.equal(businessFactText({ status: "active", evidenceAvailable: true, stage: "上线", reason: "复验未完成", releaseCondition: "复验通过", waitingFor: "验收组" }),
    "阶段：上线；原因：复验未完成；放行条件：复验通过；等待：验收组");
  assert.equal(businessFactText({ status: "withdrawn", evidenceAvailable: true, stage: "不得泄露", reason: "不得泄露" }), "已撤回");
});

test("historical cancelled and withdrawn gates never become waiting gates or revive unavailable reasons", () => {
  for (const status of ["cancelled", "withdrawn", "resolved"]) {
    const gate = { id: "gate", status, scope: "stage", stage: "", reason: "", evidenceAvailable: false, evidenceMessageIds: ["missing-old", "m1"], lifecycleEvidenceAvailable: true, lifecycleEvidenceMessageIds: ["m1"] };
    const v = version({ state: { gates: [gate] }, changes: [] });
    const html = businessHistoryHtml(node({ businessState: { history: { versions: [v] } } }), "event-1");
    assert.doesNotMatch(html, /等待放行/);
    assert.match(html, new RegExp(({ cancelled: "已取消", withdrawn: "已撤回", resolved: "已解除" })[status]));
    assert.match(html, /原值依据不可用/);
  }
});

test("cancelled and withdrawn current gates cannot revive stale dependencies as active blockers", () => {
  for (const status of ["cancelled", "withdrawn"]) {
    const record = node({ progressStatus: { value: "in_progress" }, dependencies: ["已废弃的旧放行条件"], businessState: { status: "accepted", gates: [
      { id: "gate", status, scope: "stage", evidenceAvailable: false, evidenceMessageIds: ["missing-old", "m1"], lifecycleEvidenceAvailable: true, lifecycleEvidenceMessageIds: ["m1"] },
    ] } });
    const brief = buildWorkstreamBrief(record);
    assert.equal(brief.attention.title, "原有放行条件已结束");
    assert.doesNotMatch(brief.attention.text, /已废弃的旧放行条件/);
  }
});
