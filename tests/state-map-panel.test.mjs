import test from "node:test";
import assert from "node:assert/strict";
import { createStateMapPanel } from "../web/state-map-panel.js";
import { FRONTEND_VERSION, PROJECTION_VERSION } from "../web/task-center-state.js";

// Exercise the public panel and its actual event handlers without a browser or
// database. Renderer style restoration has separate G6-shaped regression tests.
class Element {
  constructor() {
    this.dataset = {};
    this.attributes = {};
    this.value = "";
    this.innerHTML = "";
    this.textContent = "";
    this.clientWidth = 1200;
    this.clientHeight = 800;
    const properties = new Map();
    this.style = {
      setProperty: (name, value) => properties.set(name, value),
      getPropertyValue: (name) => properties.get(name) || "",
    };
    this.listeners = new Map();
    const classes = new Set();
    this.classList = {
      add: (...names) => names.forEach((name) => classes.add(name)),
      remove: (...names) => names.forEach((name) => classes.delete(name)),
      contains: (name) => classes.has(name),
      toggle(name, force) {
        const enabled = force ?? !classes.has(name);
        if (enabled) classes.add(name);
        else classes.delete(name);
        return enabled;
      },
    };
  }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  replaceChildren() { this.innerHTML = ""; }
  setAttribute(name, value) { this.attributes[name] = value; }
  getBoundingClientRect() { return { left: 0, top: 0, width: this.clientWidth, height: this.clientHeight }; }
  addEventListener(name, listener) {
    if (!this.listeners.has(name)) this.listeners.set(name, []);
    this.listeners.get(name).push(listener);
  }
  emit(name, event = {}) {
    return Promise.all((this.listeners.get(name) || []).map((listener) => listener({ target: this, preventDefault() {}, ...event })));
  }
}

const settle = () => new Promise((resolve) => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function snapshot() {
  return {
    schemaVersion: "1.4",
    projectionVersion: PROJECTION_VERSION,
    runtime: { sourceId: "panel-fixture", frontendVersion: FRONTEND_VERSION, projectionVersion: PROJECTION_VERSION },
    rootId: "group",
    nodes: [
      { id: "group", kind: "group", label: "活动筹备", data: {} },
      ...["A", "B"].map((id) => ({
        id, kind: "workstream", label: `轨迹 ${id}`, canonicalStatus: "confirmed",
        data: { topicId: id, owner: `成员 ${id}`, evidenceMessageIds: [`message-${id}`], latestUpdate: `${id} 的最新进展` },
      })),
      ...["A", "B"].map((id) => ({
        id: `message-${id}`, kind: "message", label: `${id} 的原话`,
        data: { messageId: `message-${id}`, author: `成员 ${id}`, text: `${id} 的原话` },
      })),
    ],
    layoutEdges: ["A", "B"].map((id) => ({ id: `contains-${id}`, source: "group", target: id, kind: "contains" })),
    relationEdges: ["A", "B"].map((id) => ({ id: `evidence-${id}`, source: `message-${id}`, target: id, kind: "evidence_for" })),
  };
}

function harness(t, { scope = "all", replay = false } = {}) {
  const elements = new Map();
  const element = (selector) => {
    if (!elements.has(selector)) elements.set(selector, new Element());
    return elements.get(selector);
  };
  let graph, groupKey = "test-group";
  class Graph {
    constructor(options) {
      graph = this;
      this.options = options;
      this.events = new Map();
      this.states = {};
      this.focused = [];
      this.fitCalls = 0;
    }
    on(name, listener) { this.events.set(name, listener); }
    click(id) { this.events.get("node:click")({ target: { id } }); }
    setData() {}
    updateNodeData() {}
    addEdgeData() {}
    async render() {}
    async draw() {}
    async setElementState(states) {
      this.states = structuredClone(states);
      const pending = this.nextStateWait;
      this.nextStateWait = null;
      if (pending) await pending;
    }
    async fitView() { this.fitCalls += 1; }
    getZoom() { return 1; }
    async zoomTo() {}
    async focusElement(id) { this.focused.push(id); }
    resize(width, height) { this.resizeCalls = (this.resizeCalls || 0) + 1; this.lastSize = { width, height }; }
    destroy() {}
  }
  const responses = [];
  const requests = [];
  const toasts = [];
  let location = new URL(`http://127.0.0.1:3030/agent-tasks?view=map&layout=orbit&includeEvidence=true&scope=${scope}${replay ? "&replayFrame=true&replayTurn=2&replayMessageId=message-B&replayRequestId=req-2" : ""}`);
  const parentMessages = [];
  const globals = {
    document: { querySelector: element, body: new Element() },
    window: {
      sessionStorage: (() => { const values = new Map(); return { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) }; })(),
      parent: { postMessage: message => parentMessages.push(message) },
      GMAgentG6: { Graph, NodeEvent: { CLICK: "node:click" } },
      matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
      get location() { return location; },
      history: { replaceState(_state, _title, url) { location = new URL(url); } },
    },
    ResizeObserver: class { observe() {} disconnect() {} },
    requestAnimationFrame: (callback) => callback(),
    fetch: async (url, options) => {
      requests.push({ url, options });
      assert.ok(responses.length, "test must provide a response for every refresh");
      return responses.shift();
    },
  };
  for (const [name, value] of Object.entries(globals)) {
    const original = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
    t.after(() => {
      if (original) Object.defineProperty(globalThis, name, original);
      else delete globalThis[name];
    });
  }
  const panel = createStateMapPanel({
    getGroupKey: () => groupKey,
    getSourceId: () => "panel-fixture",
    showToast: (...args) => toasts.push(args),
  });
  return {
    panel, element, requests, toasts, parentMessages,
    setGroupKey: value => { groupKey = value; },
    get graph() { return graph; },
    queue(payload) {
      responses.push({ status: 200, ok: true, headers: { get: () => '"fixture-etag"' }, json: async () => payload });
    },
    async refresh(status = 200, payload = snapshot()) {
      responses.push({
        status, ok: status === 200, headers: { get: () => '"fixture-etag"' },
        json: async () => payload,
      });
      await panel.refresh();
      assert.deepEqual(toasts, [], "fixture must pass the real runtime and projection guards");
      assert.equal(element("#stateMapSyncStatus").dataset.state, "synced");
    },
    async select(id) { graph.click(id); await settle(); },
    async choose(id) {
      element("#workstreamFocusSelect").value = id;
      await element("#workstreamFocusSelect").emit("change");
      await settle();
    },
    async overview() { await element("#fitGraphBtn").emit("click"); await settle(); },
  };
}

function assertOverview(ui) {
  assert.equal(ui.element("#workstreamFocusSelect").value, "");
  assert.match(ui.element("#stateMapDetail").innerHTML, /选择一条意图轨迹/);
  for (const [id, states] of Object.entries(ui.graph.states)) {
    assert.deepEqual(states, [], `${id} must have neither selection nor dimming in overview`);
  }
}

function assertSelected(ui, id) {
  const other = id === "A" ? "B" : "A";
  assert.equal(ui.element("#workstreamFocusSelect").value, id);
  assert.match(ui.element("#stateMapDetail").innerHTML, new RegExp(`轨迹 ${id}`));
  assert.deepEqual(ui.graph.states[id], ["selected"]);
  assert.deepEqual(ui.graph.states[other], ["dimmed"]);
  assert.deepEqual(ui.graph.states[`message-${id}`], []);
  assert.deepEqual(ui.graph.states[`message-${other}`], ["dimmed"]);
  assert.deepEqual(ui.graph.states[`evidence-${id}`], ["active"]);
  assert.deepEqual(ui.graph.states[`evidence-${other}`], ["dimmed"]);
}

test("opening the panel starts in an unselected overview", async (t) => {
  const ui = harness(t);
  await ui.refresh();
  assertOverview(ui);
  assert.deepEqual(ui.graph.focused, []);
  assert.equal(ui.element("#graphContent").classList.contains("detail-collapsed"), true);
  assert.equal(ui.element("#toggleMapDetailBtn").attributes["aria-expanded"], "false");
});

test("member view distinguishes owner from participant, keeps all nodes and restores local preferences", async t => {
  const ui = harness(t), data = snapshot();
  data.groupKey = "personal-group";
  data.nodes[0].data.readingMembers = [{ id: "alice", label: "小林" }, { id: "bob", label: "小周" }];
  data.nodes[1].data.ownerIdentity = { memberId: "alice" };
  data.nodes[2].data.ownerIdentity = { memberId: "bob" };
  data.nodes[2].data.discussionMemberIds = ["alice"];
  await ui.refresh(200, data);
  ui.element("#readingMember").value = "alice"; await ui.element("#readingMember").emit("change");
  ui.element("#personalView").value = "owned"; await ui.element("#personalView").emit("change");
  assert.equal(ui.element("#personalView").value, "owned");
  assert.match(ui.element("#groupReading").innerHTML, /轨迹 A/);
  assert.doesNotMatch(ui.element("#groupReading").innerHTML, /轨迹 B/);
  assert.deepEqual(ui.graph.states.B, ["dimmed"]);
  assert.equal(ui.requests.length, 1, "view preferences never refetch or write a server");
  await ui.refresh(200, data);
  assert.equal(ui.element("#readingMember").value, "alice");
  assert.deepEqual(ui.graph.states.B, ["dimmed"]);
  ui.panel.reset(); await ui.refresh(200, data);
  assert.equal(ui.element("#personalView").value, "owned", "same source/group restores only explicitly saved preference");
  ui.panel.reset(); ui.setGroupKey("other");
  await ui.refresh(200, { ...data, groupKey: "other" });
  assert.equal(ui.element("#readingMember").value, "");
  assertOverview(ui);
});

test("watch is local and impact selection highlights both endpoints, then clears on normal selection", async t => {
  const ui = harness(t), data = snapshot();
  data.nodes[1].data.dependencyLinks = [{ id: "a-needs-b", targetWorkstreamId: "B", targetLabel: "轨迹 B", status: "active", verified: true, evidenceAvailable: true }];
  data.relationEdges.push({ id: "dep-ab", source: "A", target: "B", kind: "depends_on" });
  data.nodes.push({ id: "C", kind: "workstream", label: "轨迹 C", canonicalStatus: "confirmed", data: {} });
  data.layoutEdges.push({ id: "contains-C", source: "group", target: "C", kind: "contains" });
  data.relationEdges.push({ id: "dep-bc", source: "B", target: "C", kind: "depends_on" });
  await ui.refresh(200, data); await ui.select("A");
  await ui.element("#stateMapDetail").emit("click", { target: { closest: selector => selector === "button[data-watch-workstream]" ? {} : null } });
  assert.match(ui.element("#stateMapDetail").innerHTML, /已关注/);
  await ui.element("#stateMapDetail").emit("click", { target: { closest: selector => selector === "button[data-impact-focus]" ? { dataset: { impactFocus: "a-needs-b" } } : null } });
  await settle();
  assert.deepEqual(ui.graph.states.A, ["selected"]);
  assert.deepEqual(ui.graph.states.B, []);
  assert.deepEqual(ui.graph.states["dep-ab"], ["active"]);
  assert.deepEqual(ui.graph.states.C, ["dimmed"], "impact inspection must not pull in a second hop");
  await ui.select("B");
  assert.deepEqual(ui.graph.states.B, ["selected"]);
  assert.deepEqual(ui.graph.states.C, [], "ordinary card focus restores its existing neighbor context");
  assert.equal(ui.requests.length, 1);
  ui.element("#personalView").value = "watched"; await ui.element("#personalView").emit("change");
  assert.match(ui.element("#groupReading").innerHTML, /轨迹 A/);
  assert.doesNotMatch(ui.element("#groupReading").innerHTML, /轨迹 B/);
});

test("resizing detail preserves selected trajectory, scroll position, content and zoom", async (t) => {
  const ui = harness(t);
  await ui.refresh();
  await ui.select("A");
  const pane = ui.element("#graphContent");
  const detail = ui.element("#stateMapDetail");
  const before = parseFloat(pane.style.getPropertyValue("--map-primary-size"));
  const html = detail.innerHTML;
  const fitCalls = ui.graph.fitCalls;
  const resizeCalls = ui.graph.resizeCalls;
  detail.scrollTop = 240;
  await ui.element("#stateMapSplitter").emit("keydown", { key: "ArrowLeft" });
  await settle();
  assert.ok(parseFloat(pane.style.getPropertyValue("--map-primary-size")) < before, "left arrow enlarges the detail pane");
  assertSelected(ui, "A");
  assert.equal(detail.innerHTML, html);
  assert.equal(detail.scrollTop, 240);
  assert.equal(ui.requests.length, 1, "resizing must not refetch");
  assert.equal(ui.graph.fitCalls, fitCalls, "resizing must not reset viewport zoom");
  assert.ok(ui.graph.resizeCalls > resizeCalls);
});

test("split ratio survives overview, selecting another trajectory, refresh and layout switch", async (t) => {
  const ui = harness(t);
  await ui.refresh();
  await ui.select("A");
  await ui.element("#stateMapSplitter").emit("keydown", { key: "ArrowLeft", shiftKey: true });
  await settle();
  const pane = ui.element("#graphContent");
  const selectedSize = pane.style.getPropertyValue("--map-primary-size");
  await ui.overview();
  await ui.select("B");
  assert.equal(pane.style.getPropertyValue("--map-primary-size"), selectedSize);
  assertSelected(ui, "B");
  await ui.refresh(304);
  assert.equal(pane.style.getPropertyValue("--map-primary-size"), selectedSize);
  ui.element("#graphLayoutSelect").value = "branches";
  await ui.element("#graphLayoutSelect").emit("change");
  await settle();
  assert.equal(pane.style.getPropertyValue("--map-primary-size"), selectedSize);
  assertSelected(ui, "B");
});

test("selecting a card opens its brief and returning to overview gives the canvas its space back", async (t) => {
  const ui = harness(t);
  await ui.refresh();
  await ui.select("A");
  assert.equal(ui.element("#graphContent").classList.contains("detail-collapsed"), false);
  assert.equal(ui.element("#toggleMapDetailBtn").attributes["aria-expanded"], "true");
  assertSelected(ui, "A");
  await ui.overview();
  assertOverview(ui);
  assert.equal(ui.element("#graphContent").classList.contains("detail-collapsed"), true);
});

test("switching cards returns to the beginning, but same-card refresh preserves reading position", async (t) => {
  const ui = harness(t);
  await ui.refresh();
  await ui.select("A");
  ui.element("#stateMapDetail").scrollTop = 480;
  await ui.refresh();
  assert.equal(ui.element("#stateMapDetail").scrollTop, 480);
  await ui.select("B");
  assert.equal(ui.element("#stateMapDetail").scrollTop, 0);
  await ui.element("#toggleMapDetailBtn").emit("click");
  assert.equal(ui.element("#graphContent").classList.contains("detail-collapsed"), true);
  await ui.select("A");
  assert.equal(ui.element("#graphContent").classList.contains("detail-collapsed"), false);
});

test("click A, return to overview, then click B updates selection, evidence and detail", async (t) => {
  const ui = harness(t);
  await ui.refresh();
  await ui.select("A");
  assertSelected(ui, "A");
  await ui.overview();
  assertOverview(ui);
  await ui.select("B");
  assertSelected(ui, "B");
  await ui.overview();
  await ui.select("A");
  assertSelected(ui, "A");
  assert.deepEqual(ui.graph.focused, ["A", "B", "A"]);
});

test("choosing all topics clears selection and detail just like the overview button", async (t) => {
  const ui = harness(t);
  await ui.refresh();
  await ui.choose("A");
  assertSelected(ui, "A");
  await ui.choose("");
  assertOverview(ui);
  await ui.choose("B");
  assertSelected(ui, "B");
});

for (const status of [200, 304]) {
  test(`a ${status} refresh does not resurrect selection after returning to overview`, async (t) => {
    const ui = harness(t);
    await ui.refresh();
    await ui.select("A");
    await ui.overview();
    await ui.refresh(status);
    assertOverview(ui);
    assert.equal(ui.requests.at(-1).options.headers["If-None-Match"], '"fixture-etag"');
    await ui.select("B");
    assertSelected(ui, "B");
    await ui.refresh(status);
    assertSelected(ui, "B");
  });
}

test("a slow overview operation cannot fit the viewport after another trajectory is selected", async (t) => {
  const ui = harness(t);
  await ui.refresh();
  await ui.select("A");
  const pending = deferred();
  ui.graph.nextStateWait = pending.promise;
  const fitCalls = ui.graph.fitCalls;
  const returningToOverview = ui.element("#fitGraphBtn").emit("click");
  await ui.select("B");
  assertSelected(ui, "B");
  pending.resolve();
  await returningToOverview;
  await settle();
  assertSelected(ui, "B");
  assert.equal(ui.graph.fitCalls, fitCalls, "obsolete overview must not move B back to a fitted panorama");
  assert.equal(ui.graph.focused.at(-1), "B");
});

function businessSnapshot(revision = 1) {
  const payload = snapshot();
  const evidence = [{ id: "m-old", text: "历史时点的真实原话", author: "历史发言者", timestamp: "2026-09-10T10:00:00+08:00" }];
  const fact = (text) => ({ text, status: "accepted", lifecycleStatus: "active", evidenceAvailable: true, evidenceMessageIds: ["m-old"] });
  const versions = Array.from({ length: revision }, (_, index) => ({ id: `business-${index + 1}`, revision: index + 1, kind: "event", material: true,
    observedAt: `2026-09-10T1${index}:00:00+08:00`, changes: [], state: { currentSummary: fact(`历史结论版本${index + 1}`), gates: [] }, evidence }));
  payload.nodes.find((item) => item.kind === "group").data.businessChangeIndex = versions.map((version) => ({ workstreamId: "A", eventId: version.id, revision: version.revision }));
  const work = payload.nodes.find((item) => item.id === "A");
  work.data.businessState = { status: "accepted", currentSummary: fact("当前业务结论"), gates: [{ id: "gate", scope: "stage", stage: "上线", status: "active", evidenceAvailable: true, evidenceMessageIds: ["m-old"], reason: "等待验收" }], history: { available: true, versions } };
  work.data.evidence = evidence;
  work.data.owner = "只属于当前的负责人";
  return payload;
}

test("change entry counts accepted events without auto-reading on poll or card selection", async (t) => {
  const ui = harness(t);
  await ui.refresh(200, businessSnapshot(1));
  assert.equal(ui.element("#businessChangesBtn").textContent, "变化 0");
  await ui.refresh(200, businessSnapshot(2));
  assert.equal(ui.element("#businessChangesBtn").textContent, "变化 1");
  await ui.select("A");
  assert.equal(ui.element("#businessChangesBtn").textContent, "变化 1");
  await ui.refresh(304);
  assert.equal(ui.element("#businessChangesBtn").textContent, "变化 1");
  await ui.element("#businessChangesBtn").emit("click");
  await settle();
  assert.equal(ui.element("#businessAttentionSelect").value, "changes");
  assert.match(ui.element("#stateMapDetail").innerHTML, /自上次标为已读后的变化/);
  assert.doesNotMatch(ui.element("#workstreamFocusSelect").innerHTML, /轨迹 B/);
  await ui.element("#markBusinessChangesReadBtn").emit("click");
  await settle();
  assert.equal(ui.element("#businessChangesBtn").textContent, "变化 0");
  assert.match(ui.element("#stateMapDetail").innerHTML, /没有匹配/);
});

test("attention filter loads all scope and does not silently exclude completed business changes", async (t) => {
  const ui = harness(t, { scope: "active" });
  await ui.refresh(200, businessSnapshot(1));
  ui.queue(businessSnapshot(2));
  ui.element("#businessAttentionSelect").value = "changes";
  await ui.element("#businessAttentionSelect").emit("change");
  await settle();
  await settle();
  assert.match(ui.requests.at(-1).url, /scope=all/);
  assert.match(ui.element("#stateMapDetail").innerHTML, /轨迹 A/);
  assert.equal(ui.element("#businessChangesBtn").textContent, "变化 1");
});

test("history selection survives polling but cannot leak to another selected trajectory", async (t) => {
  const ui = harness(t);
  await ui.refresh(200, businessSnapshot(1));
  await ui.select("A");
  await ui.element("#stateMapDetail").emit("change", { target: { matches: () => true, value: "business-1" } });
  assert.match(ui.element("#stateMapDetail").innerHTML, /历史结论版本1/);
  assert.doesNotMatch(ui.element("#stateMapDetail").innerHTML, /只属于当前的负责人/);
  assert.equal(ui.graph.states.A.includes("selected"), true, "historical reading must not mutate canvas selection");
  await ui.refresh(200, businessSnapshot(2));
  assert.match(ui.element("#stateMapDetail").innerHTML, /历史结论版本1/);
  assert.doesNotMatch(ui.element("#stateMapDetail").innerHTML, /当前业务结论/);
  await ui.select("B");
  assert.doesNotMatch(ui.element("#stateMapDetail").innerHTML, /历史结论版本1/);
  await ui.select("A");
  assert.match(ui.element("#stateMapDetail").innerHTML, /当前业务结论/);
});

test("a vanished historical version stays unavailable instead of showing present facts as the past", async (t) => {
  const ui = harness(t);
  await ui.refresh(200, businessSnapshot(1));
  await ui.select("A");
  await ui.element("#stateMapDetail").emit("change", { target: { matches: () => true, value: "business-1" } });
  const latest = businessSnapshot(2);
  latest.nodes.find((item) => item.id === "A").data.businessState.history.versions = [latest.nodes.find((item) => item.id === "A").data.businessState.history.versions[1]];
  await ui.refresh(200, latest);
  assert.match(ui.element("#stateMapDetail").innerHTML, /所选历史版本已不可用/);
  assert.doesNotMatch(ui.element("#stateMapDetail").innerHTML, /当前业务结论|只属于当前的负责人/);
});

test("attention filtering preserves splitter size and allows normal selection after returning to all", async (t) => {
  const ui = harness(t);
  await ui.refresh(200, businessSnapshot(1));
  await ui.select("A");
  await ui.element("#stateMapSplitter").emit("keydown", { key: "ArrowRight" });
  const ratio = ui.element("#graphContent").style.getPropertyValue("--map-detail-size");
  ui.element("#businessAttentionSelect").value = "gates";
  await ui.element("#businessAttentionSelect").emit("change");
  await settle();
  assert.equal(ui.element("#graphContent").style.getPropertyValue("--map-detail-size"), ratio);
  assert.match(ui.element("#workstreamFocusSelect").innerHTML, /轨迹 A/);
  assert.doesNotMatch(ui.element("#workstreamFocusSelect").innerHTML, /轨迹 B/);
  ui.element("#businessAttentionSelect").value = "all";
  await ui.element("#businessAttentionSelect").emit("change");
  await settle();
  await ui.select("B");
  assertSelected(ui, "B");
});

function lazySnapshot(token = "snapshot-1") {
  const payload = businessSnapshot(1);
  payload.stateToken = token;
  payload.nodes.find(item => item.id === "A").data.businessState.history = { available: true, deferred: true, totalVersions: 1, versions: [] };
  return payload;
}
function historyPage(token = "snapshot-1") {
  return { sourceId: "panel-fixture", stateToken: token, workstreamId: "A", nextCursor: null, totalVersions: 1,
    versions: businessSnapshot(1).nodes.find(item => item.id === "A").data.businessState.history.versions };
}
test("opening a deferred track fetches history once and keeps the current brief", async (t) => {
  const ui = harness(t);
  await ui.refresh(200, lazySnapshot());
  assert.equal(ui.requests.length, 1, "overview must not request histories");
  ui.queue(historyPage());
  await ui.select("A");
  assert.match(ui.requests[1].url, /business-history\?.*expectedStateToken=snapshot-1/);
  assert.match(ui.element("#stateMapDetail").innerHTML, /当前业务结论/);
  assert.match(ui.element("#stateMapDetail").innerHTML, /已加载 1 \/ 1/);
  await ui.select("B");
  await ui.select("A");
  assert.equal(ui.requests.length, 2);
  await ui.element("#stateMapDetail").emit("change", { target: { matches: () => true, value: "business-1" } });
  assert.match(ui.element("#stateMapDetail").innerHTML, /历史结论版本1/);
});
test("a late history response cannot replace another track's detail or highlight", async (t) => {
  const ui = harness(t);
  await ui.refresh(200, lazySnapshot());
  let complete;
  ui.queue(new Promise(resolve => { complete = resolve; }));
  await ui.select("A");
  assert.match(ui.element("#stateMapDetail").innerHTML, /正在读取/);
  await ui.select("B");
  complete(historyPage());
  await settle();
  assertSelected(ui, "B");
  assert.doesNotMatch(ui.element("#stateMapDetail").innerHTML, /历史结论版本1/);
});

test("replay renders and highlights this frame's new utterance even if business state is unchanged", async (t) => {
  const ui = harness(t, { replay: true });
  const graph = snapshot();
  graph.groupKey = "test-group";
  graph.stateToken = "frame-2-token";
  graph.replay = { turn: 2, messageId: "message-B", currentMessageNodeId: "message-B", visibleTranscriptCount: 2,
    currentMessageAvailable: true, currentMessageLinked: false, updatedWorkstreamIds: [] };
  Object.assign(graph.nodes.find(n => n.id === "message-B").data, { replayCurrent: true, replayUnlinked: true });
  await ui.refresh(200, graph);
  assert.match(ui.requests[0].url, /replayFrame=true/);
  assert.deepEqual(ui.graph.states["message-B"], ["selected"]);
  assert.deepEqual(ui.graph.states.A, [], "highlighting a timeline utterance must not dim unrelated intents");
  assert.match(ui.element("#stateMapPulseSummary").textContent, /回放第 2 句/);
  assert.match(ui.element("#stateMapPulseSummary").textContent, /本句未形成已接受的状态变化/);
  assert.equal(ui.parentMessages.at(-1).requestId, "req-2");
  assert.equal(ui.parentMessages.at(-1).stateToken, "frame-2-token");
  assert.equal(ui.parentMessages.at(-1).replay.messageId, "message-B");
  assert.equal(ui.parentMessages.at(-1).renderMode, "g6");
});

test("replay frame changes reuse the graph and viewport while validating the exact snapshot", async t => {
  const ui = harness(t, { replay: true });
  const frame = (groupKey, turn, messageId) => ({ ...snapshot(), groupKey, stateToken: `token-${turn}`,
    replay: { turn, messageId, currentMessageNodeId: messageId, visibleTranscriptCount: turn,
      currentMessageAvailable: true, updatedWorkstreamIds: [] } });
  await ui.refresh(200, frame("test-group", 2, "message-B"));
  const graph = ui.graph, fitCalls = graph.fitCalls;
  assert.equal(graph.options.animation, false, "recorded frames do not wait for decorative animation");
  await ui.select("A");
  await ui.element("#stateMapSplitter").emit("keydown", { key: "ArrowRight" });
  const ratio = ui.element("#graphContent").style.getPropertyValue("--map-detail-size");
  ui.setGroupKey("next-group");
  const request = { sourceId: "panel-fixture", groupKey: "next-group", turn: 3, messageId: "message-A", requestId: "3" };
  ui.queue(frame("next-group", 3, "message-A"));
  await ui.panel.setReplayFrame(request);
  assert.equal(ui.graph, graph);
  assert.equal(graph.fitCalls, fitCalls, "switching frames does not reset the user's viewport");
  assert.equal(ui.element("#graphContent").style.getPropertyValue("--map-detail-size"), ratio);
  assert.deepEqual(graph.states["message-A"], ["selected"]);
  assert.deepEqual(graph.states["message-B"], []);
  assert.match(ui.requests.at(-1).url, /groups\/next-group\/state-graph/);
  assert.equal(ui.requests.at(-1).options.headers["If-None-Match"], undefined, "ETags must not cross frames");
  assert.equal(ui.parentMessages.at(-1).requestId, "3");
  const acknowledgements = ui.parentMessages.length;
  ui.queue(frame("next-group", 4, "message-B"));
  await assert.rejects(ui.panel.setReplayFrame({ ...request, requestId: "4" }), /回放时点/);
  assert.equal(ui.parentMessages.length, acknowledgements, "wrong frame must not be acknowledged");
  assert.equal(ui.graph, graph, "keep the canvas on failure");
  ui.queue(frame("next-group", 3, "message-A"));
  await ui.panel.setReplayFrame({ ...request, requestId: "5" });
  assert.equal(ui.parentMessages.at(-1).requestId, "5");
});
