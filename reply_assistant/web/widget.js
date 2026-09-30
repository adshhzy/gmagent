import { DraftController } from "./controller.mjs";
import { WorkspacePointers, textDifference } from "./workspace.mjs";

export function mountReplyAssistant({ composer, input, timeline, getContext, locateMessage, baseUrl = "/reply-assist", getHeaders = () => ({}), examples = true, onResult = () => {}, workspaceKey = "main" }) {
  const toolbar = composer.querySelector(".composer-toolbar");
  toolbar.classList.add("ra-toolbar");
  const css = document.createElement("link"); css.rel = "stylesheet"; css.href = `${baseUrl}/assets/widget.css`; document.head.append(css);
  const button = document.createElement("button"); button.type = "button"; button.className = "ra-launch";
  button.textContent = "✦ 智能辅助回复"; button.setAttribute("aria-expanded", "false"); toolbar.append(button);
  const webButton = document.createElement("button"); webButton.type = "button"; webButton.className = "ra-web-launch";
  webButton.textContent = "查资料后回复"; toolbar.append(webButton);
  const panel = document.createElement("section"); panel.className = "ra-panel"; panel.hidden = true;
  panel.setAttribute("aria-label", "私人智能辅助回复");
  panel.innerHTML = `<header><strong>智能辅助回复</strong><span>仅自己可见</span><button type="button" data-action="close" aria-label="关闭辅助回复">×</button></header>
    <div class="ra-controls"><label>方式 <select data-field="mode"><option value="polish">润色原稿</option><option value="compose">生成回复</option></select></label>
    <label class="ra-target-label">回复对象 <select data-field="targets" multiple size="2" aria-label="回复对象，可多选"></select></label></div>
    <label class="ra-instruction">表达要求 <input data-field="instruction" maxlength="2000" placeholder="例如：简短一点，暂不承诺交付时间"></label>
    <div class="ra-research-controls"><label><input type="checkbox" data-field="research"> 查资料后回复（按需联网）</label>
    <label data-field="refresh-label" hidden><input type="checkbox" data-field="refresh-research"> 重新检索，不复用资料</label></div>
    <p class="ra-research-note" data-field="research-note" hidden>检索词会发送给搜索服务；群聊全文不会直接发送。仅检索公开问题。</p>
    <details class="ra-requirements" open><summary>当前保留要求</summary><p>原稿和历次修改仍保留；这里可添加每轮都要遵守的要求。</p><ul data-field="requirements"></ul><div><input data-field="requirement-input" maxlength="500" placeholder="例如：保留测试通过的前提"><button type="button" data-action="requirement-add">添加要求</button></div></details>
    <label data-field="version-label" hidden>编辑历史 <select data-field="versions" aria-label="选择历史回复版本"></select></label>
    <div class="ra-adjust"><button type="button" data-instruction="更简短，保留全部条件和承诺强度">更简短</button><button type="button" data-instruction="表达自然一些，保留原意">自然一点</button><button type="button" data-instruction="更礼貌，保留原意，不添加承诺">更礼貌</button><button type="button" data-instruction="对比自然和正式两种风格，提供可选版本，保持事实、条件和承诺不变">对比风格</button><button type="button" data-action="add-points">补充要点</button><button type="button" data-action="new">开始新回复</button></div>
    <p data-field="status" class="ra-status" role="status" aria-live="polite"></p>
    <label data-field="variant-label" hidden>选择版本 <select data-field="variant"></select></label><p data-field="editor-note"></p>
    <p data-field="save-status" class="ra-save-status" aria-live="polite"></p><div data-field="draft" class="ra-draft" hidden></div>
    <details data-field="comparison" hidden><summary>查看原稿与当前版本差异</summary><div class="ra-compare"><pre data-field="before"></pre><pre data-field="after"></pre></div><div data-field="diff" class="ra-diff"></div></details>
    <details data-field="sources" hidden><summary>查看原消息依据</summary><div data-field="evidence"></div></details>
    <details data-field="web-sources" hidden><summary>查看外部资料与引用</summary><p data-field="web-status"></p><div data-field="web-evidence"></div></details>
    <footer><button type="button" data-action="run" class="ra-primary">生成建议</button><button type="button" data-action="insert" disabled>插入输入框</button><button type="button" data-action="undo" disabled>撤销插入</button><button type="button" data-action="cancel" hidden>停止</button></footer>`;
  toolbar.after(panel);
  const field = name => panel.querySelector(`[data-field="${name}"]`);
  const action = name => panel.querySelector(`[data-action="${name}"]`);
  const pointers = new WorkspacePointers(`reply-workspace-v1:${baseUrl}:${location.pathname}:${workspaceKey}`);
  const state = new DraftController(), composerId = pointers.composer();
  const pendingStatuses = new Set(["queued", "fetching", "planning", "searching", "generating", "validating"]);
  let active = null, output = null, ticket = null, selectedVariant = null, versions = [], requirements = [];
  let running = false, pendingRun = null, localSignature = "", atGeneration = "", inserted = null, pendingSent = null;
  let opening = null, saveQueue = Promise.resolve(), saveTimer = null, queuedSave = null, selectionQueue = Promise.resolve();
  let workspaceEpoch = 0, formRevision = 0, starting = null, inputDirty = false;
  const editedFields = new Set();
  const ctx = () => getContext();
  const scope = () => JSON.stringify([ctx().groupId, ctx().actorId]);
  state.switchScope(scope());
  const signature = () => JSON.stringify((ctx().messages || []).map(m => [m.id, m.text, m.timestamp, m.metadata]));
  const targets = () => [...field("targets").selectedOptions].map(o => o.value).filter(Boolean);
  const selectedProposal = () => output?.proposal?.variants?.find(v => v.id === selectedVariant) || output?.proposal;
  function headers(context = ctx()) { return { "Content-Type": "application/json", "X-Reply-Group": context.groupId || "", "X-Reply-Actor": context.actorId || "", ...getHeaders() }; }
  async function api(path, body, context = ctx(), method) {
    const response = await fetch(baseUrl + path, { method: method || (body === undefined ? "GET" : "POST"), credentials: "same-origin",
      headers: headers(context), body: body === undefined ? undefined : JSON.stringify(body) });
    const data = await response.json();
    if (!response.ok) { const error = new Error(data.message || (typeof data.detail === "string" ? data.detail : "辅助请求未完成")); error.code = data.code; throw error; }
    return data;
  }
  function status(text) { field("status").textContent = text; }
  function hideOutput() {
    output = null; selectedVariant = null; ticket = null;
    for (const name of ["draft", "sources", "web-sources", "comparison", "variant-label"]) field(name).hidden = true;
    field("draft").textContent = ""; field("editor-note").textContent = "";
    field("evidence").replaceChildren(); field("web-evidence").replaceChildren(); action("insert").disabled = true;
  }
  function busy(value) {
    running = value; action("run").disabled = value; action("cancel").hidden = !value;
    for (const name of ["mode", "targets", "research", "refresh-research", "versions", "variant", "requirement-input"]) field(name).disabled = value;
    action("requirement-add").disabled = value; webButton.disabled = value;
    panel.querySelectorAll("[data-instruction], [data-requirement-remove]").forEach(b => b.disabled = value);
    action("insert").disabled = value || !output?.proposal;
  }
  function refreshTargets(wanted = targets()) {
    const selected = new Set(wanted); field("targets").replaceChildren();
    for (const message of (ctx().messages || []).slice(-40)) {
      const option = document.createElement("option"); option.value = String(message.id);
      option.textContent = `${message.author || "成员"}：${(message.text || "").slice(0, 72)}`;
      option.selected = selected.has(option.value); selected.delete(option.value); field("targets").append(option);
    }
    for (const id of selected) {
      const option = document.createElement("option"); option.value = id; option.textContent = "已选历史消息"; option.selected = true; field("targets").append(option);
    }
  }
  function renderRequirements() {
    field("requirements").replaceChildren();
    requirements.forEach((text, index) => {
      const li = document.createElement("li"), span = document.createElement("span"), remove = document.createElement("button");
      span.textContent = text; remove.type = "button"; remove.textContent = "移除"; remove.dataset.requirementRemove = String(index);
      remove.setAttribute("aria-label", `移除要求：${text}`); remove.disabled = running; li.append(span, remove); field("requirements").append(li);
    });
  }
  function renderVersions() {
    field("versions").replaceChildren();
    for (const version of versions) {
      if (!["completed", "invalidated"].includes(version.status)) continue;
      const option = document.createElement("option"); option.value = version.run_id;
      option.textContent = `第 ${version.revision} 版${version.status === "invalidated" ? " · 依据已变化" : ""}`;
      option.selected = version.run_id === output?.run_id; field("versions").append(option);
    }
    field("version-label").hidden = !field("versions").options.length;
  }
  function researchControls() { field("refresh-label").hidden = field("research-note").hidden = !field("research").checked; }
  function formState() { return { editor_text: input.value, instruction: field("instruction").value,
    mode: field("mode").value, research: field("research").checked, target_ids: targets(), requirements: [...requirements] }; }
  function mergeSession(holder, next) {
    // A slow response must never roll a successfully saved workspace backwards.
    const revision = Math.max(holder.session.revision || 0, next.revision || 0);
    if ((next.workspace_revision ?? -1) >= (holder.session.workspace_revision ?? -1)) Object.assign(holder.session, next);
    holder.session.revision = revision;
  }
  function editable(workspace = {}) {
    return JSON.stringify([workspace.editor_text || "", workspace.instruction || "", workspace.mode || "polish",
      Boolean(workspace.research), workspace.target_ids || [], workspace.requirements || []]);
  }
  function persist(holder, form, explicit = false) {
    const task = saveQueue.catch(() => {}).then(async () => {
      const conflictText = "其他窗口已更新工作区，本地输入已保留；再次点击生成将使用当前输入。";
      if (holder.conflict && !explicit) throw new Error(conflictText);
      holder.conflict = false;
      for (let attempt = 0; attempt < 2; attempt++) {
        const baseline = editable(holder.session.workspace);
        try {
          const saved = await api(`/v1/sessions/${holder.session.session_id}/workspace`, {
            ...form, workspace_revision: holder.session.workspace_revision ?? 0 }, holder.context, "PUT");
          mergeSession(holder, saved);
          if (active === holder) field("save-status").textContent = "编辑内容已保存";
          return saved;
        } catch (error) {
          if (error.code !== "workspace_conflict" || attempt) throw error;
          const current = await api(`/v1/sessions/${holder.session.session_id}`, undefined, holder.context);
          mergeSession(holder, current);
          // Completion may only change selection. Another editor's text needs an
          // explicit retry; never overwrite it through an automatic stale save.
          if (editable(current.workspace) !== baseline) {
            holder.conflict = true; throw new Error(conflictText);
          }
        }
      }
    });
    saveQueue = task;
    return task;
  }
  function scheduleSave(fieldName) {
    if (typeof fieldName === "string") editedFields.add(fieldName);
    formRevision++;
    if (!active) return;
    clearTimeout(saveTimer); queuedSave = { holder: active, form: formState() };
    field("save-status").textContent = "正在保存…";
    saveTimer = setTimeout(() => { void flushSave(false).catch(error => {
      if (active) field("save-status").textContent = `保存未完成：${error.message}`;
    }); }, 250);
  }
  async function flushSave(current = true) {
    clearTimeout(saveTimer);
    const saved = queuedSave; queuedSave = null;
    if (saved && (!current || saved.holder !== active)) await persist(saved.holder, saved.form);
    if (current && active) await persist(active, formState(), true);
    else await saveQueue;
  }
  function resetLocal() {
    workspaceEpoch++; starting = null; editedFields.clear();
    active = null; opening = null; pendingRun = null; versions = []; requirements = [];
    hideOutput(); busy(false); renderVersions(); renderRequirements(); inserted = null; state.undo = null;
    field("instruction").value = ""; field("save-status").textContent = "";
    field("research").checked = false; field("refresh-research").checked = false; researchControls();
  }
  function update() {
    if (state.switchScope(scope())) {
      void flushSave(false).catch(() => {});
      const previous = pendingRun;
      if (previous?.runId) api(`/v1/runs/${previous.runId}/cancel`, {}, previous.holder.context).catch(() => {});
      resetLocal(); field("targets").replaceChildren();
      inputDirty = false;
      status("已切换群或发言人，私人版本按会话分别保存。");
      if (!panel.hidden && pointers.session(scope())) void ensureActive().catch(error => status(error.message));
    }
    const next = signature();
    if (next !== localSignature) {
      localSignature = next; if (!running) refreshTargets();
      if (output && atGeneration !== next) status("有新消息或消息变更，插入前会重新核对依据。");
    }
    if (pendingSent && (ctx().messages || []).some(m => m.id === pendingSent.messageId)) {
      const sent = pendingSent; pendingSent = null;
      api(`/v1/runs/${sent.runId}/feedback`, { event_id: crypto.randomUUID(), kind: "sent", message_id: sent.messageId }, sent.context)
        .then(() => api(`/v1/sessions/${sent.sessionId}`, undefined, sent.context, "DELETE")).catch(() => {});
    }
  }
  async function ensureActive() {
    if (active) return active;
    const scopeKey = scope(), context = { ...ctx() };
    if (!context.groupId || !context.actorId) throw new Error("请先选择群和发言人。");
    if (opening?.scopeKey === scopeKey) return opening.promise;
    const beforeText = input.value, beforeRevision = state.revision, beforeFormRevision = formRevision, epoch = workspaceEpoch;
    const promise = (async () => {
      await api("/v1/bootstrap", {}, context);
      let session, restored = false;
      const sid = pointers.session(scopeKey);
      if (sid) {
        try { session = await api(`/v1/sessions/${sid}`, undefined, context); restored = !session.closed; if (session.closed) session = null; }
        catch (error) { if (!["session_missing", "forbidden"].includes(error.code)) throw error; pointers.remember(scopeKey, null); }
      }
      if (!session) session = await api("/v1/sessions", { group_id: context.groupId, composer_id: composerId }, context);
      if (scope() !== scopeKey || workspaceEpoch !== epoch) return null;
      const holder = { session, context, scopeKey, editorText: input.value, restored };
      active = holder; pointers.remember(scopeKey, session.session_id);
      if (restored) {
        const workspace = session.workspace || {};
        if (!inputDirty && !beforeText && state.revision === beforeRevision && input.value === beforeText && workspace.editor_text !== undefined) {
          input.value = workspace.editor_text; input.dispatchEvent(new Event("change", { bubbles: true }));
        }
        if (!editedFields.has("mode")) field("mode").value = workspace.mode || "polish";
        if (!editedFields.has("instruction")) field("instruction").value = workspace.instruction || "";
        if (!editedFields.has("research")) field("research").checked = Boolean(workspace.research);
        researchControls(); refreshTargets(workspace.target_ids || []);
        if (!editedFields.has("requirements")) requirements = [...(workspace.requirements || [])];
        renderRequirements();
        versions = session.versions || []; renderVersions();
        const selected = versions.find(v => v.run_id === workspace.selected_run_id) || [...versions].reverse().find(v => v.status === "completed");
        const restoredTicket = state.begin(input.value);
        if (state.revision !== beforeRevision || input.value !== (workspace.editor_text ?? beforeText)) {
          restoredTicket.text = workspace.editor_text ?? beforeText; restoredTicket.revision = beforeRevision;
        }
        if (selected?.status === "completed") showResult(selected, workspace.selected_variant_id || null, restoredTicket);
        holder.editorText = workspace.editor_text ?? beforeText;
        status(selected?.status === "invalidated" ? "先前依据已变化；编辑要求已恢复，请开始新回复并重新核对。" : "已恢复私人编辑工作区，可继续修改或选择历史版本。");
        field("save-status").textContent = "已恢复保存的编辑内容";
        const pending = session.active_run;
        if (pending && pendingStatuses.has(pending.status)) {
          ticket = restoredTicket;
          pendingRun = { runId: pending.run_id, holder, ticket: restoredTicket }; busy(true);
          void monitor(pendingRun).catch(error => status(error.message));
        }
        if (formRevision !== beforeFormRevision) scheduleSave();
      }
      return holder;
    })();
    opening = { scopeKey, promise };
    try { return await promise; } finally { if (opening?.promise === promise) opening = null; }
  }
  function showResult(result, variant = null, targetTicket = null) {
    output = result; selectedVariant = variant;
    ticket = targetTicket || state.begin(input.value);
    if (active) active.editorText = targetTicket?.text ?? input.value;
    field("variant").replaceChildren();
    for (const option of [{ id: "", label: "推荐版本" }, ...(result.proposal.variants || [])]) {
      const item = document.createElement("option"); item.value = option.id; item.textContent = option.label; field("variant").append(item);
    }
    field("variant").value = variant || ""; field("variant-label").hidden = !result.proposal.variants?.length;
    renderVersions(); renderCandidate(result.before_text || "");
  }
  function renderCandidate(original = field("before").textContent) {
    if (!output || !active) return;
    const result = output, proposal = selectedProposal(), context = active.context, currentTicket = ticket, runId = result.run_id;
    field("evidence").replaceChildren(); field("web-evidence").replaceChildren();
    field("editor-note").textContent = [result.proposal.editor_note, proposal.difference].filter(Boolean).join(" ");
    field("draft").textContent = proposal.text; field("draft").hidden = false;
    field("before").textContent = original; field("after").textContent = proposal.text; field("comparison").hidden = false;
    const diff = textDifference(original, proposal.text), removed = document.createElement("del"), added = document.createElement("ins");
    removed.textContent = diff.removed; added.textContent = diff.added;
    field("diff").replaceChildren(document.createTextNode(diff.prefix), removed, added, document.createTextNode(diff.suffix));
    for (const source of proposal.evidence || []) {
      const b = document.createElement("button"); b.type = "button"; b.textContent = source.quote;
      b.addEventListener("click", async () => {
        try {
          const checked = await api(`/v1/runs/${runId}`, undefined, context);
          if (!state.current(currentTicket) || output?.run_id !== runId) return;
          if (checked.status !== "completed") { hideOutput(); status("原消息或权限已变化，请重新生成。"); return; }
          if (!locateMessage(source.message_id)) status("原消息不在当前视图，请在历史消息中查找。");
        } catch (error) { if (state.current(currentTicket)) { hideOutput(); status(error.message); } }
      }); field("evidence").append(b);
    }
    field("sources").hidden = !proposal.evidence?.length;
    const web = result.research || {};
    field("web-status").textContent = `${web.cache_hit ? "复用资料" : "本轮检索"}${web.expired ? " · 资料已过期，请重新检索" : ""}`;
    for (const source of web.sources || []) {
      if (!(proposal.web_evidence || []).some(ref => ref.source_id === source.id)) continue;
      let url; try { url = new URL(source.url); } catch { continue; }
      if (!["https:", "http:"].includes(url.protocol)) continue;
      const card = document.createElement("article"), link = document.createElement("a"), dates = document.createElement("p");
      link.href = url.href; link.textContent = source.title; link.target = "_blank"; link.rel = "noopener noreferrer"; link.referrerPolicy = "no-referrer";
      dates.textContent = `发布日期：${source.published_at || "未知"} · 检索：${source.retrieved_at} · ${source.content_kind === "page_excerpt" ? "网页正文摘录" : "搜索片段"}`;
      card.append(link, dates);
      for (const ref of proposal.web_evidence || []) if (ref.source_id === source.id) {
        const claim = document.createElement("p"), quote = document.createElement("blockquote");
        claim.textContent = `支持回复中的：${ref.claim}`; quote.textContent = ref.quote; card.append(claim, quote);
      } field("web-evidence").append(card);
    }
    field("web-sources").hidden = !field("web-evidence").children.length; action("insert").disabled = running;
  }
  async function chooseVersion(runId, variantId = null) {
    const holder = active;
    if (!holder || pendingRun) return;
    await flushSave();
    if (active !== holder) return;
    const selected = await api(`/v1/sessions/${holder.session.session_id}/selection`, {
      workspace_revision: holder.session.workspace_revision, run_id: runId, variant_id: variantId, composer_revision: state.revision }, holder.context);
    mergeSession(holder, { workspace_revision: selected.workspace_revision, workspace: selected.workspace });
    if (active !== holder) return;
    showResult(selected.result, variantId);
    status("已选择历史版本，下一次修改将基于此版本。固定要求保持不变。");
  }
  async function monitor(job) {
    const { holder, runId, ticket: runTicket } = job;
    try {
      let progress;
      for (let count = 0; count < 480; count++) {
        progress = await api(`/v1/runs/${runId}/progress`, undefined, holder.context);
        if (pendingRun !== job || active !== holder || job.cancelled) return;
        holder.session.revision = Math.max(holder.session.revision || 0, progress.revision);
        if (!pendingStatuses.has(progress.status)) break;
        status(`${{ queued: "等待生成…", fetching: "正在读取相关消息…", planning: "正在判断资料需求…", searching: "正在检索公开资料…", generating: "正在修改回复…", validating: "正在核对原意和依据…" }[progress.status]}${output ? " 上一版已保留。" : ""}`);
        await new Promise(resolve => setTimeout(resolve, 650));
      }
      if (pendingStatuses.has(progress.status)) { await api(`/v1/runs/${runId}/cancel`, {}, holder.context); throw new Error("本轮等待超时，已保留上一版和修改要求。"); }
      const result = await api(`/v1/runs/${runId}`, undefined, holder.context);
      if (pendingRun !== job || active !== holder || job.cancelled) return;
      // Result/progress responses carry no editor snapshot. Leave the workspace
      // CAS untouched; persist() can refresh it if completion changed selection.
      onResult(result);
      if (result.status === "completed") {
        versions = [...versions.filter(v => v.run_id !== runId), result];
        showResult(result, null, runTicket);
        status(["建议已生成，核对后可插入。", ...(result.notices || [])].join(" "));
      } else if (result.status === "needs_input") status(result.proposal.question);
      else throw Object.assign(new Error(result.error || "本轮已停止，上一版和修改要求已保留。"), { code: result.error_code });
    } catch (error) {
      if (active === holder && pendingRun === job && !job.cancelled) status(`${error.message}${output ? " 上一版仍保留。" : ""}`);
    } finally {
      if (pendingRun === job && active === holder && !job.cancelled) { pendingRun = null; busy(false); ticket = { ...runTicket, generation: state.generation }; renderVersions(); }
    }
  }
  async function run(instructionOverride) {
    update(); if (running) return;
    const operation = { epoch: workspaceEpoch }; starting = operation; busy(true);
    let holder, job;
    try {
      await selectionQueue;
      if (starting !== operation) return;
      holder = await ensureActive();
      if (starting !== operation) return;
      if (!holder || pendingRun) { starting = null; if (!pendingRun) busy(false); return; }
      if (instructionOverride !== undefined) field("instruction").value = instructionOverride;
      await flushSave();
      if (active !== holder || starting !== operation) return;
      const mode = field("mode").value;
      let start = 0, end = input.value.length;
      if (mode === "polish" && input.selectionEnd > input.selectionStart) { start = input.selectionStart; end = input.selectionEnd; }
      const runTicket = state.begin(input.value, start, end); ticket = runTicket;
      const draft = output?.proposal && holder.editorText === input.value ? selectedProposal().text : input.value.slice(start, end);
      const prior = output; busy(true); status("正在读取相关消息，上一版会继续保留。"); atGeneration = signature();
      job = { holder, runId: null, ticket: runTicket }; pendingRun = job; starting = null;
      job.accepted = api(`/v1/sessions/${holder.session.session_id}/runs`, {
        request_id: crypto.randomUUID(), base_revision: holder.session.revision, mode, draft,
        instruction: field("instruction").value, target_ids: targets(), requirements,
        research: field("research").checked, refresh_research: field("research").checked && field("refresh-research").checked,
        base_run_id: prior?.run_id || null, base_variant_id: selectedVariant, composer_revision: runTicket.revision }, holder.context);
      const accepted = await job.accepted; job.runId = accepted.run_id;
      mergeSession(holder, { revision: accepted.revision, workspace_revision: accepted.workspace_revision });
      if (job.cancelled) return;
      if (pendingRun !== job || active !== holder) { await api(`/v1/runs/${job.runId}/cancel`, {}, holder.context); return; }
      field("refresh-research").checked = false;
      await monitor(job);
    } catch (error) {
      if (workspaceEpoch === operation.epoch && (starting === operation || pendingRun === job)) {
        status(error.message); starting = null; busy(false); pendingRun = null;
      }
    }
  }
  async function cancelCurrent() {
    const job = pendingRun;
    if (!job) {
      if (starting) { starting = null; busy(false); status("本轮已停止，上一版和修改要求已保留。"); }
      return;
    }
    job.cancelled = true; status("正在停止本轮生成…"); state.generation++;
    if (ticket) ticket = { ...ticket, generation: state.generation };
    if (!job.runId && job.accepted) { const accepted = await job.accepted; job.runId = accepted.run_id; }
    if (job.runId) await api(`/v1/runs/${job.runId}/cancel`, {}, job.holder.context);
    if (active !== job.holder || pendingRun !== job) return;
    pendingRun = null;
    busy(false); status("本轮已停止，上一版和修改要求已保留。");
    const session = await api(`/v1/sessions/${active.session.session_id}`, undefined, active.context);
    if (active === job.holder) mergeSession(active, session);
  }
  function newReply({ keepRun = false } = {}) {
    const holder = active, job = pendingRun;
    void flushSave(false).catch(() => {}); state.generation++;
    if (job?.runId) api(`/v1/runs/${job.runId}/cancel`, {}, job.holder.context).catch(() => {});
    pointers.remember(scope(), null);
    if (holder && !keepRun) api(`/v1/sessions/${holder.session.session_id}`, undefined, holder.context, "DELETE").catch(() => {});
    resetLocal(); status("已开始新回复。");
  }
  async function openPanel(withResearch = false) {
    update(); panel.hidden = false; button.setAttribute("aria-expanded", "true");
    try {
      if (!active && !pointers.session(scope())) field("mode").value = input.value.trim() ? "polish" : "compose";
      const holder = await ensureActive();
      if (!holder) return;
      if (withResearch) { field("research").checked = true; researchControls(); await run(); }
      else if (!holder.restored && !output && !running) await run();
    } catch (error) { status(error.message); }
  }
  button.addEventListener("click", () => void openPanel()); webButton.addEventListener("click", () => void openPanel(true));
  input.addEventListener("input", () => { inputDirty = true; state.change(); action("undo").disabled = true; scheduleSave("editor_text"); });
  field("instruction").addEventListener("input", () => scheduleSave("instruction"));
  field("mode").addEventListener("change", () => { scheduleSave("mode"); status("将沿用当前会话和选定版本继续编辑。"); });
  field("targets").addEventListener("change", () => newReply());
  field("research").addEventListener("change", () => { field("refresh-research").checked = false; researchControls(); scheduleSave("research"); });
  field("versions").addEventListener("change", () => {
    const runId = field("versions").value;
    selectionQueue = selectionQueue.catch(() => {}).then(() => chooseVersion(runId)).catch(error => { status(error.message); renderVersions(); });
  });
  field("variant").addEventListener("change", () => {
    const variant = field("variant").value || null, runId = output?.run_id;
    if (!runId) return;
    selectedVariant = variant; renderCandidate(); action("insert").disabled = true;
    selectionQueue = selectionQueue.catch(() => {}).then(() => chooseVersion(runId, variant)).catch(error => status(error.message));
  });
  panel.addEventListener("keydown", event => {
    if (event.key !== "Enter") return;
    if (event.target === field("instruction")) { event.preventDefault(); event.stopPropagation(); void run(); }
    if (event.target === field("requirement-input")) { event.preventDefault(); action("requirement-add").click(); }
  });
  panel.addEventListener("click", async event => {
    const b = event.target.closest("button"); if (!b) return;
    const eventEpoch = workspaceEpoch;
    try {
      if (b.dataset.requirementRemove !== undefined) {
        requirements.splice(Number(b.dataset.requirementRemove), 1); renderRequirements(); scheduleSave("requirements"); return;
      }
      if (b.dataset.instruction) { field("instruction").value = b.dataset.instruction; scheduleSave("instruction"); await run(); }
      switch (b.dataset.action) {
        case "requirement-add": {
          const text = field("requirement-input").value.trim(); if (!text) break;
          if (requirements.length >= 20) throw new Error("最多保留 20 条固定要求。");
          requirements.push(text); field("requirement-input").value = ""; renderRequirements(); scheduleSave("requirements"); break;
        }
        case "run": await run(); break;
        case "add-points": field("instruction").value = "补充要点："; field("instruction").focus(); scheduleSave("instruction"); status("填写要补充的内容，按回车继续修改当前版本。"); break;
        case "close": await flushSave(); if (workspaceEpoch === eventEpoch) { panel.hidden = true; button.setAttribute("aria-expanded", "false"); } break;
        case "new": newReply(); break;
        case "cancel": await cancelCurrent(); break;
        case "insert": {
          await selectionQueue;
          if (!output || !active || running || !ticket) break;
          const holder = active, result = output, originalTicket = ticket, variant = selectedVariant;
          if (!state.current(ticket) || ticket.revision !== state.revision || ticket.text !== input.value) throw new Error("输入框已修改，已保留你的新内容。请基于当前原稿重新运行。");
          await flushSave();
          const selection = await api(`/v1/sessions/${holder.session.session_id}/selection`, {
            workspace_revision: holder.session.workspace_revision, run_id: result.run_id, variant_id: variant, composer_revision: state.revision }, holder.context);
          mergeSession(holder, { workspace_revision: selection.workspace_revision, workspace: selection.workspace });
          const pre = await api(`/v1/runs/${result.run_id}/preflight`, {
            composer_revision: originalTicket.revision, variant_id: variant, binding_token: selection.binding_token }, holder.context);
          if (active !== holder || output !== result || selectedVariant !== variant) break;
          if (pre.freshness === "stale" && !window.confirm("有新消息尚未纳入，仍插入这份草稿？")) break;
          input.value = state.insert(originalTicket, input.value, pre.text); input.dispatchEvent(new Event("change", { bubbles: true })); input.focus();
          action("undo").disabled = false; action("insert").disabled = true;
          inserted = { runId: result.run_id, sessionId: holder.session.session_id, context: holder.context };
          status("已插入输入框，可继续编辑后发送。"); scheduleSave();
          await api(`/v1/runs/${result.run_id}/feedback`, { event_id: crypto.randomUUID(), kind: "inserted" }, holder.context); break;
        }
        case "undo": {
          input.value = state.revert(input.value); input.dispatchEvent(new Event("change", { bubbles: true }));
          action("undo").disabled = true; status("已恢复插入前的原稿。"); scheduleSave();
          if (inserted) await api(`/v1/runs/${inserted.runId}/feedback`, { event_id: crypto.randomUUID(), kind: "undone" }, inserted.context);
          inserted = null; break;
        }
      }
    } catch (error) {
      if (workspaceEpoch !== eventEpoch) return;
      if (b.dataset.action === "insert" && error.code === "draft_unavailable") {
        status(`当前建议不可插入：${error.message}`); hideOutput();
      } else status(error.message);
    }
  });
  if (examples) import("./examples.js").then(m => m.mountExamples({ toolbar, baseUrl, mountReplyAssistant })).catch(() => {});
  return { update, prepareExample(config, { continuation = false } = {}) {
    if (!continuation) {
      newReply(); update(); input.value = config.draft || ""; input.dispatchEvent(new Event("input", { bubbles: true }));
      field("mode").value = config.mode; field("research").checked = Boolean(config.research); field("refresh-research").checked = false;
      researchControls(); refreshTargets(config.target_ids);
    } else {
      update(); if (config.mode) field("mode").value = config.mode;
      const previous = config.select_revision ? versions.find(v => v.revision === config.select_revision) : output;
      if (previous && (config.select_revision || config.select_variant)) {
        selectionQueue = selectionQueue.catch(() => {}).then(() => chooseVersion(previous.run_id, config.select_variant || null)).catch(error => status(error.message));
      }
    }
    if (config.requirements !== undefined) { requirements = [...config.requirements]; renderRequirements(); }
    if (config.refresh_research !== undefined) field("refresh-research").checked = Boolean(config.refresh_research);
    field("instruction").value = config.instruction || ""; panel.hidden = false; button.setAttribute("aria-expanded", "true");
    if (!continuation) status("案例已加载，点击生成建议开始测试。"); else scheduleSave();
  }, stop() { newReply(); }, messageAccepted(messageId) {
    if (inserted) pendingSent = { ...inserted, messageId };
    inserted = null; newReply({ keepRun: true });
  }};
}
