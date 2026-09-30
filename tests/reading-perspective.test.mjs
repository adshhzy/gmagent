import test from "node:test";
import assert from "node:assert/strict";
import { impactReading, impactSectionHtml, personalReading, perspectiveKey, loadPerspective, savePerspective } from "../web/reading-perspective.js";

function fixture() {
  const work = (id, owner, participants = []) => ({ id, kind: "workstream", label: id, data: { ownerIdentity: { memberId: owner }, discussionMemberIds: participants, evidence: [] } });
  const nodes = [{ id: "group", kind: "group", data: { readingMembers: [{id:"app",label:"唐宁"},{id:"ship",label:"袁哲"}] } },
    work("review", "app", ["ship"]), work("shipping", "ship", ["app"]), work("training", "app")];
  nodes[2].data.dependencyLinks = [{ id: "dep", targetWorkstreamId: "review", targetLabel: "App 复审", status: "active", verified: true,
    evidenceAvailable: true, evidenceMessageIds: ["m1"], reason: "审核未通过", scope: "stage", stage: "正式出库", releaseCondition: "复审通过且产品放行" }];
  return { groupKey: "group-1", nodes, layoutEdges: [], relationEdges: [] };
}
const prefs = (view, memberId = "ship") => ({ memberId, view, watched: new Set() });

test("personal reading separates owner, discussion and manual watch without assigning work", () => {
  const graph = fixture(), copy = JSON.stringify(graph);
  const owned = personalReading(graph, prefs("owned"));
  assert.deepEqual([...owned.primary], ["shipping"]);
  assert.deepEqual([...owned.context], ["review"]);
  assert.deepEqual([...personalReading(graph, prefs("participated")).primary], ["review"]);
  assert.deepEqual([...personalReading(graph, prefs("related")).primary], ["review", "shipping"]);
  assert.equal(personalReading(graph, prefs("owned", "not-known")).primary.size, 0);
  const watched = prefs("watched", ""); watched.watched.add("training");
  assert.deepEqual([...personalReading(graph, watched).primary], ["training"]);
  assert.equal(JSON.stringify(graph), copy);
});

test("explicit participation is included even without speech but never treated as ownership", () => {
  const graph = fixture();
  graph.nodes[3].data.participantMemberIds = ["ship"];
  assert.ok(personalReading(graph, prefs("participated")).primary.has("training"));
  assert.ok(!personalReading(graph, prefs("owned")).primary.has("training"));
  assert.deepEqual(personalReading(graph, prefs("related")).reasons.get("training"), ["记录参与者"]);
});

test("personal context is only one explicit verified hop, bounded with cycles and missing targets", () => {
  const graph = fixture();
  graph.nodes[1].data.dependencyLinks = [{ id: "dep2", targetWorkstreamId: "training", status: "active", verified: true }];
  assert.deepEqual([...personalReading(graph, prefs("owned")).context], ["review"]);
  graph.nodes[2].data.dependencyLinks[0].verified = false;
  assert.equal(personalReading(graph, prefs("owned")).context.size, 0);
  graph.nodes[2].data.dependencyLinks[0].verified = true;
  graph.nodes[2].data.dependencyLinks[0].targetWorkstreamId = "missing";
  assert.equal(personalReading(graph, prefs("owned")).context.size, 0);
});

test("impact explains direction and stage without spreading blockage to other work", () => {
  const graph = fixture(), shipping = graph.nodes[2], review = graph.nodes[1];
  assert.equal(impactReading(shipping, graph).upstream[0].relatedId, "review");
  assert.equal(impactReading(review, graph).downstream[0].relatedId, "shipping");
  const html = impactSectionHtml(shipping, graph);
  for (const value of ["正式出库", "复审通过且产品放行", "尚未单独记录", "data-impact-focus", "data-brief-evidence"]) assert.ok(html.includes(value));
  shipping.data.dependencyLinks[0].status = "resolved";
  assert.doesNotMatch(impactSectionHtml(shipping, graph), /data-impact-focus/);
});

test("unverified prose, unavailable evidence and absent target never offer impact highlight", () => {
  const graph = fixture(), shipping = graph.nodes[2];
  shipping.data.dependencyLinks[0].verified = false;
  shipping.data.dependencies = ["App 通过后再出库 <script>alert(1)</script>"];
  const html = impactSectionHtml(shipping, graph);
  assert.match(html, /依赖引用待核对|待核对的依赖线索/);
  assert.doesNotMatch(html, /data-impact-focus|<script>/);
  assert.match(html, /&lt;script&gt;/);
  shipping.data.dependencyLinks[0].verified = true;
  shipping.data.dependencyLinks[0].targetWorkstreamId = "missing";
  assert.doesNotMatch(impactSectionHtml(shipping, graph), /data-impact-focus/);
});

test("preferences are source/case isolated, id-only, corruption tolerant and explicitly local", () => {
  const graph = fixture(), store = new Map(), storage = { getItem:key=>store.get(key), setItem:(key,val)=>store.set(key,val) };
  const key = perspectiveKey(graph, "source-a");
  const state = prefs("watched"); state.watched.add("shipping");
  assert.equal(savePerspective(storage, key, state), true);
  assert.deepEqual(loadPerspective(storage, key), state);
  assert.equal(loadPerspective(storage, perspectiveKey(graph, "source-b")).view, "all");
  assert.equal(loadPerspective(storage, perspectiveKey({...graph,groupKey:"other"},"source-a")).view,"all");
  assert.equal(perspectiveKey({...graph,replay:{caseId:"crm",turn:1}},"s"), perspectiveKey({...graph,replay:{caseId:"crm",turn:2}},"s"));
  assert.notEqual(perspectiveKey({...graph,replay:{caseId:"crm"}},"s"),perspectiveKey({...graph,replay:{caseId:"lumen"}},"s"));
  store.set(key,"not-json"); assert.equal(loadPerspective(storage,key).view,"all");
  assert.equal(savePerspective({setItem(){throw new Error("disabled");}}, key, state),false);
});
