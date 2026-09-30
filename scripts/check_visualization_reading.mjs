// Read-only end-to-end audit against an explicitly identified preview source.
// No model requests, database writes or task dispatch endpoints are used.
import assert from "node:assert/strict";
import { buildGroupReading, layerEvidence } from "../web/group-reading.js";
import { replayStops } from "../web/replay-navigation.js";
import { readingMembers, personalReading, impactReading } from "../web/reading-perspective.js";

const options = new Map(process.argv.slice(2).reduce((pairs, item, index, args) =>
  index % 2 ? pairs : [...pairs, [item, args[index + 1]]], []));
const base = options.get("--base-url"), expected = options.get("--expected-source-id");
assert.ok(base && expected, "Require --base-url and --expected-source-id; never guess a source");
const timings = [];
async function get(path) {
  const start = performance.now();
  const response = await fetch(new URL(path, base));
  assert.equal(response.status, 200, `${path}: ${response.status} ${response.status === 200 ? "" : await response.text()}`);
  const value = await response.json();
  timings.push(performance.now() - start);
  return value;
}
const info = await get("/api/v1/visualization/info");
assert.equal(info.sourceId, expected);
assert.equal(info.readOnlyPreview, true);
const manifest = await get("/api/v1/visualization/replay");
assert.equal(manifest.sourceId, expected);
const results = [];
for (const item of manifest.cases) {
  let collapsed = 0, messages = 0, personalChecks = 0, explicitImpacts = 0;
  const diagnostics = [];
  for (const frame of item.frames) {
    const prefix = `/api/v1/groups/${encodeURIComponent(frame.groupKey)}`;
    const query = new URLSearchParams({ scope: "all", includeEvidence: "true", representation: "workstreams",
      historyMode: "deferred", expectedSourceId: expected, replayFrame: "true" });
    const graph = await get(`${prefix}/state-graph?${query}`);
    const original = JSON.stringify(graph);
    assert.equal(graph.replay.turn, frame.turn);
    assert.equal(graph.replay.messageId, frame.message.id);
    assert.equal(graph.replay.currentMessageAvailable, true);
    assert.equal(graph.replay.visibleTranscriptCount, frame.turn);
    assert.equal(graph.replay.omittedTranscriptCount, 0);
    const workstreams = graph.nodes.filter(node => node.kind === "workstream");
    for (const mode of ["key", "all"]) {
      const layer = layerEvidence(graph, mode);
      assert.ok(layer.nodes.some(node => node.id === graph.replay.currentMessageNodeId));
      assert.deepEqual(layer.nodes.filter(node => node.kind !== "message"), graph.nodes.filter(node => node.kind !== "message"));
      assert.equal(layer.readingLayer.shownMessages + layer.readingLayer.collapsedMessages, frame.turn);
      if (mode === "all") assert.equal(layer.readingLayer.shownMessages, frame.turn);
      else { collapsed += layer.readingLayer.collapsedMessages; messages += frame.turn; }
    }
    for (const track of workstreams) {
      const focused = layerEvidence(graph, "key", track.id);
      assert.equal(focused.nodes.filter(node => node.kind === "workstream").length, workstreams.length);
    }
    const reading = buildGroupReading(graph);
    assert.equal(reading.length, workstreams.length);
    for (const member of readingMembers(graph)) {
      const mine = personalReading(graph, { memberId: member.id, view: "owned", watched: new Set() });
      assert.deepEqual([...mine.primary], workstreams.filter(node => node.data.ownerIdentity.memberId === member.id).map(node => node.id));
      for (const id of mine.context) assert.ok(!mine.primary.has(id));
      personalChecks++;
    }
    for (const node of workstreams) {
      const impact = impactReading(node, graph);
      explicitImpacts += impact.upstream.filter(link => link.active).length;
      for (const link of impact.upstream) if (link.active) {
        assert.equal(link.evidenceAvailable, true);
        assert.equal(link.status, "active");
        assert.ok(link.targetWorkstreamId);
      }
    }
    assert.equal(JSON.stringify(graph), original, "reading helpers must not mutate the graph");
    const review = await get(`${prefix}/replay-review?expectedSourceId=${encodeURIComponent(expected)}`);
    assert.deepEqual([review.sourceId, review.groupKey, review.caseId, review.turn, review.messageId],
      [expected, frame.groupKey, item.id, frame.turn, frame.message.id]);
    if (frame.error || frame.archive?.processingKind === "special_scenario_clarification") {
      assert.ok(replayStops(item.frames, { mode: "key" }).includes(frame.turn - 1));
      diagnostics.push({ turn: frame.turn, error: frame.error || frame.archive.processingKind, reviewChanges: review.changes.length });
    }
  }
  results.push({ caseId: item.id, framesVerified: item.frames.length,
    personalChecks, explicitImpacts,
    keyStops: replayStops(item.frames, { mode: "key" }).length,
    collapsedAcrossFrames: collapsed, transcriptAcrossFrames: messages, diagnostics });
}
timings.sort((a, b) => a - b);
console.log(JSON.stringify({ sourceId: expected, buildId: info.buildId, results,
  framesVerified: results.reduce((sum, row) => sum + row.framesVerified, 0),
  httpReadLatencyMs: { p50: Math.round(timings[Math.floor(timings.length * .5)]),
    p95: Math.round(timings[Math.floor(timings.length * .95)]), requests: timings.length },
  note: "API and pure presentation checks only; latency is not browser rendering latency or model accuracy." }, null, 2));
