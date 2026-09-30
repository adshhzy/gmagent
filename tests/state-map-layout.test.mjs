import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../web/workstream-layout.js", import.meta.url), "utf8");
const { buildWorkstreamOrbit, buildEvidenceChronology, workstreamFocusIds, resolveSelectedNode, topicGroups, WORKSTREAM_CARD_SIZE } = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);

function fixture(messageCount = 4, workstreamCount = 5) {
  const work = Array.from({ length: workstreamCount }, (_, index) => ({
    id: `work:${index}`, kind: "workstream", label: `议题 ${index}`,
    data: { topicId: `topic:${index < 2 ? "shared" : index}`, topicLabel: `主题 ${index}`,
      evidenceMessageIds: Array.from({ length: messageCount }, (_, m) => `m:${index}:${m}`),
      evidence: Array.from({ length: messageCount }, (_, m) => ({ id: `m:${index}:${m}`, text: `消息 ${m}`, author: "群成员" })) },
  }));
  const messages = work.flatMap((node) => node.data.evidence.map((item) => ({
    id: `message:${item.id}`, kind: "message", recordRef: { id: item.id, type: "message" }, data: item,
  })));
  return { rootId: "group", nodes: [{ id: "group", kind: "group" }, ...work, ...messages],
    relationEdges: [{ id: "dependency", source: "work:0", target: "work:2", kind: "depends_on" },
      { id: "unrelated-link", source: "work:0", target: "work:3", kind: "same_work_stream" }] };
}

test("evidence stays strictly outside card extents, including a large group", () => {
  const payload = fixture(100);
  const orbit = buildWorkstreamOrbit(payload);
  for (const node of payload.nodes) {
    const point = orbit.positions.get(node.id);
    assert.ok(point && Number.isFinite(point.x) && Number.isFinite(point.y));
    if (node.kind === "message") assert.ok(point.radius > orbit.innerRadius + Math.hypot(...WORKSTREAM_CARD_SIZE) / 2 + 23);
    if (node.kind === "workstream") assert.equal(point.radius, orbit.innerRadius);
  }
});

for (const count of [1, 2, 5, 6, 10]) {
  test(`${count} workstreams: readable-size cards do not overlap and evidence keeps an outer gap`, () => {
    const payload = fixture(20, count);
    const orbit = buildWorkstreamOrbit(payload);
    const [width, height] = WORKSTREAM_CARD_SIZE;
    const cards = payload.nodes.filter((node) => node.kind === "workstream");
    for (let index = 0; index < cards.length; index += 1) {
      const card = orbit.positions.get(cards[index].id);
      assert.ok(Number.isFinite(card.x) && Number.isFinite(card.y));
      // The central group card remains 258 x 76; growing intent cards must
      // not encroach on it, including one- and two-track special cases.
      assert.ok(Math.abs(card.x) >= (width + 258) / 2 || Math.abs(card.y) >= (height + 76) / 2,
        `${cards[index].id} overlaps the group card`);
      for (const otherNode of cards.slice(index + 1)) {
        const other = orbit.positions.get(otherNode.id);
        assert.ok(Math.abs(card.x - other.x) >= width || Math.abs(card.y - other.y) >= height,
          `${cards[index].id} overlaps ${otherNode.id}`);
      }
      for (const message of payload.nodes.filter((node) => node.kind === "message")) {
        const point = orbit.positions.get(message.id);
        assert.ok(point.radius > orbit.innerRadius, `${message.id} must remain in the outer ring`);
        // Closest distance from the circular evidence marker to this card's
        // actual rectangle, not just to the card's centre.
        const dx = Math.max(0, Math.abs(point.x - card.x) - width / 2);
        const dy = Math.max(0, Math.abs(point.y - card.y) - height / 2);
        assert.ok(Math.hypot(dx, dy) - 23 >= 40,
          `${message.id} needs breathing room outside ${cards[index].id}`);
      }
    }
  });
}

test("inner positions are unchanged by evidence toggles or input ordering", () => {
  const payload = fixture(6);
  const full = buildWorkstreamOrbit(payload);
  const hidden = buildWorkstreamOrbit({ ...payload, nodes: payload.nodes.filter((node) => node.kind !== "message").reverse() });
  for (const node of payload.nodes.filter((item) => item.kind === "workstream")) {
    assert.deepEqual(full.positions.get(node.id), hidden.positions.get(node.id));
  }
});

test("workstreams sharing a topic occupy the same contiguous topic sector", () => {
  const payload = fixture();
  const orbit = buildWorkstreamOrbit(payload);
  const sector = orbit.sectors.find((item) => item.topicId === "topic:shared");
  for (const id of ["work:0", "work:1"]) {
    const point = orbit.positions.get(id);
    assert.ok(point.angle > sector.startAngle && point.angle < sector.endAngle);
  }
  assert.equal(topicGroups(payload.nodes).length, 4);
});

test("focus includes only own evidence and explicit dependency neighbours", () => {
  const payload = fixture();
  const focused = workstreamFocusIds(payload, "work:0");
  assert.ok(focused.has("group"));
  assert.ok(focused.has("message:m:0:0"));
  assert.ok(focused.has("work:2"));
  assert.ok(!focused.has("message:m:2:0"));
  assert.ok(!focused.has("work:3"));
  assert.equal(workstreamFocusIds(payload, ""), null);
});

test("selected evidence survives hiding the outer ring, without retaining deleted evidence", () => {
  const payload = fixture();
  const selected = payload.nodes.find((node) => node.kind === "message");
  const hidden = { ...payload, nodes: payload.nodes.filter((node) => node.kind !== "message") };
  assert.equal(resolveSelectedNode(hidden, selected.id, selected).data.text, selected.data.text);
  const removed = { ...hidden, nodes: hidden.nodes.map((node) => ({ ...node, data: { evidence: [] } })) };
  assert.equal(resolveSelectedNode(removed, selected.id, selected), null);
});

test("shared evidence keeps one node and all explicit workstream associations", () => {
  const payload = fixture(1);
  payload.nodes.find((node) => node.id === "work:1").data.evidenceMessageIds.push("m:0:0");
  const orbit = buildWorkstreamOrbit(payload);
  assert.deepEqual(orbit.owners.get("message:m:0:0"), ["work:0", "work:1"]);
  assert.ok(workstreamFocusIds(payload, "work:1").has("message:m:0:0"));
});

function message(id, timestamp) {
  return { id, kind: "message", recordRef: { id, type: "message" }, data: { id, timestamp } };
}

function timedFixture(messageCount = 6, workstreamCount = 5) {
  const payload = fixture(messageCount, workstreamCount);
  payload.nodes.filter((node) => node.kind === "message").forEach((node, index) => {
    node.data.timestamp = new Date(Date.UTC(2026, 8, 9, 9, index)).toISOString();
  });
  return payload;
}

const pad = (value) => String(value).padStart(2, "0");
function localClock(date) {
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

test("chronology follows recorded instants rather than message ids or input order", () => {
  const payload = { nodes: [
    message("a-last", "2026-09-09T09:02:00+08:00"),
    message("b-middle", "2026-09-09T01:01:00Z"),
    message("z-first", "2026-09-08T21:00:00-04:00"),
  ] };
  const before = structuredClone(payload);
  const chronology = buildEvidenceChronology(payload);
  assert.deepEqual(chronology.orderedIds, ["z-first", "b-middle", "a-last"]);
  assert.equal(chronology.byId.get("z-first").ordinal, 1);
  assert.equal(chronology.byId.get("a-last").ordinal, 3);
  assert.equal(chronology.unknownCount, 0);
  assert.equal(chronology.total, 3);
  assert.match(chronology.byId.get("z-first").orderLabel, /当前可见证据/);
  assert.deepEqual(payload, before);
});

test("equivalent offsets tie with competition ranks 1,1,3 without inferred ordering", () => {
  const payload = { nodes: [
    message("b-same", "2026-09-09T09:00:00+08:00"),
    message("a-same", "2026-09-09T01:00:00Z"),
    message("c-later", "2026-09-09T01:00:01Z"),
  ] };
  const result = buildEvidenceChronology(payload);
  assert.deepEqual(result.orderedIds, ["a-same", "b-same", "c-later"]);
  for (const id of ["a-same", "b-same"]) {
    assert.equal(result.byId.get(id).ordinal, 1);
    assert.equal(result.byId.get(id).tied, true);
    assert.match(result.byId.get(id).orderLabel, /同刻并列，先后未记录/);
  }
  assert.equal(result.byId.get("c-later").ordinal, 3);
  assert.equal(result.byId.get("c-later").tied, false);
  assert.deepEqual(buildEvidenceChronology({ nodes: [...payload.nodes].reverse() }), result);
});

test("sub-millisecond source precision is retained for ordering when representable", () => {
  const result = buildEvidenceChronology({ nodes: [
    message("a-later", "2026-09-09T01:00:00.123500Z"),
    message("z-earlier", "2026-09-09T01:00:00.123400Z"),
  ] });
  assert.deepEqual(result.orderedIds, ["z-earlier", "a-later"]);
  assert.equal(result.byId.get("z-earlier").tied, false);
  assert.match(result.byId.get("z-earlier").fullTime, /\.123400 UTC/);
});

test("missing, zone-less, invalid and impossible times remain explicitly unordered", () => {
  const cases = [
    ["missing", undefined, "时间未记录"], ["null", null, "时间未记录"],
    ["empty", "  ", "时间未记录"],
    ["no-zone", "2026-09-09T09:00:00", "时区未记录"],
    ["garbage", "not-a-date", "时间无效"], ["numeric", 1700000000000, "时间无效"],
    ["impossible-day", "2026-02-30T09:00:00Z", "时间无效"],
    ["non-leap", "2025-02-29T09:00:00Z", "时间无效"],
    ["impossible-month", "2026-13-01T09:00:00Z", "时间无效"],
    ["hour", "2026-09-09T24:00:00Z", "时间无效"],
    ["minute", "2026-09-09T09:60:00Z", "时间无效"],
    ["second", "2026-09-09T09:00:60Z", "时间无效"],
    ["offset-hour", "2026-09-09T09:00:00+24:00", "时间无效"],
    ["offset-minute", "2026-09-09T09:00:00+08:60", "时间无效"],
  ];
  const payload = { nodes: cases.map(([id, value]) => message(id, value)) };
  payload.nodes.push(message("valid-leap", "2024-02-29T09:00:00Z"));
  const result = buildEvidenceChronology(payload);
  assert.equal(result.unknownCount, cases.length);
  assert.equal(result.orderedIds[0], "valid-leap");
  assert.equal(result.byId.get("valid-leap").ordinal, 1);
  for (const [id, , label] of cases) {
    const item = result.byId.get(id);
    assert.equal(item.ordinal, null);
    assert.equal(item.timeMs, null);
    assert.equal(item.shortTime, label);
    assert.equal(item.orderLabel, "先后待定");
  }
});

test("time labels use browser-local dates with explicit zone in full labels", () => {
  const first = new Date(2026, 8, 9, 10, 1, 2);
  const laterSameDay = new Date(2026, 8, 9, 11, 3, 4);
  const nextDay = new Date(2026, 8, 11, 12, 4, 5);
  const nextYear = new Date(2027, 1, 3, 13, 5, 6);
  const nodes = [message("first", first.toISOString()), message("same-day", laterSameDay.toISOString())];
  const sameDay = buildEvidenceChronology({ nodes });
  assert.equal(sameDay.byId.get("first").shortTime, localClock(first));
  const offset = -first.getTimezoneOffset();
  const zone = `UTC${offset < 0 ? "-" : "+"}${pad(Math.floor(Math.abs(offset) / 60))}:${pad(Math.abs(offset) % 60)}`;
  assert.ok(sameDay.byId.get("first").fullTime.startsWith("2026/09/09 10:01:02"));
  assert.ok(sameDay.byId.get("first").fullTime.endsWith(zone));
  const days = buildEvidenceChronology({ nodes: [...nodes, message("next-day", nextDay.toISOString())] });
  assert.equal(days.byId.get("first").shortTime, `09/09\n${localClock(first)}`);
  const years = buildEvidenceChronology({ nodes: [...nodes, message("next-year", nextYear.toISOString())] });
  assert.equal(years.byId.get("first").shortTime, `26/09/09\n${localClock(first)}`);
  assert.equal(years.byId.get("next-year").shortTime, `27/02/03\n${localClock(nextYear)}`);
});

test("only visible unique message nodes receive ranks, not hidden nested evidence", () => {
  const payload = timedFixture(2, 2);
  const full = buildEvidenceChronology(payload);
  assert.equal(full.total, 4);
  const hidden = buildEvidenceChronology({ nodes: payload.nodes.filter((node) => node.kind !== "message") });
  assert.equal(hidden.total, 0);
  assert.equal(hidden.byId.size, 0);
  assert.deepEqual(hidden.orderedIds, []);
  const single = payload.nodes.find((node) => node.kind === "message");
  assert.equal(buildEvidenceChronology({ nodes: [single, single] }).total, 1);
});

test("orbit uses chronology even for reverse ids and never mutates input", () => {
  const payload = fixture(3, 1);
  const messages = payload.nodes.filter((node) => node.kind === "message");
  messages.forEach((node, index) => {
    node.data.timestamp = new Date(Date.UTC(2026, 8, 9, 9, 3 - index)).toISOString();
  });
  const before = structuredClone(payload);
  const orbit = buildWorkstreamOrbit(payload);
  const ordered = [...messages].sort((a, b) => orbit.positions.get(a.id).angle - orbit.positions.get(b.id).angle);
  assert.deepEqual(ordered.map((node) => node.id), [...messages].reverse().map((node) => node.id));
  assert.equal(orbit.chronologyEdges.length, 2);
  assert.deepEqual(payload, before);
});

test("numbered marker and 86px two-line time-label envelopes do not overlap", () => {
  for (const count of [1, 2, 5, 10]) {
    const payload = timedFixture(30, count);
    const orbit = buildWorkstreamOrbit(payload);
    const points = payload.nodes.filter((node) => node.kind === "message").map((node) => orbit.positions.get(node.id));
    for (let i = 0; i < points.length; i += 1) {
      for (const right of points.slice(i + 1)) {
        const left = points[i];
        assert.ok(Math.abs(left.x - right.x) >= 86 || Math.abs(left.y - right.y) >= 86,
          `upright marker/time envelopes overlap for ${count} workstreams`);
        if (left.topicIndex === right.topicIndex && left.evidenceRow === right.evidenceRow) {
          assert.ok(Math.hypot(left.x - right.x, left.y - right.y) >= 104 - 1e-7);
        }
      }
    }
  }
});

test("chronology arrows are forward-only adjacent links within the primary sector and row", () => {
  const payload = timedFixture(30, 5);
  const orbit = buildWorkstreamOrbit(payload);
  assert.ok(orbit.chronologyEdges.length > 0);
  const ids = new Set();
  for (const edge of orbit.chronologyEdges) {
    assert.equal(edge.kind, "evidence_chronology");
    assert.ok(edge.id.startsWith("evidence-time:"));
    assert.ok(!ids.has(edge.id));
    ids.add(edge.id);
    const first = orbit.positions.get(edge.source);
    const second = orbit.positions.get(edge.target);
    assert.equal(first.evidenceRow, second.evidenceRow);
    assert.equal(orbit.owners.get(edge.source)[0], edge.workstreamId);
    assert.equal(orbit.owners.get(edge.target)[0], edge.workstreamId);
    assert.ok(first.angle < second.angle);
    assert.ok(orbit.chronology.byId.get(edge.source).timeMs < orbit.chronology.byId.get(edge.target).timeMs);
    const rowMessages = payload.nodes.filter((node) => node.kind === "message"
      && orbit.owners.get(node.id)[0] === edge.workstreamId
      && orbit.positions.get(node.id).evidenceRow === first.evidenceRow)
      .sort((a, b) => orbit.positions.get(a.id).angle - orbit.positions.get(b.id).angle);
    assert.equal(rowMessages.findIndex((node) => node.id === edge.target),
      rowMessages.findIndex((node) => node.id === edge.source) + 1);
    assert.equal(edge.controlPoint.length, 2);
    assert.ok(edge.controlPoint.every(Number.isFinite));
  }
  assert.ok(Math.max(...[...orbit.positions.values()].map((point) => point.evidenceRow || 0)) > 0);
});

test("outward quadratic chronology arcs cannot cut through the inner intent ring", () => {
  // Two messages in one broad sector are the worst-case chord shortcut.
  for (const count of [2, 3, 8]) {
    const orbit = buildWorkstreamOrbit(timedFixture(count, 1));
    for (const edge of orbit.chronologyEdges) {
      const from = orbit.positions.get(edge.source);
      const to = orbit.positions.get(edge.target);
      const [cx, cy] = edge.controlPoint;
      for (let step = 0; step <= 100; step += 1) {
        const t = step / 100;
        const x = (1 - t) ** 2 * from.x + 2 * t * (1 - t) * cx + t ** 2 * to.x;
        const y = (1 - t) ** 2 * from.y + 2 * t * (1 - t) * cy + t ** 2 * to.y;
        assert.ok(Math.hypot(x, y) >= from.radius - 1e-7);
      }
    }
  }
});

test("same-time and unknown evidence never get arrows implying an invented sequence", () => {
  const payload = timedFixture(6, 1);
  const messages = payload.nodes.filter((node) => node.kind === "message");
  messages[1].data.timestamp = messages[0].data.timestamp;
  messages[4].data.timestamp = "2026-09-09T12:00:00";
  messages[5].data.timestamp = null;
  const orbit = buildWorkstreamOrbit(payload);
  const forbidden = new Set([messages[0].id, messages[1].id, messages[4].id, messages[5].id]);
  assert.equal(orbit.chronology.unknownCount, 2);
  assert.equal(orbit.chronologyEdges.length, 1);
  for (const edge of orbit.chronologyEdges) {
    assert.ok(!forbidden.has(edge.source));
    assert.ok(!forbidden.has(edge.target));
  }
  assert.deepEqual(orbit.chronology.orderedIds.slice(-2).sort(), [messages[4].id, messages[5].id].sort());
});

test("shared evidence gets one rank, one position and no duplicate cross-sector time edges", () => {
  const payload = timedFixture(3, 2);
  payload.nodes.find((node) => node.id === "work:1").data.evidenceMessageIds.push("m:0:1");
  const sharedId = "message:m:0:1";
  const orbit = buildWorkstreamOrbit(payload);
  assert.equal(orbit.chronology.total, 6);
  assert.equal(orbit.chronology.orderedIds.filter((id) => id === sharedId).length, 1);
  assert.deepEqual(orbit.owners.get(sharedId), ["work:0", "work:1"]);
  for (const edge of orbit.chronologyEdges.filter((item) => item.source === sharedId || item.target === sharedId)) {
    assert.equal(edge.workstreamId, "work:0");
  }
  const reversed = buildWorkstreamOrbit({ ...payload, nodes: [...payload.nodes].reverse() });
  for (const node of payload.nodes) assert.deepEqual(reversed.positions.get(node.id), orbit.positions.get(node.id));
});

test("unassigned evidence stays on a separate outer row and has no asserted time trajectory", () => {
  const payload = timedFixture(12, 3);
  const orphan = message("orphan", "2026-09-09T15:00:00Z");
  payload.nodes.push(orphan);
  const orbit = buildWorkstreamOrbit(payload);
  const assignedRadius = Math.max(...payload.nodes.filter((node) => node.kind === "message" && node.id !== orphan.id)
    .map((node) => orbit.positions.get(node.id).radius));
  assert.ok(orbit.positions.get(orphan.id).radius >= assignedRadius + 128);
  assert.ok(orbit.chronologyEdges.every((edge) => edge.source !== orphan.id && edge.target !== orphan.id));
});
