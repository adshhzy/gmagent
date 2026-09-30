import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { businessChangeIndex, businessHistoryVersions, businessAttentionKinds } from "../web/business-changes.js";
import { workstreamDetailHtml, businessHistoryHtml } from "../web/state-map-panel.js";
import { buildWorkstreamBrief } from "../web/workstream-brief.js";

const root = fileURLToPath(new URL("../", import.meta.url));
const python = process.env.GMAGENT_TEST_PYTHON || path.join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
// Hand-authored message/observation fixtures use the production V6 accepted
// effect path and the production graph adapter. No model, DB or server runs.
const result = spawnSync(python, ["-c", [
  "import json",
  "from scripts.build_business_changes_demo import build_demo_snapshot",
  "from gmagent.visualization.service import GroupStateGraphService",
  "graph=GroupStateGraphService(cache_size=0).project(build_demo_snapshot(),representation='workstreams',scope='all',include_evidence=True)",
  "print(json.dumps(graph.model_dump(mode='json'),ensure_ascii=False))",
].join(";")], { cwd: root, env: { ...process.env, PYTHONIOENCODING: "utf-8" }, encoding: "utf8" });
assert.equal(result.status, 0, result.stderr || result.error?.message);
const payload = JSON.parse(result.stdout);
const byTitle = new Map(payload.nodes.filter((node) => node.kind === "workstream").map((node) => [node.label, node]));

test("production V6 projection feeds stable material changes and all saved versions to the frontend", () => {
  assert.equal(byTitle.size, 3);
  assert.equal(businessChangeIndex(payload).length, 8);
  assert.equal([...byTitle.values()].reduce((sum, node) => sum + businessHistoryVersions(node).length, 0), 8);
  for (const node of byTitle.values()) {
    assert.match(workstreamDetailHtml(node), /业务简报历史时点/);
    for (const version of businessHistoryVersions(node)) assert.match(businessHistoryHtml(node, version.id), /正在回看业务简报历史/);
  }
});

test("production corrected budget, completed step and replaced-then-cancelled step render their real lifecycle", () => {
  const budget = byTitle.get("活动报价与票据");
  const brief = buildWorkstreamBrief(budget);
  assert.match(brief.current.text, /9000/);
  assert.equal(brief.next, null);
  assert.equal(brief.nextLifecycle.lifecycleStatus, "cancelled");
  const versions = businessHistoryVersions(budget);
  const oldHtml = businessHistoryHtml(budget, versions.find((version) => version.revision === 1).id);
  assert.match(oldHtml, /12000/);
  assert.doesNotMatch(oldHtml, /9000|电子发票已同步/);
  const completedHtml = businessHistoryHtml(budget, versions.find((version) => version.revision === 2).id);
  assert.match(completedHtml, /原有安排已完成/);
  assert.doesNotMatch(completedHtml, /电子发票已同步/);
});

test("production withdrawal and gate resolution reach current cards without reviving earlier promises", () => {
  const delivery = buildWorkstreamBrief(byTitle.get("测试机到货安排"));
  assert.equal(delivery.current.source, "business_state.summary_withdrawn");
  assert.doesNotMatch(delivery.current.text, /周四/);
  assert.equal(delivery.next, null);
  assert.equal(delivery.nextLifecycle.lifecycleStatus, "cancelled");
  assert.equal(businessAttentionKinds(byTitle.get("测试机到货安排")).includes("confirmation"), true);
  assert.equal(businessAttentionKinds(byTitle.get("活动报价与票据")).includes("confirmation"), false);
  const cutover = byTitle.get("CRM 上线准备");
  assert.equal(businessAttentionKinds(cutover).includes("gates"), false);
  assert.match(buildWorkstreamBrief(cutover).next.text, /上线评审/);
  const earlier = businessHistoryVersions(cutover).find((version) => version.revision === 1);
  const history = businessHistoryHtml(cutover, earlier.id);
  assert.match(history, /<dt>当时情况<\/dt>/);
  assert.match(history, /<dt>等待对象<\/dt><dd>外贸区验收组<\/dd>/);
  assert.match(history, /<dt>放行条件<\/dt>/);
});
