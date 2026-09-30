import test from "node:test";
import assert from "node:assert/strict";
import { StateMapRenderer, evidenceChronologyHtml } from "../web/state-map-panel.js";
import { buildEvidenceChronology } from "../web/workstream-layout.js";

function fixture() {
  const messages = [
    ["a-later-id", "2026-08-04T09:00:00+08:00"],
    ["shared", "2026-08-04T09:30:00+08:00"],
    ["a-earlier-id", "2026-08-05T10:00:00+08:00"],
    ["b-first", "2026-08-04T10:00:00+08:00"],
    ["b-last", "2026-08-06T12:00:00+08:00"],
  ].map(([id, timestamp]) => ({ id, kind: "message", label: "原话", recordRef: { type: "message", id }, data: { timestamp, author: "林晨", text: "我再确认一下。" } }));
  const workstreams = [
    { id: "work-a", kind: "workstream", label: "场地筹备", data: { evidenceMessageIds: ["a-later-id", "shared", "a-earlier-id"] } },
    { id: "work-b", kind: "workstream", label: "直播准备", data: { evidenceMessageIds: ["b-first", "shared", "b-last"] } },
  ];
  return {
    rootId: "group", nodes: [{ id: "group", kind: "group", label: "筹备群" }, ...workstreams, ...messages],
    layoutEdges: workstreams.map((node) => ({ id: `layout:${node.id}`, source: "group", target: node.id, kind: "contains" })),
    relationEdges: workstreams.flatMap((work) => work.data.evidenceMessageIds.map((id) => ({ id: `evidence:${id}:${work.id}`, source: id, target: work.id, kind: "evidence_for" }))),
  };
}

function rendererHarness(t, layout = "orbit") {
  const originals = ["window", "ResizeObserver"].map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]);
  t.after(() => {
    for (const [name, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  });
  // Model G6's partial style merging, including dimmed attributes persisting
  // unless restored by an explicit base style. This is not a pixel renderer.
  class Graph {
    constructor(options) { this.options = options; this.elements = new Map(); this.painted = new Map(); this.states = new Map(); this.edgeUpdates = []; this.zoom = 1; this.setData(options.data); }
    on() {}
    setData(data) { this.elements.clear(); this.painted.clear(); this.states.clear(); this.updateNodeData(data.nodes); this.addEdgeData(data.edges); }
    merge(items, elementType) {
      for (const item of items) {
        const previous = this.elements.get(item.id);
        this.elements.set(item.id, { ...previous, ...item, style: { ...previous?.style, ...item.style }, elementType });
      }
    }
    updateNodeData(items) { this.merge(items, "node"); }
    getNodeData() { return [...this.elements.values()].filter((item) => item.elementType === "node"); }
    addEdgeData(items) { this.merge(items, "edge"); }
    updateEdgeData(items) { this.edgeUpdates.push(structuredClone(items)); this.merge(items, "edge"); }
    paint(id) {
      const item = this.elements.get(id);
      assert.ok(item, `Unknown element ${id}`);
      const stateStyles = (this.states.get(id) || []).map((state) => this.options[item.elementType].state[state]);
      this.painted.set(id, Object.assign({}, this.painted.get(id), item.style, ...stateStyles));
    }
    async draw() { for (const id of this.elements.keys()) this.paint(id); }
    async render() { await this.draw(); }
    async setElementState(states) { for (const [id, state] of Object.entries(states)) { this.states.set(id, state); this.paint(id); } }
    async fitView() {}
    getZoom() { return this.zoom; }
    async zoomTo(value) { this.zoom = value; }
    async focusElement() {}
    destroy() { this.destroyed = true; }
  }
  globalThis.window = { GMAgentG6: { Graph, NodeEvent: { CLICK: "node:click" } } };
  globalThis.ResizeObserver = class { observe() {} disconnect() {} };
  return new StateMapRenderer({ replaceChildren() {}, clientWidth: 1000, clientHeight: 800 }, () => {}, layout);
}

const timeEdges = (renderer) => renderer.edgeIndex.filter((edge) => edge.data.kind === "evidence_chronology");

test("orbit evidence preserves author icons and displays real local time plus visible-order badges", async (t) => {
  const renderer = rendererHarness(t);
  const payload = fixture();
  const before = structuredClone(payload);
  await renderer.render(payload);
  const chronology = buildEvidenceChronology(payload);
  for (const message of payload.nodes.filter((node) => node.kind === "message")) {
    const rendered = renderer.graph.elements.get(message.id);
    const time = chronology.byId.get(message.id);
    assert.equal(rendered.type, "circle");
    assert.equal(rendered.style.iconText, "林晨");
    assert.equal(rendered.style.iconOpacity, 1);
    assert.equal(rendered.style.badgeOpacity, 1);
    assert.equal(rendered.style.badges[0].text, `#${String(time.ordinal).padStart(2, "0")}`);
    assert.equal(rendered.style.labelText, time.shortTime);
    assert.match(rendered.style.labelText, /\d{2}\/\d{2}\n\d{2}:\d{2}:\d{2}/);
    assert.equal(rendered.style.labelPlacement, "bottom");
    assert.equal(rendered.style.labelOffsetY, 8);
    assert.equal(rendered.style.labelMaxWidth, 86);
    assert.equal(rendered.style.labelMaxLines, 2);
  }
  assert.equal(renderer.graph.elements.get("a-later-id").style.badges[0].text, "#01", "ID lexical order must not override actual time");
  assert.deepEqual(payload, before);
});

test("chronology edges are solid directed curves that move strictly forward in recorded time", async (t) => {
  const renderer = rendererHarness(t);
  const payload = fixture();
  await renderer.render(payload);
  const chronology = buildEvidenceChronology(payload);
  assert.ok(timeEdges(renderer).length >= 2);
  for (const edge of timeEdges(renderer)) {
    assert.equal(edge.type, "quadratic");
    assert.equal(edge.style.endArrow, true);
    assert.deepEqual(edge.style.lineDash, []);
    assert.equal(edge.style.controlPoint.length, 2);
    assert.ok(edge.style.controlPoint.every(Number.isFinite));
    assert.ok(chronology.byId.get(edge.source).timeMs < chronology.byId.get(edge.target).timeMs);
    assert.ok(["work-a", "work-b"].includes(edge.data.workstreamId));
  }
});

test("branch layout has neither circle-order badges nor injected chronology edges", async (t) => {
  const renderer = rendererHarness(t);
  await renderer.render(fixture());
  const orbitGraph = renderer.graph;
  await renderer.setLayoutMode("branches");
  assert.equal(orbitGraph.destroyed, true);
  assert.deepEqual(timeEdges(renderer), []);
  for (const message of renderer.payload.nodes.filter((node) => node.kind === "message")) {
    const rendered = renderer.graph.elements.get(message.id);
    assert.equal(rendered.type, "rect");
    assert.equal(rendered.style.badges, undefined);
    assert.equal(rendered.style.iconText, undefined);
  }
});

test("missing, timezone-free and invalid evidence times get question marks, never fabricated chronology", async (t) => {
  const renderer = rendererHarness(t);
  const payload = fixture();
  const invalid = [undefined, "2026-08-04T09:00:00", "?", "2026-02-30T09:00:00Z", "<img src=x onerror=alert(1)>"];
  payload.nodes.filter((node) => node.kind === "message").forEach((node, index) => { node.data.timestamp = invalid[index]; });
  await renderer.render(payload);
  assert.deepEqual(timeEdges(renderer), []);
  for (const node of payload.nodes.filter((node) => node.kind === "message")) {
    const rendered = renderer.graph.elements.get(node.id);
    assert.equal(rendered.style.badges[0].text, "?");
    assert.match(rendered.style.labelText, /时间未记录|时间无效|时区未记录|先后待定/);
    assert.doesNotMatch(rendered.style.labelText, /#\d|<img/);
  }
});

test("shared evidence does not leak primary-owner chronology highlights across A, overview and B", async (t) => {
  const renderer = rendererHarness(t);
  await renderer.render(fixture());
  for (const focused of ["work-a", "", "work-b", "work-a", ""]) {
    await renderer.focus(focused, focused);
    for (const edge of timeEdges(renderer)) {
      const active = edge.data.workstreamId === focused;
      const expected = focused ? active ? ["active"] : ["dimmed"] : [];
      assert.deepEqual(renderer.graph.states.get(edge.id), expected);
      assert.equal(renderer.graph.painted.get(edge.id).opacity, focused ? active ? 0.95 : 0.05 : edge.style.opacity);
      assert.equal(renderer.graph.painted.get(edge.id).lineWidth, focused && active ? 2.3 : edge.style.lineWidth);
    }
    const shared = renderer.graph.painted.get("shared");
    assert.equal(shared.opacity, 1);
    assert.equal(shared.iconOpacity, 1);
    assert.equal(shared.badgeOpacity, 1);
    const other = renderer.graph.painted.get(focused === "work-a" ? "b-first" : "a-later-id");
    assert.equal(other.badgeOpacity, focused ? 0.2 : 1);
  }
});

test("same-topology successful timestamp correction updates existing chronology control points", async (t) => {
  const renderer = rendererHarness(t);
  const messages = [
    ["first", "2026-08-04T09:00:00Z"], ["second", "2026-08-04T10:00:00Z"],
    ["tie-a", "2026-08-04T11:00:00Z"], ["tie-b", "2026-08-04T11:00:00Z"],
  ].map(([id, timestamp]) => ({ id, kind: "message", data: { timestamp, author: "小周" } }));
  const payload = { rootId: "g", nodes: [{ id: "g", kind: "group", label: "群" },
    { id: "work", kind: "workstream", label: "工作", data: { evidenceMessageIds: messages.map((node) => node.id) } }, ...messages], layoutEdges: [], relationEdges: [] };
  await renderer.render(payload);
  const graph = renderer.graph;
  const initialEdges = timeEdges(renderer);
  assert.equal(initialEdges.length, 1, "adjacency touching tied groups must not imply a chosen tie order");
  const edgeId = initialEdges[0].id;
  const control = structuredClone(graph.elements.get(edgeId).style.controlPoint);
  const corrected = structuredClone(payload);
  for (const node of corrected.nodes.filter((node) => node.id.startsWith("tie-"))) node.data.timestamp = "2026-08-04T08:00:00Z";
  await renderer.render(corrected);
  assert.equal(renderer.graph, graph);
  assert.equal(timeEdges(renderer)[0].id, edgeId);
  assert.ok(graph.edgeUpdates.length, "same-topology refresh must update edge geometry, not nodes alone");
  assert.notDeepEqual(graph.elements.get(edgeId).style.controlPoint, control);
  assert.deepEqual(graph.elements.get(edgeId).style.controlPoint, timeEdges(renderer)[0].style.controlPoint);
});

test("hiding evidence and resetting to another group leave no stale chronology edges", async (t) => {
  const renderer = rendererHarness(t);
  const payload = fixture();
  await renderer.render(payload);
  const oldEdgeIds = timeEdges(renderer).map((edge) => edge.id);
  assert.ok(oldEdgeIds.length);
  await renderer.render({ ...payload, nodes: payload.nodes.filter((node) => node.kind !== "message") });
  assert.deepEqual(timeEdges(renderer), []);
  for (const id of oldEdgeIds) assert.equal(renderer.graph.elements.has(id), false);
  renderer.reset();
  await renderer.render({ rootId: "new-group", nodes: [{ id: "new-group", kind: "group", label: "另一个群" }], layoutEdges: [], relationEdges: [] });
  assert.deepEqual(timeEdges(renderer), []);
  for (const id of oldEdgeIds) assert.equal(renderer.graph.elements.has(id), false);
});

test("evidence detail explains local time, visible order, same-time ties and off-ring evidence", () => {
  const payload = fixture();
  const first = payload.nodes.find((node) => node.id === "a-later-id");
  let html = evidenceChronologyHtml(first, payload);
  assert.match(html, /原话时间位置/);
  assert.match(html, /2026/);
  assert.match(html, /本地时区/);
  assert.match(html, /#01/);
  assert.match(html, /编号仅对应当前可见证据，不是全群消息序号/);
  assert.match(html, /箭头不代表因果/);
  payload.nodes.find((node) => node.id === "shared").data.timestamp = first.data.timestamp;
  html = evidenceChronologyHtml(first, payload);
  assert.match(html, /同刻并列/);
  html = evidenceChronologyHtml(first, { nodes: [] });
  assert.match(html, /不在当前外环范围内/);
  assert.doesNotMatch(html, /#\d+/);
  assert.match(html, /2026/);
});

test("malicious evidence metadata cannot inject markup into chronology detail", () => {
  const node = { id: '<script>alert("x")</script>', kind: "message", label: '<img src=x onerror="alert(1)">',
    data: { timestamp: '<img src=x onerror="alert(1)">', author: '<svg onload="alert(1)">' } };
  const html = evidenceChronologyHtml(node, { nodes: [node] });
  assert.doesNotMatch(html, /<script|<img|<svg|onerror=|onload=/i);
  assert.doesNotMatch(html, /#\d+/);
  assert.match(html, /时间无效|时间未记录|先后待定/);
});
