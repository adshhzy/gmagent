import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { observeGraphs, measureOrbitGeometry } from "../scripts/observe_visualization.mjs";
import { buildWorkstreamBrief, buildWorkstreamCardContent } from "../web/workstream-brief.js";
import { WORKSTREAM_CARD_SIZE } from "../web/workstream-layout.js";

function graphFixture(count = 3, perWorkstream = 2) {
  const workstreams = Array.from({ length: count }, (_, index) => ({
    id: `work:${index}`, kind: "workstream", label: `议题 ${index}`,
    data: {
      topicId: index < 2 ? "shared" : `topic:${index}`,
      objective: `完成第 ${index} 项工作，核对交付。`,
      owner: "小林", deadline: "周五",
      progressStatus: { value: index === 0 ? "blocked" : "unknown", label: index === 0 ? "受阻" : "进展待明确" },
      blockingReason: index === 0 ? "场地合同仍在等待双方签字。" : "",
      evidenceMessageIds: Array.from({ length: perWorkstream }, (_, message) => `m:${index}:${message}`),
      evidence: Array.from({ length: perWorkstream }, (_, message) => ({ id: `m:${index}:${message}`, text: "我刚问过，还没签完。", author: "小林" })),
    },
  }));
  const messages = workstreams.flatMap((workstream) => workstream.data.evidence.map((evidence) => ({
    id: `message:${evidence.id}`, kind: "message", recordRef: { type: "message", id: evidence.id }, data: evidence,
  })));
  return {
    schemaVersion: "1.4", rootId: "group",
    nodes: [{ id: "group", kind: "group", label: "筹备群" }, ...workstreams, ...messages],
    layoutEdges: workstreams.map((node) => ({ id: `contains:${node.id}`, source: "group", target: node.id, kind: "contains" })),
    relationEdges: messages.map((node) => ({ id: `evidence:${node.id}`, source: node.id, target: `work:${node.recordRef.id.split(":")[1]}`, kind: "evidence_for" })),
  };
}

function deepFreeze(value) {
  if (value && typeof value === "object") {
    Object.freeze(value);
    for (const child of Object.values(value)) deepFreeze(child);
  }
  return value;
}

for (const count of [2, 3, 4, 5]) {
  test(`observes ${count} production orbit cards and their outer-ring evidence`, () => {
    const graph = graphFixture(count);
    const [observed] = observeGraphs([{ id: `checkpoint-${count}`, graph }]);
    assert.equal(observed.id, `checkpoint-${count}`);
    assert.equal(observed.measurementScope, "frontend_read_model_and_orbit_geometry");
    assert.deepEqual(observed.geometry, {
      workstreamCount: count, cardPairCount: count * (count - 1) / 2,
      cardOverlapPairs: [], evidenceCount: count * 2, evidenceRingViolations: [], danglingEdges: [],
    });
    for (const item of observed.briefs) {
      assert.deepEqual(item.brief, buildWorkstreamBrief(graph.nodes.find((node) => node.id === item.nodeId)));
    }
    for (const item of observed.cards) {
      assert.deepEqual(item.cardContent, buildWorkstreamCardContent(graph.nodes.find((node) => node.id === item.nodeId)));
      assert.equal(item.textLayout.measurementScope, "headless_card_text_layout_proxy");
      assert.equal(item.textLayout.fontMetrics, "conservative_headless_estimate");
    }
    assert.equal(observed.briefs[0].brief.attention.kind, "blocker");
    for (const milliseconds of Object.values(observed.timings)) assert.ok(Number.isFinite(milliseconds) && milliseconds >= 0);
    assert.deepEqual(Object.keys(observed.timings).sort(), ["briefMs", "cardMs", "layoutMs"]);
  });
}

test("observation accepts frozen input and leaves it unchanged", () => {
  const items = [{ id: "opaque", graph: graphFixture() }];
  const before = structuredClone(items);
  deepFreeze(items);
  observeGraphs(items);
  assert.deepEqual(items, before);
});

test("full card content is kept separate from headless two-line clipping estimates", () => {
  const graph = graphFixture(1, 0);
  const node = graph.nodes.find((item) => item.kind === "workstream");
  node.data.objective = "这里是完整目标中的重要说明。".repeat(20) + "目标末尾不能被误称已显示";
  node.data.blockingReason = "这里是具体原因中的背景说明。".repeat(20) + "原因末尾不能被误称已显示";
  const [observation] = observeGraphs([{ id: "long-card", graph }]);
  const card = observation.cards[0];
  assert.ok(card.cardContent.summary.endsWith("目标末尾不能被误称已显示"));
  assert.ok(card.cardContent.attention.endsWith("原因末尾不能被误称已显示"));
  assert.equal(card.textLayout.summaryLines.length, 2);
  assert.equal(card.textLayout.attentionLines.length, 2);
  assert.equal(card.textLayout.summaryTruncated, true);
  assert.equal(card.textLayout.attentionTruncated, true);
  assert.ok(card.textLayout.summaryLines.at(-1).endsWith("…"));
  assert.ok(card.textLayout.attentionLines.at(-1).endsWith("…"));
  assert.equal(card.textLayout.zoomMode, "detail");
  assert.notEqual(card.textLayout.measurementScope, "browser_pixels");
});

test("an intentionally omitted attention band gives the factual summary four proxy lines", () => {
  const graph = graphFixture(1, 1);
  const node = graph.nodes.find((item) => item.kind === "workstream");
  node.data.progressStatus = { value: "running", label: "进行中" };
  delete node.data.blockingReason;
  node.data.latestDiscussion = { id: "m:0:0", text: "审批已经通过，材料正在逐项复核。".repeat(15), author: "小林" };
  node.data.latestDiscussionMessageId = "m:0:0";
  const card = observeGraphs([{ id: "current-only", graph }])[0].cards[0];
  assert.equal(card.cardContent.attention, "");
  assert.equal(card.cardContent.summary, node.data.latestDiscussion.text);
  assert.equal(card.textLayout.summaryMaxLines, 4);
  assert.equal(card.textLayout.summaryLines.length, 4);
  assert.deepEqual(card.textLayout.attentionLines, []);
  assert.equal(card.textLayout.attentionTruncated, false);
});

test("dense evidence and unassigned evidence retain measured outer-ring clearance", () => {
  const graph = graphFixture(5, 100);
  graph.nodes.push({ id: "unassigned", kind: "message", recordRef: { id: "unassigned" }, data: { text: "我补充一句。" } });
  const [observed] = observeGraphs([{ id: "dense", graph }]);
  assert.equal(observed.geometry.evidenceCount, 501);
  assert.deepEqual(observed.geometry.evidenceRingViolations, []);
  assert.deepEqual(observed.geometry.cardOverlapPairs, []);
});

test("dangling endpoints in both layout and relation edges are reported", () => {
  const graph = graphFixture(2, 0);
  graph.layoutEdges.push({ id: "bad-layout", source: "gone", target: "work:0" });
  graph.relationEdges.push({ id: "bad-relation", source: "work:1", target: "gone", kind: "depends_on" });
  const [observed] = observeGraphs([{ id: "edges", graph }]);
  assert.deepEqual(observed.geometry.danglingEdges, ["bad-layout", "bad-relation"]);
});

test("geometry detector catches positive overlap but permits boundary contact", () => {
  const graph = graphFixture(3, 0);
  const [width] = WORKSTREAM_CARD_SIZE;
  const orbit = { innerRadius: 350, positions: new Map([
    ["work:0", { x: 0, y: 0 }], ["work:1", { x: width - 1, y: 0 }], ["work:2", { x: width * 2 - 1, y: 0 }],
  ]) };
  assert.deepEqual(measureOrbitGeometry(graph, orbit).cardOverlapPairs, [["work:0", "work:1"]]);
});

test("geometry detector catches evidence on or inside the inner clearance boundary", () => {
  const graph = { nodes: ["inside", "touching", "outside"].map((id) => ({ id, kind: "message" })) };
  const innerRadius = 350;
  const boundary = innerRadius + Math.hypot(...WORKSTREAM_CARD_SIZE) / 2 + 23;
  const orbit = { innerRadius, positions: new Map([
    ["inside", { x: boundary - 1, y: 0 }], ["touching", { x: boundary, y: 0 }], ["outside", { x: boundary + 1, y: 0 }],
  ]) };
  assert.deepEqual(measureOrbitGeometry(graph, orbit).evidenceRingViolations, ["inside", "touching"]);
});

test("missing and nonfinite positions fail rather than create a false passing result", () => {
  const graph = graphFixture(2, 0);
  assert.throws(() => measureOrbitGeometry(graph, { innerRadius: 350, positions: new Map() }), /finite position/);
  assert.throws(() => measureOrbitGeometry(graph, { innerRadius: NaN, positions: new Map() }), /inner radius/);
});

test("empty graphs and empty batches preserve zero denominators", () => {
  assert.deepEqual(observeGraphs([]), []);
  const [observed] = observeGraphs([{ id: "empty", graph: { nodes: [] } }]);
  assert.equal(observed.geometry.cardPairCount, 0);
  assert.equal(observed.geometry.evidenceCount, 0);
  assert.deepEqual(observed.briefs, []);
});

test("malformed graphs and duplicate identifiers fail explicitly", () => {
  assert.throws(() => observeGraphs({}), /must be an array/);
  assert.throws(() => observeGraphs([{ id: "bad", graph: {} }]), /graph.nodes/);
  const duplicate = graphFixture(2, 0);
  duplicate.nodes.push(duplicate.nodes[1]);
  assert.throws(() => observeGraphs([{ id: "bad", graph: duplicate }]), /duplicate node/);
  assert.throws(() => observeGraphs([{ id: "same", graph: { nodes: [] } }, { id: "same", graph: { nodes: [] } }]), /duplicate checkpoint/);
});

const scriptPath = fileURLToPath(new URL("../scripts/observe_visualization.mjs", import.meta.url));
test("CLI emits only JSON on success and imports without running the CLI", () => {
  const result = spawnSync(process.execPath, ["--experimental-default-type=module", scriptPath], {
    input: JSON.stringify([{ id: "stdin-case", graph: graphFixture(2) }]), encoding: "utf8",
  });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stderr, "");
  const output = JSON.parse(result.stdout);
  assert.equal(output[0].id, "stdin-case");
  assert.equal(output[0].geometry.workstreamCount, 2);
});

test("CLI emits diagnostics on stderr and exits nonzero for malformed input", () => {
  for (const input of ["not JSON", "{}", '[{"id":"bad","graph":{}}]']) {
    const result = spawnSync(process.execPath, ["--experimental-default-type=module", scriptPath], { input, encoding: "utf8" });
    assert.notEqual(result.status, 0);
    assert.equal(result.stdout, "");
    assert.match(result.stderr, /Visualization observation failed/);
  }
});
