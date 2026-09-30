import test from "node:test";
import assert from "node:assert/strict";
import { buildGroupReading, layerEvidence } from "../web/group-reading.js";
import { replayStops, replayCheckpoint, adjacentReplayStop } from "../web/replay-navigation.js";

function fixture() {
  const messages = Array.from({ length: 12 }, (_, i) => ({ id: `message:m${i}`, kind: "message", recordRef: { id: `m${i}` },
    data: { id: `m${i}`, text: `原话 ${i}`, timestamp: `2026-09-14T10:${String(i).padStart(2, "0")}:00Z` } }));
  return { nodes: [{ id: "root", kind: "group" }, { id: "t", kind: "workstream", label: "上线",
    data: { objective: "完成上线准备", progressStatus: { value: "blocked" }, evidenceMessageIds: messages.map(n => n.recordRef.id),
      latestDiscussion: messages[11].data, latestDiscussionMessageId: "m11", evidence: messages.map(n => n.data) } }, ...messages],
    layoutEdges: [{ id: "l", source: "root", target: "t" }], relationEdges: messages.map(n => ({ id: `e:${n.id}`, source: n.id, target: "t", kind: "evidence_for" })),
    replay: { turn: 12, currentMessageNodeId: "message:m11", currentMessageAvailable: true, visibleTranscriptCount: 12, omittedTranscriptCount: 0, updatedWorkstreamIds: [] } };
}

test("reading suggestions preserve quoted attribution, unknown owners and missing blocker reasons", () => {
  const result = buildGroupReading(fixture())[0];
  assert.equal(result.current.source, "message");
  assert.equal(result.current.label, "最近关联原话");
  assert.equal(result.attention.source, "message");
  assert.equal(result.owner, "");
  assert.equal(result.next, null);
  assert.doesNotMatch(JSON.stringify(result), /整体受阻原因已确认/);
});

test("overview accepts only evidence-supported business facts and prioritizes actual gates", () => {
  const payload = fixture();
  const data = payload.nodes[1].data;
  const fact = text => ({ text, evidenceAvailable: true, evidenceMessageIds: ["m10"] });
  data.businessState = { status: "accepted", currentSummary: fact("测试已完成，待业务放行"),
    nextStep: { ...fact("补齐验收"), owner: "负责人甲", deadline: "周五" },
    gates: [{ ...fact(""), status: "active", scope: "stage", reason: "验收未签字", releaseCondition: "取得验收记录" }] };
  const result = buildGroupReading(payload)[0];
  assert.equal(result.attention.kind, "gate");
  assert.equal(result.next.owner, "负责人甲");
  data.businessState.currentSummary.evidenceMessageIds = ["future"];
  assert.notEqual(buildGroupReading(payload)[0].current.text, "测试已完成，待业务放行");
});

test("key evidence collapses without mutation, always retains current sentence and restores all", () => {
  const payload = fixture(), original = structuredClone(payload);
  const compact = layerEvidence(payload);
  assert.equal(compact.readingLayer.shownMessages, 2);
  assert.equal(compact.replay.collapsedTranscriptCount, 10);
  assert.equal(compact.replay.visibleTranscriptCount, 2);
  assert.ok(compact.nodes.some(n => n.id === payload.replay.currentMessageNodeId));
  const ids = new Set(compact.nodes.map(n => n.id));
  assert.ok(compact.relationEdges.every(e => ids.has(e.source) && ids.has(e.target)));
  assert.equal(layerEvidence(payload, "all").readingLayer.shownMessages, 12);
  assert.equal(layerEvidence(payload, "key", "t").readingLayer.shownMessages, 12);
  assert.deepEqual(payload, original);
});

test("unlinked current utterance and selected older evidence survive collapsing", () => {
  const payload = fixture();
  payload.nodes.push({ id: "unlinked", kind: "message", data: { replayUnlinked: true, text: "普通闲聊" } });
  payload.replay.currentMessageNodeId = "unlinked";
  const compact = layerEvidence(payload, "key", "", "message:m5");
  assert.ok(compact.nodes.some(n => n.id === "unlinked"));
  assert.ok(compact.nodes.some(n => n.id === "message:m5"));
  assert.equal(compact.relationEdges.some(e => e.source === "unlinked"), false);
});

test("navigation skips revision-only updates but retains failures and special paths for every topic", () => {
  const frames = [
    { turn: 1 }, { turn: 2, archive: { sourceRecordChanges: [{ id: "a", changedFields: ["revision"] }] } },
    { turn: 3, archive: { sourceRecordChanges: [{ id: "a", changedFields: ["dependencies"] }] } },
    { turn: 4, error: "failed" }, { turn: 5, archive: { processingKind: "special_scenario_clarification" } }, { turn: 6 }];
  assert.deepEqual(replayStops(frames, { mode: "key" }), [0, 2, 3, 4, 5]);
  assert.deepEqual(replayStops(frames, { mode: "key", topic: "a" }), [2, 3, 4]);
  assert.deepEqual(replayStops(frames, { mode: "all" }), [0, 1, 2, 3, 4, 5]);
  assert.equal(replayCheckpoint(frames[2]), "条件记录变化");
  assert.equal(adjacentReplayStop([0, 2, 4], 1, 1), 2);
  assert.equal(adjacentReplayStop([0, 2, 4], 1, -1), 0);
});
