import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import * as replayNavigation from "../web/replay-navigation.js";

const script = readFileSync(new URL("../web/visualization-replay.js", import.meta.url), "utf8").replace(/^import .*;\r?\n/m, "");
async function harness({ historical = false, multiple = false, search = "", clarification = false, reviewFetch } = {}) {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, { listeners: {}, attributes: {}, style: {}, dataset: {}, textContent: "",
      contentWindow: { postMessage(message) { sent.push(message); } },
      setAttribute(name, value) { this.attributes[name] = value; },
      addEventListener(name, fn) { this.listeners[name] = fn; } });
    return elements.get(id);
  };
  let tick, timeoutId = 0;
  const sent = [], timeouts = new Map();
  const events = {};
  const requests = [];
  const bookmarks = [];
  const window = { location: { origin: "http://127.0.0.1:3033", pathname: "/visualization-replay", search },
    history: { replaceState(_state, _title, url) { bookmarks.push(url); window.location.search = url.slice(url.indexOf("?")); } },
    addEventListener(name, fn) { events[name] = fn; } };
  const frames = [1, 2].map(turn => ({ groupKey: `g${turn}`, turn, checks: [], error: null, physicalCalls: 1, latencyMs: 1000,
    message: { id: `m${turn}`, text: `<b>第 ${turn} 句</b>`, author: "林晨", timestamp: "2026-09-11T09:01:00+08:00" } }));
  if (historical) for (const frame of frames) Object.assign(frame, { recordingKind: "historical_receipts", physicalCalls: null, latencyMs: null,
    archive: { processingBatch: { batchIndex: frame.turn - 1, batchSize: 2 }, sourceRecordChanges: frame.turn === 1 ? [] : [{ title: "会场预约", operation: "created" }] } });
  if (clarification) Object.assign(frames[0].archive, { processingKind: "special_scenario_clarification", processingNote: "项目参数缺失；不计为普通意图识别成功。" });
  const cases = [{ id: "test", title: "合成测试", frames }];
  if (multiple) cases.push({ id: "hc_historical", title: "HC", frames: frames.map(f => ({ ...f, groupKey: `hc${f.turn}`, message: { ...f.message, id: `hc-m${f.turn}` } })) });
  const context = {
    ...replayNavigation,
    document: { getElementById: element, addEventListener() {} }, window, URLSearchParams,
    setInterval(fn) { tick = fn; return 1; }, clearInterval() {},
    setTimeout(fn, ms) { timeouts.set(++timeoutId, { fn, ms }); return timeoutId; }, clearTimeout(id) { timeouts.delete(id); },
    fetch: async url => { requests.push(url); if (url.includes("/replay-review")) return reviewFetch(url); return { ok: true, json: async () => ({ sourceId: "s", cases }) }; },
  };
  await vm.runInNewContext(`(async () => { ${script} })()`, context);
  const receive = data => events.message({ origin: window.location.origin, source: element("map").contentWindow,
    data: { sourceId: "s", ...(data.type === "gm-visualization-bridge-ready" ? { requestId: "1" } : {}), ...data } });
  const ack = (turn, requestId) => receive({ type: "gm-visualization-ready", groupKey: `g${turn}`, requestId: String(requestId),
    stateToken: `token${turn}`, renderMode: "g6", replay: { turn, messageId: `m${turn}`, visibleTranscriptCount: turn,
      currentMessageAvailable: true, updatedWorkstreamIds: [], ...(historical ? { changeBasis: "saved_task_records", historicalRecordChangeCount: turn - 1 } : {}) } });
  return { element, requests, sent, timeouts, receive, ack, bookmarks, tick: () => tick() };
}

test("recorded playback reuses the iframe and waits for an exact ACK, without model calls", async () => {
  const { element, requests, sent, receive, ack, tick } = await harness();
  const initialUrl = element("map").src;
  assert.match(element("map").src, /groupKey=g1/);
  assert.equal(element("message").textContent, "<b>第 1 句</b>");
  assert.match(element("transcript").innerHTML, /&lt;b&gt;/);
  element("play").listeners.click();
  tick();
  assert.match(element("map").src, /groupKey=g1/);
  receive({ type: "gm-visualization-ready", groupKey: "g1" }); tick();
  assert.equal(element("position").textContent, "1 / 2", "group-only ACK must not advance playback");
  receive({ type: "gm-visualization-bridge-ready" });
  ack(1, "old-request"); tick();
  assert.equal(sent.length, 0);
  ack(1, 1);
  assert.match(element("mapStatus").textContent, /本句已高亮/);
  assert.match(element("mapStatus").textContent, /内环保留原状态/);
  assert.notEqual(element("map").style.visibility, "hidden");
  tick();
  assert.equal(element("map").src, initialUrl, "next frame must not navigate/reload the page");
  assert.equal(sent.at(-1).groupKey, "g2");
  assert.equal(element("map").attributes["aria-busy"], "true");
  assert.doesNotMatch(element("mapStatus").textContent, /正在绘制/);
  ack(1, 1);
  assert.equal(element("map").attributes["aria-busy"], "true", "late ACK cannot mark the new frame ready");
  ack(2, 2);
  assert.equal(element("map").attributes["aria-busy"], "false");
  element("previous").listeners.click();
  assert.equal(element("map").src, initialUrl);
  assert.equal(sent.at(-1).groupKey, "g1");
  assert.equal(sent.at(-1).requestId, "3");
  assert.deepEqual(requests, ["/api/v1/visualization/replay"]);
});

test("scrubbing during bootstrap sends only the latest target after the bridge is ready", async () => {
  const { element, timeouts, receive, sent, ack } = await harness();
  const initialUrl = element("map").src;
  for (const value of [1, 0, 1]) element("step").listeners.input({ target: { value } });
  const scrubs = [...timeouts.values()].filter(item => item.ms === 100);
  assert.equal(scrubs.length, 1);
  scrubs[0].fn();
  assert.equal(element("map").src, initialUrl);
  assert.equal(sent.length, 0);
  ack(1, 1);
  assert.equal(element("map").attributes["aria-busy"], "true");
  receive({ type: "gm-visualization-bridge-ready", sourceId: "wrong-source" });
  assert.equal(sent.length, 0);
  receive({ type: "gm-visualization-bridge-ready" });
  assert.equal(sent.length, 1);
  assert.equal(sent[0].groupKey, "g2");
});

test("failed synchronization keeps the last canvas, offers retry and cannot auto-advance", async () => {
  const { element, receive, ack, tick, sent } = await harness();
  receive({ type: "gm-visualization-bridge-ready" }); ack(1, 1);
  element("next").listeners.click();
  receive({ type: "gm-visualization-error", requestId: "2" });
  assert.equal(element("retryMap").hidden, false);
  assert.equal(element("mapStatus").dataset.state, "error");
  assert.notEqual(element("map").style.visibility, "hidden");
  element("play").listeners.click(); tick();
  assert.equal(element("position").textContent, "1 / 2");
  element("retryMap").listeners.click();
  assert.match(element("map").src, /replayRequestId=4/, "explicit recovery can rebuild a broken renderer");
  assert.equal(sent.at(-1).requestId, "3");
  assert.equal(element("retryMap").hidden, true);
});

test("historical playback identifies original snapshots without inventing timings or accuracy scores", async () => {
  const { element, receive, ack } = await harness({ historical: true });
  assert.match(element("provenance").textContent, /原运行快照/);
  assert.match(element("replayNotes").textContent, /批量上下文/);
  assert.match(element("status").textContent, /新增模型请求 0/);
  assert.doesNotMatch(element("status").textContent, /0\.0 秒|null 次/);
  receive({ type: "gm-visualization-bridge-ready" }); ack(1, 1);
  element("next").listeners.click(); ack(2, 2);
  assert.match(element("checks").innerHTML, /会场预约/);
  assert.match(element("mapStatus").textContent, /1 条历史任务记录有变化/);
  assert.doesNotMatch(element("mapStatus").textContent, /本句未形成已接受/);
});

test("collection defaults to HC, deep links select exact case and turn", async () => {
  const defaultView = await harness({ multiple: true });
  assert.match(defaultView.element("map").src, /groupKey=hc1/);
  assert.equal(defaultView.element("case").value, "1");
  const linked = await harness({ multiple: true, search: "?case=test&turn=2" });
  assert.match(linked.element("map").src, /groupKey=g2/);
  assert.equal(linked.element("position").textContent, "2 / 2");
});

test("case switching reuses the renderer and rejects acknowledgments from the previous case", async () => {
  const { element, receive, ack, sent, bookmarks } = await harness({ multiple: true, search: "?case=test" });
  receive({ type: "gm-visualization-bridge-ready" }); ack(1, 1);
  const initialUrl = element("map").src;
  element("case").listeners.change({ target: { value: "1" } });
  assert.equal(element("map").src, initialUrl);
  assert.equal(sent.at(-1).groupKey, "hc1");
  assert.equal(bookmarks.at(-1), "/visualization-replay?case=hc_historical&turn=1&mode=key");
  ack(1, 2);
  assert.equal(element("map").attributes["aria-busy"], "true");
  receive({ type: "gm-visualization-ready", groupKey: "hc1", requestId: "2", stateToken: "hc-token", renderMode: "g6",
    replay: { turn: 1, messageId: "hc-m1", visibleTranscriptCount: 1, currentMessageAvailable: true, updatedWorkstreamIds: [] } });
  assert.equal(element("map").attributes["aria-busy"], "false");
  element("case").listeners.change({ target: { value: "0" } });
  assert.equal(sent.at(-1).groupKey, "g1");
  assert.equal(element("position").textContent, "1 / 2");
  assert.equal(bookmarks.at(-1), "/visualization-replay?case=test&turn=1&mode=key");
});

test("invalid deep links fail visibly instead of silently playing a different recording", async () => {
  for (const search of ["?case=unknown", "?turn=0", "?turn=3", "?turn=1.5", "?turn=no"]) {
    const { element } = await harness({ search });
    assert.equal(element("map").src, undefined);
    assert.equal(element("play").disabled, true);
    assert.match(element("status").textContent, /未找到|超出/);
  }
});

test("gateway clarification is disclosed rather than counted as ordinary recognition success", async () => {
  const { element } = await harness({ historical: true, clarification: true });
  assert.match(element("status").textContent, /专用流程待补充/);
  assert.match(element("replayNotes").textContent, /不计为普通意图识别成功/);
  assert.doesNotMatch(element("status").textContent, /null|0\.0 秒/);
});

const reviewResponse = (turn, overrides = {}) => ({ ok: true, json: async () => ({ sourceId: "s", groupKey: `g${turn}`,
  caseId: "test", turn, messageId: `m${turn}`, note: "相邻保存记录", changes: [{ title: "<b>预算</b>",
    fields: [{ label: "目标", before: null, after: `<script>frame${turn}</script>` }] }], ...overrides }) });
const settle = () => new Promise(resolve => setImmediate(resolve));

test("record review is lazy, escapes content and ignores older asynchronous responses", async () => {
  const pending = [];
  const { element, requests, receive, ack } = await harness({ reviewFetch: url => new Promise(resolve => pending.push({ url, resolve })) });
  assert.equal(requests.length, 1, "collapsed comparison does not fetch snapshots");
  element("recordReview").open = true;
  element("recordReview").listeners.toggle();
  assert.match(pending[0].url, /g1\/replay-review\?expectedSourceId=s/);
  receive({ type: "gm-visualization-bridge-ready" }); ack(1, 1);
  element("next").listeners.click();
  pending[1].resolve(reviewResponse(2)); await settle();
  assert.match(element("reviewContent").innerHTML, /&lt;script&gt;frame2/);
  assert.match(element("reviewContent").innerHTML, /未记录/);
  pending[0].resolve(reviewResponse(1)); await settle();
  assert.doesNotMatch(element("reviewContent").innerHTML, /frame1|<script>/);
});

test("record review rejects source/frame mismatch and reports unavailable comparisons", async () => {
  for (const response of [reviewResponse(1, { sourceId: "wrong" }), reviewResponse(2), { ok: false }]) {
    const { element } = await harness({ reviewFetch: async () => response });
    element("recordReview").open = true; element("recordReview").listeners.toggle(); await settle();
    assert.match(element("reviewContent").textContent, /不一致|不可用/);
    assert.equal(element("reviewContent").innerHTML, undefined);
  }
});

test("a later exact graph ACK updates evidence counts without accepting a stale frame", async () => {
  const { element, ack, receive } = await harness();
  ack(1, 1);
  receive({ type: "gm-visualization-ready", groupKey: "g1", requestId: "1", stateToken: "token1", renderMode: "g6",
    replay: { turn: 1, messageId: "m1", currentMessageAvailable: true, visibleTranscriptCount: 1, collapsedTranscriptCount: 3, updatedWorkstreamIds: [] } });
  assert.match(element("mapStatus").textContent, /3 条已收起/);
  ack(2, 1);
  assert.match(element("mapStatus").textContent, /3 条已收起/);
});

test("changing navigation preferences does not repaint the same frame or clear map focus", async () => {
  const { element, receive, ack, sent, requests, bookmarks } = await harness();
  receive({ type: "gm-visualization-bridge-ready" }); ack(1, 1);
  const url = element("map").src;
  element("replayMode").listeners.change({ target: { value: "all" } });
  element("replayTopic").listeners.change({ target: { value: "track1" } });
  assert.equal(element("map").src, url);
  assert.equal(element("map").attributes["aria-busy"], "false");
  assert.equal(sent.length, 0);
  assert.equal(requests.length, 1);
  assert.match(bookmarks.at(-1), /mode=all&topic=track1/);
});
