// Local practice surface: shares the real reply widget and API, never the GM ingress.
export async function mountExamples({ toolbar, baseUrl, mountReplyAssistant }) {
  const response = await fetch(`${baseUrl}/v1/examples`);
  if (!response.ok) return;
  const { cases } = await response.json();
  const button = document.createElement("button"); button.type = "button";
  button.className = "ra-examples-launch"; button.textContent = `回复案例 · ${cases.length}`; toolbar.append(button);
  const dialog = document.createElement("dialog"); dialog.className = "ra-examples";
  dialog.innerHTML = `<header><h2>回复助手案例 · 隔离练习群</h2><button type="button" data-case="close">关闭</button></header>
    <p>合成聊天 · 当前发言人：林悦 · 点击生成才调用模型 · 结果不会发到真实群</p>
    <div class="ra-case-picker"><select aria-label="选择回复案例" data-case="select"></select><button type="button" data-case="load">加载 / 重置案例</button></div>
    <p data-case="description"></p><p role="status" data-case="status"></p>
    <section class="ra-case-work" hidden><h3 data-case="step"></h3><ul data-case="expect"></ul>
    <label>本步人工验收 <select data-case="verdict"><option value="unreviewed">尚未验收</option><option value="pass">符合预期</option><option value="fail">不符合预期</option></select></label>
    <button type="button" data-case="next">下一步（不自动生成）</button><button type="button" data-case="export">导出本次记录</button>
    <details><summary>GM 参考摘要（合成）</summary><pre data-case="facts"></pre></details>
    <div class="ra-case-timeline" aria-label="案例聊天记录"></div>
    <form><div class="composer-toolbar"><strong>林悦的输入框</strong></div><textarea aria-label="案例回复输入框" rows="3"></textarea><p>插入后可编辑；练习窗口不提供发送功能。</p></form></section>`;
  document.body.append(dialog);
  const el = key => dialog.querySelector(`[data-case="${key}"]`);
  const work = dialog.querySelector(".ra-case-work"), input = dialog.querySelector("textarea"), timeline = dialog.querySelector(".ra-case-timeline");
  let current = null, records = [], verdicts = {}, busy = false;
  const context = { groupId: "", actorId: "lin", messages: [] };
  const widget = mountReplyAssistant({ composer: dialog.querySelector("form"), input, timeline, baseUrl, examples: false,
    getContext: () => context, onResult: result => records.push({ step: current.step, result }),
    locateMessage: id => {
      const row = [...timeline.children].find(node => node.dataset.id === id);
      if (!row) return false;
      row.scrollIntoView({ block: "nearest" }); row.classList.add("ra-source-highlight");
      setTimeout(() => row.classList.remove("ra-source-highlight"), 2000); return true;
    } });
  dialog.querySelector("form").addEventListener("submit", e => e.preventDefault());
  for (const item of cases) {
    const option = document.createElement("option"); option.value = item.id; option.textContent = item.title;
    el("select").append(option);
  }
  function describe() { el("description").textContent = cases.find(c => c.id === el("select").value).description; }
  describe(); el("select").addEventListener("change", describe);
  async function api(path, body, method) {
    const res = await fetch(baseUrl + path, { method: method || "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Reply-Actor": "lin", "X-Reply-Group": context.groupId },
      body: body === undefined ? undefined : JSON.stringify(body) });
    const data = await res.json(); if (!res.ok) throw new Error(data.message || "案例操作失败"); return data;
  }
  function render(continuation) {
    context.groupId = current.group_id;
    context.messages = current.snapshot.messages.filter(m => !m.deleted);
    timeline.replaceChildren();
    for (const message of current.snapshot.messages) {
      const row = document.createElement("p"); row.dataset.id = message.id;
      row.textContent = `${message.author}：${message.deleted ? "[消息已撤回]" : message.text}`; timeline.append(row);
    }
    el("facts").textContent = current.snapshot.facts.map(f => `${f.text}（依据：${f.source_ids.join("、")}）`).join("\n") || "本案例没有 GM 摘要。";
    const step = current.case.steps[current.step];
    el("step").textContent = `${current.case.title} · ${current.step + 1}/${current.case.steps.length} ${step.title}`;
    el("expect").replaceChildren();
    for (const text of step.expect) { const li = document.createElement("li"); li.textContent = text; el("expect").append(li); }
    el("verdict").value = verdicts[current.step] || "unreviewed";
    el("next").disabled = current.step === current.case.steps.length - 1;
    work.hidden = false;
    widget.prepareExample({ ...current.case, ...step }, { continuation: continuation && !step.new_reply });
    el("status").textContent = step.change ? "聊天已变更；先尝试插入旧建议，检查依据失效保护。" : "已准备好。点击下方生成建议；不会自动调用模型。";
  }
  async function release() {
    widget.stop();
    if (current) await api(`/v1/example-rooms/${encodeURIComponent(current.group_id)}`, undefined, "DELETE");
    current = null; context.groupId = ""; context.messages = []; work.hidden = true;
  }
  button.addEventListener("click", () => dialog.showModal());
  el("verdict").addEventListener("change", () => { if (current) verdicts[current.step] = el("verdict").value; });
  async function close() { if (busy) return; busy = true; try { await release(); dialog.close(); } catch (e) { el("status").textContent = e.message; } finally { busy = false; } }
  dialog.addEventListener("cancel", e => { e.preventDefault(); void close(); });
  el("close").addEventListener("click", close);
  dialog.addEventListener("click", async event => {
    const action = event.target.closest("[data-case]")?.dataset.case;
    if (!["load", "next", "export"].includes(action) || busy) return;
    busy = true;
    try {
      if (action === "load") {
        await api("/v1/bootstrap", {}); await release();
        current = await api(`/v1/examples/${el("select").value}/load`, {});
        records = []; verdicts = {}; render(false);
      } else if (action === "next" && current) {
        if (work.querySelector('[data-action="run"]').disabled) throw new Error("请等待当前生成完成后继续下一步。");
        current = await api(`/v1/example-rooms/${encodeURIComponent(current.group_id)}/step`, { expected_step: current.step }); render(true);
      } else if (action === "export" && current) {
        const report = { schema_version: 1, synthetic_only: true, case_id: current.case.id,
          exported_at: new Date().toISOString(), steps: current.case.steps, verdicts, records,
          note: "人工验收与模型执行状态分开记录；未验收不等于通过。" };
        const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
        const a = document.createElement("a"); a.href = url; a.download = `reply-case-${current.case.id}.json`; a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch (e) { el("status").textContent = e.message; } finally { busy = false; }
  });
}
