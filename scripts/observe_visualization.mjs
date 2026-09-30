/**
 * Observe the real frontend read model and orbit layout without a browser.
 * No gold labels, classification, browser font measurements, viewport simulation,
 * or network/database access belong here. Text layout uses the production
 * helper's conservative headless width estimates, not rendered screen pixels.
 * Timings are helper CPU/wall timings,
 * not browser paint, interaction, or end-user latency measurements.
 *
 * CLI: node --experimental-default-type=module scripts/observe_visualization.mjs
 * Input: JSON [{ id: "opaque-checkpoint-id", graph: <actual state graph> }]
 * Output: JSON observations on stdout; failures only on stderr, with exit 1.
 */
import { performance } from "node:perf_hooks";
import { pathToFileURL } from "node:url";
import { buildWorkstreamBrief, buildWorkstreamCardContent } from "../web/workstream-brief.js";
import { buildWorkstreamOrbit, WORKSTREAM_CARD_SIZE } from "../web/workstream-layout.js";
import { layoutCardText } from "../web-src/workstream-card.js";

const MEASUREMENT_SCOPE = "frontend_read_model_and_orbit_geometry";
// The production renderer draws evidence as 46-pixel-diameter circles. This
// only tests model-space ring clearance; it says nothing about text clipping.
const EVIDENCE_RADIUS = 23;

function validateGraph(graph, index) {
  if (!graph || !Array.isArray(graph.nodes)) throw new TypeError(`Item ${index}: graph.nodes must be an array.`);
  const ids = new Set();
  for (const node of graph.nodes) {
    if (!node || typeof node.id !== "string" || !node.id || typeof node.kind !== "string") {
      throw new TypeError(`Item ${index}: each node needs a string id and kind.`);
    }
    if (ids.has(node.id)) throw new TypeError(`Item ${index}: duplicate node id.`);
    ids.add(node.id);
  }
  for (const field of ["layoutEdges", "relationEdges"]) {
    if (graph[field] !== undefined && !Array.isArray(graph[field])) {
      throw new TypeError(`Item ${index}: graph.${field} must be an array.`);
    }
    for (const edge of graph[field] || []) {
      if (!edge || typeof edge.id !== "string" || !edge.id || typeof edge.source !== "string" || typeof edge.target !== "string") {
        throw new TypeError(`Item ${index}: each edge needs string id, source, and target fields.`);
      }
    }
  }
}

function positionFor(orbit, node) {
  const position = orbit.positions.get(node.id);
  if (!position || !Number.isFinite(position.x) || !Number.isFinite(position.y)) {
    throw new Error("Orbit layout did not produce a finite position for every measured node.");
  }
  return position;
}

// Exported separately so regression tests can prove that the detector catches
// deliberate collisions and ring violations, not merely always returns [].
export function measureOrbitGeometry(graph, orbit) {
  if (!Number.isFinite(orbit.innerRadius) || orbit.innerRadius < 0) {
    throw new Error("Orbit layout returned an invalid inner radius.");
  }
  const workstreams = graph.nodes.filter((node) => node.kind === "workstream");
  const evidence = graph.nodes.filter((node) => node.kind === "message");
  const [width, height] = WORKSTREAM_CARD_SIZE;
  const cardOverlapPairs = [];
  for (let i = 0; i < workstreams.length; i += 1) {
    const point = positionFor(orbit, workstreams[i]);
    for (const other of workstreams.slice(i + 1)) {
      const otherPoint = positionFor(orbit, other);
      // Boundary contact is not positive-area overlap.
      if (Math.abs(point.x - otherPoint.x) < width && Math.abs(point.y - otherPoint.y) < height) {
        cardOverlapPairs.push([workstreams[i].id, other.id]);
      }
    }
  }
  const evidenceInnerBoundary = orbit.innerRadius + Math.hypot(width, height) / 2 + EVIDENCE_RADIUS;
  const evidenceRingViolations = evidence.filter((node) => {
    const point = positionFor(orbit, node);
    // Strict radial separation: touching the inner envelope is a violation.
    return Math.hypot(point.x, point.y) <= evidenceInnerBoundary;
  }).map((node) => node.id);
  const nodeIds = new Set(graph.nodes.map((node) => node.id));
  const danglingEdges = [...new Set([...(graph.layoutEdges || []), ...(graph.relationEdges || [])]
    .filter((edge) => !nodeIds.has(edge.source) || !nodeIds.has(edge.target))
    .map((edge) => edge.id))];
  return {
    workstreamCount: workstreams.length,
    cardPairCount: workstreams.length > 1 ? workstreams.length * (workstreams.length - 1) / 2 : 0,
    cardOverlapPairs,
    evidenceCount: evidence.length,
    evidenceRingViolations,
    danglingEdges,
  };
}

export function observeGraphs(items) {
  if (!Array.isArray(items)) throw new TypeError("Input must be an array of checkpoint graph items.");
  const ids = new Set();
  return items.map((item, index) => {
    if (!item || typeof item.id !== "string" || !item.id) {
      throw new TypeError(`Item ${index}: id must be a nonempty opaque string.`);
    }
    if (ids.has(item.id)) throw new TypeError(`Item ${index}: duplicate checkpoint id.`);
    ids.add(item.id);
    validateGraph(item.graph, index);
    const briefStart = performance.now();
    const briefs = item.graph.nodes.filter((node) => node.kind === "workstream")
      .map((node) => ({ nodeId: node.id, brief: buildWorkstreamBrief(node) }));
    const briefMs = performance.now() - briefStart;
    const cardStart = performance.now();
    const cards = item.graph.nodes.filter((node) => node.kind === "workstream").map((node) => {
      const cardContent = buildWorkstreamCardContent(node);
      const summaryMaxLines = cardContent.attention ? 2 : 4;
      const summaryLines = layoutCardText(cardContent.summary, { width: 296, fontSize: 14, maxLines: summaryMaxLines });
      const attentionLines = layoutCardText(cardContent.attention, { width: 268, fontSize: 13, fontWeight: 500, maxLines: 2 });
      const glyphs = (value) => String(value || "").replace(/\s/gu, "");
      return { nodeId: node.id, cardContent,
        textLayout: { measurementScope: "headless_card_text_layout_proxy", zoomMode: "detail", fontMetrics: "conservative_headless_estimate",
          summaryLines, attentionLines, summaryMaxLines, attentionMaxLines: 2,
          summaryTruncated: glyphs(summaryLines.join("")) !== glyphs(cardContent.summary),
          attentionTruncated: glyphs(attentionLines.join("")) !== glyphs(cardContent.attention) } };
    });
    const cardMs = performance.now() - cardStart;
    const layoutStart = performance.now();
    const orbit = buildWorkstreamOrbit(item.graph);
    const layoutMs = performance.now() - layoutStart;
    return {
      id: item.id,
      measurementScope: MEASUREMENT_SCOPE,
      briefs,
      cards,
      geometry: measureOrbitGeometry(item.graph, orbit),
      timings: { briefMs, cardMs, layoutMs },
    };
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    process.stdin.setEncoding("utf8");
    let input = "";
    for await (const chunk of process.stdin) input += chunk;
    process.stdout.write(`${JSON.stringify(observeGraphs(JSON.parse(input)))}\n`);
  } catch (error) {
    process.stderr.write(`Visualization observation failed: ${error.message}\n`);
    process.exitCode = 1;
  }
}
