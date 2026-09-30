import test from "node:test";
import assert from "node:assert/strict";
import { createHistoryLoader } from "../web/business-history-loader.js";

const context = { sourceId: "s", stateToken: "t", workstreamId: "w", groupKey: "g" };
const page = (versions, nextCursor = null) => ({ ...context, versions, nextCursor });
const response = (data) => ({ ok: true, json: async () => data });
test("lazy pages are cached, paginated and deduplicated within one snapshot", async () => {
  let count = 0;
  const loader = createHistoryLoader(async (url) => {
    assert.match(url, /expectedStateToken=t/);
    count++;
    return response(count === 1 ? page([{ id: "2", revision: 2 }], "next") : page([{ id: "1", revision: 1 }, { id: "2", revision: 2 }]));
  });
  await loader.load(context);
  await loader.load(context);
  await loader.load(context);
  assert.equal(count, 2);
  assert.deepEqual(loader.entry(context).versions.map(v => v.id), ["1", "2"]);
  assert.equal(loader.entry({ ...context, stateToken: "new" }).loaded, false);
});
test("in-flight duplicate loads are suppressed and another track is isolated", async () => {
  let complete;
  let count = 0;
  const loader = createHistoryLoader(() => { count++; return new Promise(resolve => { complete = resolve; }); });
  const pending = loader.load(context);
  await loader.load(context);
  assert.equal(count, 1);
  assert.equal(loader.entry({ ...context, workstreamId: "other" }).loading, false);
  complete(response(page([{ id: "1", revision: 1 }])));
  await pending;
  assert.equal(loader.entry(context).loaded, true);
});
test("409 and mismatched snapshots do not attach versions; failures can retry", async () => {
  let count = 0;
  const loader = createHistoryLoader(async () => ++count === 1 ? { ok: false, status: 409 }
    : response(count === 2 ? { ...page([]), stateToken: "wrong" } : page([{ id: "1", revision: 1 }])));
  await loader.load(context);
  assert.match(loader.entry(context).error, /刷新/);
  await loader.load(context);
  assert.deepEqual(loader.entry(context).versions, []);
  await loader.load(context);
  assert.equal(loader.entry(context).loaded, true);
});
