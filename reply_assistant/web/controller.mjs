// Pure editor/version state, shared by the widget and Node regression tests.
export class DraftController {
  constructor() { this.revision = 0; this.generation = 0; this.scope = ""; this.pending = null; this.undo = null; }
  change() { this.revision += 1; }
  switchScope(scope) {
    if (this.scope === scope) return false;
    this.scope = scope; this.generation += 1; this.pending = null; this.undo = null;
    return true;
  }
  begin(text, start = 0, end = text.length) {
    const ticket = { generation: ++this.generation, scope: this.scope,
      revision: this.revision, text, start, end };
    this.pending = ticket;
    return ticket;
  }
  current(ticket) { return ticket.generation === this.generation && ticket.scope === this.scope; }
  insert(ticket, currentText, candidate) {
    if (!this.current(ticket) || ticket.revision !== this.revision || currentText !== ticket.text)
      throw new Error("输入框已修改，已保留你的新内容。请基于当前原稿重新运行。");
    const next = currentText.slice(0, ticket.start) + candidate + currentText.slice(ticket.end);
    this.change(); this.undo = { before: currentText, after: next, revision: this.revision };
    return next;
  }
  revert(text) {
    if (!this.undo || this.undo.revision !== this.revision || this.undo.after !== text)
      throw new Error("输入框已继续编辑，无法直接撤销本次插入。");
    const old = this.undo.before; this.undo = null; this.change(); return old;
  }
}
