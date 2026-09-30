import { buildWorkstreamBrief } from "./workstream-brief.js?v=20260911-4";

const list = value => Array.isArray(value) ? value : [];
const closed = new Set(["resolved", "completed", "cancelled", "withdrawn", "superseded", "rejected"]);
export const PERSPECTIVE_LABELS = { all: "全群", related: "与我相关", owned: "我负责", participated: "我参与", watched: "我关注" };
export function readingMembers(payload) {
  return list(payload?.nodes?.find(node => node.kind === "group")?.data?.readingMembers);
}
export function perspectiveKey(payload, sourceId) {
  return JSON.stringify(["gm-reading-v1", sourceId, payload?.replay?.caseId || payload?.groupKey]);
}
export function loadPerspective(storage, key) {
  try {
    const raw = JSON.parse(storage?.getItem(key) || "null") || {};
    return { memberId: typeof raw.memberId === "string" ? raw.memberId : "",
      view: Object.hasOwn(PERSPECTIVE_LABELS, raw.view) ? raw.view : "all",
      watched: new Set(list(raw.watched).filter(id => typeof id === "string")) };
  } catch { return { memberId: "", view: "all", watched: new Set() }; }
}
export function savePerspective(storage, key, state) {
  try { if (!storage) return false; storage.setItem(key, JSON.stringify({ memberId: state.memberId, view: state.view, watched: [...state.watched] })); return true; }
  catch { return false; }
}
export function personalReading(payload, state) {
  const work = list(payload?.nodes).filter(node => node.kind === "workstream");
  const validMember = readingMembers(payload).some(member => member.id === state.memberId);
  const reasons = new Map(work.map(node => {
    const result = [];
    if (validMember && node.data?.ownerIdentity?.memberId === state.memberId) result.push("记录负责人");
    if (validMember && list(node.data?.participantMemberIds).includes(state.memberId)) result.push("记录参与者");
    if (validMember && list(node.data?.discussionMemberIds).includes(state.memberId)) result.push("有相关发言（不等于负责）");
    if (state.watched.has(node.id)) result.push("手动关注（本地）");
    return [node.id, result];
  }));
  const primary = new Set(work.filter(node => state.view === "all" ||
    (state.view === "watched" ? state.watched.has(node.id) : validMember &&
    (state.view === "owned" ? reasons.get(node.id).includes("记录负责人") : state.view === "participated"
      ? list(node.data?.discussionMemberIds).includes(state.memberId) || list(node.data?.participantMemberIds).includes(state.memberId)
      : reasons.get(node.id).length > 0))).map(node => node.id));
  const context = new Set();
  if (state.view !== "all") for (const node of work) for (const link of list(node.data?.dependencyLinks)) {
    if (!link.verified || link.status !== "active" || !link.evidenceAvailable || !work.some(item => item.id === link.targetWorkstreamId)) continue;
    if (primary.has(node.id) && !primary.has(link.targetWorkstreamId)) context.add(link.targetWorkstreamId);
    if (primary.has(link.targetWorkstreamId) && !primary.has(node.id)) context.add(node.id);
  }
  return { primary, context, reasons, validMember };
}

export function impactReading(node, payload) {
  const brief = buildWorkstreamBrief(node);
  const work = list(payload?.nodes).filter(item => item.kind === "workstream");
  const qualify = (link, owner, direction) => ({ ...link, direction,
    ownerWorkstreamId: owner.id,
    ownerLabel: owner.label,
    relatedId: direction === "upstream" ? link.targetWorkstreamId : owner.id,
    relatedLabel: direction === "upstream" ? link.targetLabel : owner.label,
    visible: work.some(item => item.id === (direction === "upstream" ? link.targetWorkstreamId : owner.id)),
    active: link.verified === true && link.status === "active" && link.evidenceAvailable === true && !owner.terminal });
  const upstream = list(node.data?.dependencyLinks).map(link => qualify(link, node, "upstream"));
  const downstream = work.flatMap(owner => list(owner.data?.dependencyLinks)
    .filter(link => link.targetWorkstreamId === node.id).map(link => qualify(link, owner, "downstream")));
  return { gates: brief.gates, closedGates: list(node.data?.businessState?.gates).filter(gate => closed.has(gate.status)),
    upstream, downstream, clues: brief.dependencies,
    note: "依赖方向表示‘这项工作需要哪项条件’，不代表当前不能开展其他阶段。未通过原话或状态核验的引用不用于影响高亮。" };
}

const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
export function impactSectionHtml(node, payload) {
  const impact = impactReading(node, payload);
  const sources = ids => list(ids).map(id => `<button type="button" class="brief-source-link" data-brief-evidence="${esc(id)}">查看依据 ↗</button>`).join("");
  const fields = (reason, waiting, release, scope) => `<dl class="impact-fields">${[["卡在哪里", reason], ["正在等什么", waiting], ["怎样才能继续", release], ["影响范围", scope]]
    .map(([label, value]) => `<div><dt>${label}</dt><dd>${esc(value || "尚未单独记录")}</dd></div>`).join("")}</dl>`;
  const relationships = (label, links) => links.length ? `<details class="impact-links" data-brief-fold="impact-${label}"><summary>${label} · ${links.length} 条</summary>${links.map(link => `<article>
    <strong>${esc(link.relatedLabel || "关联工作尚未找到")}</strong><span class="brief-source-tag">${link.active ? "有依据的有效依赖" : closed.has(link.status) ? "历史依赖（已结束）" : "依赖引用待核对"}</span>
    ${link.active ? fields(link.reason, link.waitingFor, link.releaseCondition, link.scope === "stage" ? `${link.ownerLabel} · 阶段：${link.stage || "名称未记录"}` : link.scope === "workstream" ? link.ownerLabel : "未标明阶段，不推断整体停滞") : '<p class="brief-caption">不据此认定当前受阻；缺少有效状态、原话或关联工作时，不画影响高亮。</p>'}
    ${link.active && link.visible ? `<button type="button" class="brief-source-link" data-impact-focus="${esc(link.id)}">在图中定位这条依赖</button>` : ""}
    ${link.targetTerminal && !closed.has(link.status) ? '<p class="brief-caption">关联工作已记录结束，但这条依赖未同步解除，需核对而非自动推断放行。</p>' : ""}
    ${link.visible ? `<button type="button" class="brief-source-link" data-change-workstream="${esc(link.relatedId)}">查看关联议题 ↗</button>` : '<p class="brief-caption">关联议题不在当前载入范围内；请切换全景范围核对。</p>'}
    ${link.direction === "upstream" && link.evidenceAvailable ? sources(link.evidenceMessageIds) : ""}</article>`).join("")}</details>` : "";
  return `<section class="impact-reading" aria-label="依赖与影响"><h3 class="brief-question">这项工作在等什么，会影响哪里？</h3>
    ${impact.gates.map(gate => `<article class="impact-gate">${fields(gate.reason, gate.waitingFor, gate.releaseCondition,
      gate.scope === "stage" ? `仅阶段：${gate.stage || "名称未记录"}` : "该工作轨迹（不等于 GM 执行）")}${sources(gate.evidenceIds)}</article>`).join("")}
    ${relationships("我依赖的工作", impact.upstream)}${relationships("依赖我的工作", impact.downstream)}
    ${!impact.gates.length && !impact.upstream.some(link => link.active) ? '<p class="brief-caption">尚无可核验的有效放行链，不能仅凭受阻标签推断原因或下游影响。</p>' : ""}
    ${impact.clues.length ? `<details data-brief-fold="impact-clues"><summary>待核对的依赖线索 · ${impact.clues.length} 条</summary><ul>${impact.clues.map(value => `<li>${esc(value)}</li>`).join("")}</ul><p class="brief-caption">沿用保存文字，未将文字相似或共同原话转成跨议题关系。是否仍有效，需要查看原话核对。</p></details>` : ""}
    ${impact.closedGates.length ? `<p class="brief-caption">${impact.closedGates.length} 项条件已结束，不作为当前放行要求。</p>` : ""}
    <p class="brief-caption">${impact.note}</p></section>`;
}
