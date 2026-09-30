// Pure geometry and selection helpers: no API calls and no semantic inference.
export const FRONTEND_VERSION = "20260911-4";
export const PROJECTION_VERSION = "workstreams-1";
export const WORKSTREAM_CARD_SIZE = [340, 236];

// The 46 px marker, numbered badge and an 86 px / two-line time label form
// an approximately 86 x 86 px upright envelope. A 128 px chord clears that
// envelope at diagonal angles too; arc-length spacing alone would not.
const EVIDENCE_MIN_CHORD = 128;
const EVIDENCE_ROW_GAP = 132;

function compareIds(left, right) {
  return left < right ? -1 : left > right ? 1 : 0;
}

function parseRecordedTime(value) {
  if (value === null || value === undefined || value === "") return { problem: "missing" };
  if (typeof value !== "string") return { problem: "invalid" };
  const text = value.trim();
  if (!text) return { problem: "missing" };
  // Do not let Date.parse guess a locale, normalize impossible calendar dates,
  // or interpret a zone-less timestamp using the browser's current time zone.
  const match = /^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?([Zz]|[+-]\d{2}:\d{2})?$/.exec(text);
  if (!match) return { problem: "invalid" };
  const [, rawYear, rawMonth, rawDay, rawHour, rawMinute, rawSecond, fraction = "", zone] = match;
  const [year, month, day, hour, minute, second] = [rawYear, rawMonth, rawDay, rawHour, rawMinute, rawSecond].map(Number);
  const calendar = new Date(0);
  calendar.setUTCFullYear(year, month - 1, day);
  calendar.setUTCHours(hour, minute, second, 0);
  if (calendar.getUTCFullYear() !== year || calendar.getUTCMonth() !== month - 1
      || calendar.getUTCDate() !== day || calendar.getUTCHours() !== hour
      || calendar.getUTCMinutes() !== minute || calendar.getUTCSeconds() !== second) {
    return { problem: "invalid" };
  }
  if (!zone) return { problem: "timezone" };
  let offsetMinutes = 0;
  if (!/^[Zz]$/.test(zone)) {
    const offsetHours = Number(zone.slice(1, 3));
    const offsetRemainder = Number(zone.slice(4, 6));
    if (offsetHours > 23 || offsetRemainder > 59) return { problem: "invalid" };
    offsetMinutes = (offsetHours * 60 + offsetRemainder) * (zone[0] === "+" ? 1 : -1);
  }
  // Retain sub-millisecond precision where JS numbers permit it. Labels may
  // hide fractions, but distinct recorded instants need not become fake ties.
  const timeMs = calendar.getTime() + Number(`0.${fraction || "0"}`) * 1000 - offsetMinutes * 60_000;
  return Number.isFinite(timeMs) ? { timeMs, fraction } : { problem: "invalid" };
}

const two = (value) => String(value).padStart(2, "0");
const localDay = (date) => `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;

function formattedRecordedTime(parsed, { multipleDays, multipleYears }) {
  const date = new Date(parsed.timeMs);
  const year = String(date.getFullYear()).padStart(4, "0");
  const monthDay = `${two(date.getMonth() + 1)}/${two(date.getDate())}`;
  const time = `${two(date.getHours())}:${two(date.getMinutes())}:${two(date.getSeconds())}`;
  const offset = -date.getTimezoneOffset();
  const zone = `UTC${offset < 0 ? "-" : "+"}${two(Math.floor(Math.abs(offset) / 60))}:${two(Math.abs(offset) % 60)}`;
  return {
    shortTime: multipleYears ? `${year.slice(-2)}/${monthDay}\n${time}`
      : multipleDays ? `${monthDay}\n${time}` : time,
    fullTime: `${year}/${monthDay} ${time}${parsed.fraction ? `.${parsed.fraction}` : ""} ${zone}`,
  };
}

export function buildEvidenceChronology(payload) {
  // These ranks refer ONLY to currently visible evidence, not to the original
  // group's message numbers. Shared evidence is one graph node and one rank.
  // Competition ranking (1, 1, 3) gives equal instants the same rank. ID order
  // is merely deterministic placement within ties, never an inferred sequence.
  const unique = new Map();
  for (const node of payload.nodes || []) {
    if (node.kind === "message" && !unique.has(node.id)) unique.set(node.id, node);
  }
  const parsed = [...unique.values()].map((node) => ({ id: node.id, ...parseRecordedTime(node.data?.timestamp) }));
  const known = parsed.filter((item) => !item.problem)
    .sort((a, b) => a.timeMs - b.timeMs || compareIds(a.id, b.id));
  const unknown = parsed.filter((item) => item.problem).sort((a, b) => compareIds(a.id, b.id));
  const days = new Set(known.map((item) => localDay(new Date(item.timeMs))));
  const years = new Set(known.map((item) => new Date(item.timeMs).getFullYear()));
  const counts = new Map();
  for (const item of known) counts.set(item.timeMs, (counts.get(item.timeMs) || 0) + 1);
  const byId = new Map();
  let ordinal = 0;
  known.forEach((item, index) => {
    if (index === 0 || item.timeMs !== known[index - 1].timeMs) ordinal = index + 1;
    const tied = counts.get(item.timeMs) > 1;
    byId.set(item.id, {
      ordinal, timeMs: item.timeMs, tied,
      ...formattedRecordedTime(item, { multipleDays: days.size > 1, multipleYears: years.size > 1 }),
      orderLabel: `当前可见证据 #${ordinal}${tied ? " · 同刻并列，先后未记录" : ""}`,
    });
  });
  const problems = { missing: "时间未记录", timezone: "时区未记录", invalid: "时间无效" };
  for (const item of unknown) {
    const label = problems[item.problem];
    byId.set(item.id, {
      ordinal: null, timeMs: null, tied: false, shortTime: label,
      fullTime: `${label}，无法确定发言先后`, orderLabel: "先后待定",
    });
  }
  return { byId, unknownCount: unknown.length, total: unique.size,
    orderedIds: [...known, ...unknown].map((item) => item.id) };
}

export function topicGroups(nodes) {
  const groups = new Map();
  for (const node of nodes.filter((item) => item.kind === "workstream")) {
    const id = String(node.data?.topicId || node.id);
    if (!groups.has(id)) groups.set(id, { id, label: node.data?.topicLabel || node.label, nodes: [] });
    groups.get(id).nodes.push(node);
  }
  return [...groups.values()].sort((a, b) => a.id.localeCompare(b.id)).map((group) => ({
    ...group, nodes: group.nodes.sort((a, b) => a.id.localeCompare(b.id)),
  }));
}

export function evidenceOwners(payload) {
  const owners = new Map();
  for (const node of [...(payload.nodes || [])].sort((a, b) => a.id.localeCompare(b.id))) {
    if (node.kind !== "workstream") continue;
    for (const id of node.data?.evidenceMessageIds || []) {
      if (!owners.has(String(id))) owners.set(String(id), []);
      owners.get(String(id)).push(node.id);
    }
  }
  // Message ids in the graph may have a namespaced node id; match the record id.
  for (const node of payload.nodes || []) {
    if (node.kind !== "message") continue;
    const id = String(node.recordRef?.id || node.data?.messageId || node.id);
    if (owners.has(id)) owners.set(node.id, owners.get(id));
  }
  for (const edge of payload.relationEdges || []) {
    if (edge.kind !== "evidence_for") continue;
    const source = (payload.nodes || []).find((node) => node.id === edge.source);
    const messageId = source?.kind === "message" ? edge.source : edge.target;
    const workId = source?.kind === "message" ? edge.target : edge.source;
    if (!owners.has(messageId)) owners.set(messageId, []);
    if (!owners.get(messageId).includes(workId)) owners.get(messageId).push(workId);
  }
  return owners;
}

export function buildWorkstreamOrbit(payload) {
  const nodes = payload.nodes || [];
  const groups = topicGroups(nodes);
  const count = groups.reduce((sum, group) => sum + group.nodes.length, 0);
  // A chord longer than the card diagonal keeps neighbouring cards apart at
  // every angle. Evidence never changes the inner positions.
  const cardDiagonal = Math.hypot(...WORKSTREAM_CARD_SIZE);
  const innerRadius = Math.max(350, count > 1 ? (cardDiagonal + 28) / (2 * Math.sin(Math.PI / count)) : 350);
  const firstOuterRadius = innerRadius + cardDiagonal / 2 + 105;
  const positions = new Map();
  const sectors = [];
  const allocations = new Map();
  const root = nodes.find((node) => node.kind === "group");
  if (root) positions.set(root.id, { x: 0, y: 0, radius: 0, angle: 0 });
  let offset = 0;
  groups.forEach((group, topicIndex) => {
    const span = (Math.PI * 2 * group.nodes.length) / Math.max(1, count);
    const startAngle = -Math.PI / 2 + offset;
    sectors.push({ topicId: group.id, label: group.label, startAngle, endAngle: startAngle + span });
    group.nodes.forEach((node, index) => {
      const nodeSpan = span / group.nodes.length;
      const angle = startAngle + nodeSpan * (index + 0.5);
      positions.set(node.id, polar(innerRadius, angle, topicIndex));
      allocations.set(node.id, { angle, span: nodeSpan, topicIndex });
    });
    offset += span;
  });
  const owners = evidenceOwners(payload);
  const chronology = buildEvidenceChronology(payload);
  const chronologyOrder = new Map(chronology.orderedIds.map((id, index) => [id, index]));
  const chronologyEdges = [];
  const groupedEvidence = new Map();
  const unassigned = [];
  for (const node of nodes.filter((item) => item.kind === "message")) {
    const workId = (owners.get(node.id) || []).find((id) => allocations.has(id));
    if (!workId) { unassigned.push(node); continue; }
    if (!groupedEvidence.has(workId)) groupedEvidence.set(workId, []);
    groupedEvidence.get(workId).push(node);
  }
  let outerRadius = firstOuterRadius;
  const placeEvidence = (messages, allocation, workstreamId = null, baseRadius = firstOuterRadius) => {
    const safeSpan = Math.max(Number.EPSILON, Math.min(allocation.span * 0.74, Math.PI * 1.55));
    // Chord = 2r sin(angle / 2), not r * angle; reserve the full label envelope.
    const minimumAngle = 2 * Math.asin(Math.min(1, EVIDENCE_MIN_CHORD / (2 * baseRadius)));
    const slotsPerRow = Math.max(1, Math.floor(safeSpan / minimumAngle));
    const ordered = [...messages].sort((a, b) => chronologyOrder.get(a.id) - chronologyOrder.get(b.id));
    ordered.forEach((node, index) => {
      const row = Math.floor(index / slotsPerRow);
      const rowCount = Math.min(slotsPerRow, messages.length - row * slotsPerRow);
      const radius = baseRadius + row * EVIDENCE_ROW_GAP;
      const angle = allocation.angle + ((index % slotsPerRow + 0.5) / rowCount - 0.5) * safeSpan;
      positions.set(node.id, { ...polar(radius, angle, allocation.topicIndex), evidenceRow: row });
      outerRadius = Math.max(outerRadius, radius);
    });
    if (!workstreamId) return; // Unassigned evidence has no asserted discussion trajectory.
    for (let index = 1; index < ordered.length; index += 1) {
      const previous = ordered[index - 1];
      const current = ordered[index];
      const left = chronology.byId.get(previous.id);
      const right = chronology.byId.get(current.id);
      const start = positions.get(previous.id);
      const end = positions.get(current.id);
      if (start.evidenceRow !== end.evidenceRow || left.timeMs === null || right.timeMs === null
          || left.tied || right.tied || left.timeMs >= right.timeMs) continue;
      const halfAngle = (end.angle - start.angle) / 2;
      const midAngle = (end.angle + start.angle) / 2;
      // The intersection of the two outward tangent rays gives a quadratic
      // arc wholly outside the evidence radius. A straight chord can cut
      // through the intent ring, particularly in one-track/two-message views.
      const controlRadius = start.radius / Math.cos(halfAngle) + 12;
      chronologyEdges.push({
        id: `evidence-time:${encodeURIComponent(workstreamId)}:${encodeURIComponent(previous.id)}:${encodeURIComponent(current.id)}`,
        source: previous.id, target: current.id, kind: "evidence_chronology", workstreamId,
        controlPoint: [controlRadius * Math.cos(midAngle), controlRadius * Math.sin(midAngle)],
      });
    }
  };
  for (const [workId, messages] of groupedEvidence) placeEvidence(messages, allocations.get(workId), workId);
  if (unassigned.length) {
    const baseRadius = groupedEvidence.size ? outerRadius + EVIDENCE_ROW_GAP : firstOuterRadius;
    placeEvidence(unassigned, { angle: -Math.PI / 2, span: Math.PI * 2, topicIndex: -1 }, null, baseRadius);
  }
  return { positions, sectors, innerRadius, outerRadius, owners, chronology, chronologyEdges };
}

function polar(radius, angle, topicIndex) {
  return { x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, radius, angle, topicIndex };
}

export function workstreamFocusIds(payload, workstreamId) {
  if (!workstreamId) return null;
  const ids = new Set([workstreamId, payload.rootId]);
  const owners = evidenceOwners(payload);
  for (const node of payload.nodes || []) {
    if (node.kind === "message" && owners.get(node.id)?.includes(workstreamId)) ids.add(node.id);
  }
  for (const edge of payload.relationEdges || []) {
    if (!["depends_on", "blocks", "blocked_by"].includes(edge.kind)) continue;
    if (edge.source === workstreamId) ids.add(edge.target);
    if (edge.target === workstreamId) ids.add(edge.source);
  }
  return ids;
}

export function resolveSelectedNode(payload, selectedId, previousNode) {
  const found = payload.nodes.find((node) => node.id === selectedId);
  if (found) return found;
  if (previousNode?.kind !== "message") return null;
  const recordId = String(previousNode.recordRef?.id || previousNode.data?.messageId || previousNode.id);
  for (const node of payload.nodes) {
    const evidence = (node.data?.evidence || []).find((item) => String(item.id) === recordId);
    if (evidence) return { ...previousNode, data: { ...previousNode.data, ...evidence } };
  }
  return null;
}
