import { replayCheckpoint, replayStops, adjacentReplayStop, replayTopics } from "./replay-navigation.js?v=20260914-1";

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const names = { summary: "讨论结论", next_step: "下一步", progress: "业务进展", gate: "放行条件" };
const reasons = { business_observation_requires_work_authority: "发言人缺少这条任务的状态变更权限", business_progress_conflicts_with_active_workstream_gate: "新进展与尚未解除的整体放行条件冲突" };
let cases = [], selected = 0, step = 0, timer = null, sourceId = "", loading = false, readinessTimer = null, requestId = 0;
let bridgeReady = false, mapStarted = false, bootRequestId = "", sentRequestId = "", pendingFrame = null, scrubTimer = null;
let navigationMode = "key", topic = "", reviewRevision = 0;
const stops = () => replayStops(cases[selected]?.frames || [], { mode: navigationMode, topic });
function renderNavigation() {
  const available = stops();
  $("previous").disabled = adjacentReplayStop(available, step, -1) === undefined;
  $("next").disabled = adjacentReplayStop(available, step, 1) === undefined;
  $("play").disabled = !available.length;
  $("checkpoint").innerHTML = `${!available.includes(step) ? `<option value="${step}">第 ${step + 1} 句 · 当前非筛选停点</option>` : ""}` + available.map(index =>
    `<option value="${index}">第 ${index + 1} 句 · ${esc(replayCheckpoint(cases[selected].frames[index]) || "普通跟进")}</option>`).join("");
  $("checkpoint").value = String(step);
  $("navigationHint").textContent = `${available.length} 个${navigationMode === "key" ? "变化" : "逐句"}停点${topic ? " · 限所选议题的记录变化，失败/专用流程仍保留" : ""}。进度条仍可查看每一句。`;
}
async function loadRecordReview() {
  const current = cases[selected], frame = current?.frames[step];
  if (!frame || !$("recordReview").open) return;
  const revision = ++reviewRevision;
  $("reviewContent").textContent = "正在读取相邻记录…";
  try {
    const response = await fetch(`/api/v1/groups/${encodeURIComponent(frame.groupKey)}/replay-review?${new URLSearchParams({ expectedSourceId: sourceId })}`);
    if (!response.ok) throw new Error("此帧的前后对照暂不可用；原话和脑图仍可查看。");
    const review = await response.json();
    if (revision !== reviewRevision) return;
    if (review.sourceId !== sourceId || review.groupKey !== frame.groupKey || review.caseId !== current.id || review.turn !== frame.turn || review.messageId !== frame.message.id)
      throw new Error("对照记录与当前帧不一致，已停止展示。");
    const statusNames = { active: "进行中", blocked: "已标记受阻", completed: "已完成", cancelled: "已取消", proposed: "已提出", pending: "待处理" };
    const value = (item, field) => item === null ? "未记录" : field === "status" && statusNames[item] ? statusNames[item]
      : Array.isArray(item) ? item.join("；") || "空列表" : String(item);
    $("reviewContent").innerHTML = `<p class="footnote">${esc(review.note)}</p>` + (review.changes.map(change => `<article class="review-change"><strong>${esc(change.title)}</strong>${change.fields.map(field =>
      `<div><small>${esc(field.label)}</small><p><span>之前</span>${esc(value(field.before, field.field))}</p><p><span>现在</span>${esc(value(field.after, field.field))}</p></div>`).join("")}</article>`).join("") || "<p>本句未改变所比较的任务阅读字段。</p>");
  } catch (error) { if (revision === reviewRevision) $("reviewContent").textContent = error.message; }
}
function pause() { clearInterval(timer); timer = null; $("play").textContent = "自动播放"; }
function sendFrame() {
  if (!bridgeReady || !pendingFrame || sentRequestId === pendingFrame.requestId) return;
  sentRequestId = pendingFrame.requestId;
  $("map").contentWindow.postMessage({ type: "gm-visualization-frame", ...pendingFrame }, window.location.origin);
}
function rememberBookmark() {
  const current = cases[selected];
  const frame = current.frames[step];
  const bookmark = new URLSearchParams(window.location.search);
  bookmark.set("case", current.id);
  bookmark.set("turn", String(frame.turn));
  bookmark.set("mode", navigationMode);
  if (topic) bookmark.set("topic", topic); else bookmark.delete("topic");
  window.history.replaceState(null, "", `${window.location.pathname}?${bookmark}`);
}
function render() {
  clearTimeout(scrubTimer);
  const current = cases[selected];
  if (!current?.frames.length) return;
  const frame = current.frames[step];
  reviewRevision++;
  $("reviewContent").textContent = "展开后对照上一句与当前句保存的任务记录。";
  if ($("recordReview").open) loadRecordReview();
  rememberBookmark();
  const historical = frame.recordingKind === "historical_receipts";
  $("provenance").textContent = historical
    ? "合成口语对话 · 原运行快照 · 当前版本重绘 · 只读回放，不调用模型或执行任务"
    : "合成口语对话 · 真实模型录制 · 只读回放，播放不会调用模型或执行任务";
  $("checksTitle").textContent = historical ? "这一刻的任务记录变化" : "这一句的核对结果";
  $("replayNotes").textContent = historical
    ? "直接复用当时保存的快照，没有重新识别。原运行包含批量上下文，不等同于严格逐句在线识别测评；此处比较历史任务记录，不冒充新版业务事实事件或准确率评分。"
    : "“识别、接受、展示”分别记录。当前状态可能来自前文，不能把三列直接相减当成准确率。标注尚未经人工审核；右侧原图支持点卡片、查看证据和历史。";
  $("step").max = current.frames.length - 1;
  $("step").value = step;
  $("position").textContent = `${step + 1} / ${current.frames.length}`;
  renderNavigation();
  $("author").textContent = `${frame.message.author} · ${new Date(frame.message.timestamp).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false })}`;
  $("message").textContent = frame.message.text;
  $("status").textContent = frame.error ? `本句识别失败：${frame.error}；画布保留已接受状态。` : `本句使用 ${frame.physicalCalls} 次模型请求 · ${(frame.latencyMs / 1000).toFixed(1)} 秒（录制时）`;
  if (historical) {
    const batch = frame.archive?.processingBatch;
    $("status").textContent = `历史快照 · 本次新增模型请求 0${batch ? ` · 原批次内 ${batch.batchIndex + 1}/${batch.batchSize}` : ""}${frame.error ? " · 原识别记录存在失败，请核对" : ""}`;
    if (frame.archive?.processingKind === "special_scenario_clarification") {
      $("status").textContent += " · 专用流程待补充，不是普通意图识别结果";
      $("replayNotes").textContent += ` ${frame.archive.processingNote}`;
    }
  }
  $("checks").innerHTML = frame.checks.length ? frame.checks.map(check => `<div class="check"><strong>${esc(names[check.field] || check.field)}</strong>
    ${[["proposed", "模型识别"], ["accepted", "系统接受"], ["displayed", "脑图展示"]].map(([key, name]) => `<span class="${check[key] ? "" : "miss"}">${name} ${check[key] ? "✓" : "未命中"}</span>`).join("")}
    ${check.operation ? `<p>显式操作 ${esc(check.operation)}：模型 ${check.operationProposed ? "已提出" : "未提出"} · 系统 ${check.operationAccepted ? "已记录" : "未记录"}</p>` : ""}
    ${(check.acceptanceVerdict?.reason_codes || []).map(reason => `<p>${esc(reasons[reason] || reason)}</p>`).join("")}</div>`).join("") : "<p class='footnote'>本句未设独立标注检查点，可以观察画布与前一刻的差异。</p>";
  if (historical) {
    const changes = frame.archive?.sourceRecordChanges || [];
    const operations = { created: "新增记录", updated: "记录更新", removed: "记录移除" };
    $("checks").innerHTML = changes.length ? changes.map(change =>
      `<div class="check"><strong>${esc(change.title)}</strong><span>${esc(operations[change.operation] || "记录变化")}</span></div>`).join("")
      : "<p class='footnote'>本句没有改变已保存的任务记录。原话仍会出现在外环，不据此补造意图。</p>";
  }
  $("transcript").innerHTML = current.frames.slice(0, step + 1).map(f => `<li><strong>${esc(f.message.author)}</strong> ${esc(f.message.text)}</li>`).join("");
  requestId++;
  const params = new URLSearchParams({ view: "map", groupKey: frame.groupKey, sourceId, scope: "all", layout: "orbit", includeEvidence: "true", projection: "1.4",
    replayFrame: "true", replayTurn: String(frame.turn), replayMessageId: frame.message.id, replayRequestId: String(requestId) });
  const url = `/agent-tasks?${params}`;
  $("open").href = url;
  loading = true;
  $("map").setAttribute("aria-busy", "true");
  $("map").style.pointerEvents = "none";
  $("retryMap").hidden = true;
  // Keep the last confirmed frame and its caption until the new ACK arrives.
  // Do not blank the canvas or announce transient drawing steps.
  pendingFrame = { groupKey: frame.groupKey, sourceId, turn: frame.turn, messageId: frame.message.id, requestId: String(requestId) };
  clearTimeout(readinessTimer);
  readinessTimer = setTimeout(() => {
    if (loading) { pause(); $("retryMap").hidden = false; $("mapStatus").dataset.state = "error";
      $("mapStatus").textContent = "当前环图未完成同步，已暂停播放。请重试或单独打开脑图查看错误。"; }
  }, 30000);
  if (!mapStarted) {
    mapStarted = true;
    sentRequestId = String(requestId);
    bootRequestId = sentRequestId;
    $("map").src = url;
  } else sendFrame();
}
window.addEventListener("message", event => {
  if (event.origin !== window.location.origin || event.source !== $("map").contentWindow || event.data?.sourceId !== sourceId) return;
  if (event.data.type === "gm-visualization-bridge-ready") {
    if (event.data.requestId === bootRequestId) { bridgeReady = true; sendFrame(); }
    return;
  }
  if (!loading && event.data?.type !== "gm-visualization-ready") return;
  if (event.data?.type === "gm-visualization-error" && event.data.requestId === String(requestId)) {
    clearTimeout(readinessTimer); pause(); $("retryMap").hidden = false;
    $("mapStatus").dataset.state = "error";
    $("mapStatus").textContent = "本次切换未完成，画面未确认为当前句。请重试环图。";
    return;
  }
  if (event.origin === window.location.origin && event.source === $("map").contentWindow &&
      event.data?.type === "gm-visualization-ready" && event.data.groupKey === cases[selected]?.frames[step]?.groupKey &&
      event.data.sourceId === sourceId && event.data.requestId === String(requestId) && event.data.stateToken &&
      event.data.replay?.turn === cases[selected].frames[step].turn && event.data.replay.messageId === cases[selected].frames[step].message.id) {
    clearTimeout(readinessTimer);
    if (event.data.renderMode !== "g6") { pause(); $("retryMap").hidden = false; $("mapStatus").dataset.state = "error";
      $("mapStatus").textContent = "环图绘制失败，当前为文字降级视图。请重试。"; return; }
    loading = false;
    $("map").setAttribute("aria-busy", "false");
    $("map").style.pointerEvents = "";
    const replay = event.data.replay;
    const changeSummary = replay.changeBasis === "saved_task_records"
      ? replay.historicalRecordChangeCount ? `${replay.historicalRecordChangeCount} 条历史任务记录有变化。` : "本句未改变已保存的任务记录。"
      : replay.updatedWorkstreamIds.length ? `${replay.updatedWorkstreamIds.length} 条意图状态有更新。` : "本句未形成已接受的业务状态变化，内环保留原状态。";
    $("mapStatus").dataset.state = "ready";
    $("mapStatus").textContent = `环图已到第 ${replay.turn} 句 · 已显示 ${replay.visibleTranscriptCount} 条发言${replay.collapsedTranscriptCount ? `（另 ${replay.collapsedTranscriptCount} 条已收起，可选全部原话）` : ""}${replay.omittedTranscriptCount ? `（另 ${replay.omittedTranscriptCount} 条受显示上限影响）` : ""} · ${replay.currentMessageAvailable ? "本句已高亮" : "本句原话不可用"}。${changeSummary}`;
  }
});
// An explicit recovery may rebuild a failed renderer; ordinary playback never
// reloads this page. This also recovers a draw promise that failed to settle.
$("retryMap").addEventListener("click", () => { pause(); mapStarted = false; bridgeReady = false; render(); });
function move(direction) { pause(); const target = adjacentReplayStop(stops(), step, direction); if (target !== undefined) { step = target; render(); } }
$("previous").addEventListener("click", () => move(-1));
$("next").addEventListener("click", () => move(1));
$("step").addEventListener("input", event => {
  pause(); step = Number(event.target.value); clearTimeout(scrubTimer);
  scrubTimer = setTimeout(render, 100);
});
function renderTopics() {
  const topics = replayTopics(cases[selected].frames);
  $("replayTopic").innerHTML = '<option value="">全部议题</option>' + topics.map(item => `<option value="${esc(item.id)}">${esc(item.title)}</option>`).join("");
  $("replayTopic").value = topic;
  $("replayTopic").disabled = !topics.length;
}
$("case").addEventListener("change", event => { pause(); selected = Number(event.target.value); step = 0; topic = ""; renderTopics(); render(); });
$("replayMode").addEventListener("change", event => { pause(); navigationMode = event.target.value === "all" ? "all" : "key"; renderNavigation(); rememberBookmark(); });
$("replayTopic").addEventListener("change", event => { pause(); topic = event.target.value; renderNavigation(); rememberBookmark(); });
$("checkpoint").addEventListener("change", event => { pause(); step = Number(event.target.value); render(); });
$("recordReview").addEventListener("toggle", () => { if ($("recordReview").open) loadRecordReview(); else reviewRevision++; });
$("play").addEventListener("click", () => {
  if (timer) { pause(); return; }
  if (!cases.length || !stops().length) return;
  if (adjacentReplayStop(stops(), step, 1) === undefined) { step = stops()[0]; render(); }
  $("play").textContent = "暂停";
  timer = setInterval(() => { if (loading) return; const target = adjacentReplayStop(stops(), step, 1); if (target === undefined) { pause(); return; } step = target; render(); }, 6000);
});
document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); });
try {
  const response = await fetch("/api/v1/visualization/replay");
  if (!response.ok) throw new Error("这个数据源没有逐句回放记录，请使用独立回放地址。");
  const data = await response.json();
  cases = data.cases; sourceId = data.sourceId;
  if (!cases.length) throw new Error("回放记录为空。");
  $("case").innerHTML = cases.map((item, index) => `<option value="${index}">${esc(item.title)}</option>`).join("");
  const params = new URLSearchParams(window.location.search);
  const requestedCase = params.get("case");
  selected = requestedCase ? cases.findIndex(item => item.id === requestedCase) : Math.max(0, cases.findIndex(item => item.id === "hc_historical"));
  if (selected < 0) throw new Error("未找到链接指定的回放案例，请去掉 case 参数后从选择栏选择。");
  if (params.has("turn")) {
    const turn = Number(params.get("turn"));
    if (!Number.isInteger(turn) || turn < 1 || turn > cases[selected].frames.length) throw new Error("链接中的回放句数超出此案例范围。");
    step = turn - 1;
  }
  $("case").value = String(selected);
  navigationMode = params.get("mode") === "all" ? "all" : "key";
  topic = params.get("topic") || "";
  if (topic && !replayTopics(cases[selected].frames).some(item => item.id === topic)) throw new Error("链接中的议题不属于当前案例。");
  $("replayMode").value = navigationMode;
  renderTopics();
  render();
} catch (error) {
  $("status").textContent = error.message;
  for (const id of ["play", "next", "previous", "step", "case", "replayMode", "replayTopic", "checkpoint"]) $(id).disabled = true;
}
