import test from "node:test";
import assert from "node:assert/strict";
import { DraftController } from "../web/controller.mjs";

test("insert only selected range and undo exact original", () => {
  const c = new DraftController(); c.switchScope("alice:g");
  const ticket = c.begin("前文原稿后文", 2, 4);
  assert.equal(c.insert(ticket, "前文原稿后文", "建议"), "前文建议后文");
  assert.equal(c.revert("前文建议后文"), "前文原稿后文");
});
test("new typing prevents insertion and preserves text", () => {
  const c = new DraftController(), ticket = c.begin("原稿"); c.change();
  assert.throws(() => c.insert(ticket, "新原稿", "建议"), /输入框已修改/);
});
test("programmatic changes without input event are still detected", () => {
  const c = new DraftController(), ticket = c.begin("原稿");
  assert.throws(() => c.insert(ticket, "下一句脚本", "建议"));
});
test("late generation and group switch cannot insert", () => {
  const c = new DraftController(); c.switchScope("alice:g"); const old = c.begin("原稿");
  c.begin("原稿"); assert.equal(c.current(old), false);
  const current = c.begin("原稿"); c.switchScope("bob:g");
  assert.throws(() => c.insert(current, "原稿", "建议"));
});
test("undo cannot overwrite edits after insertion", () => {
  const c = new DraftController(), ticket = c.begin("原稿");
  c.insert(ticket, "原稿", "建议"); c.change();
  assert.throws(() => c.revert("编辑后的建议"));
});
