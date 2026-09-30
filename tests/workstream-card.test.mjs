import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../web-src/workstream-card.js", import.meta.url), "utf8");
const { CARD_FONT, CARD_DETAIL_ZOOM, cardGraphemes, layoutCardText, layoutCardTitle, measureCardText, createWorkstreamCardNode } =
  await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);

const graphemeWidth = (value) => cardGraphemes(value).length * 10;

test("title wrapping preserves short Chinese titles and uses a two-line hierarchy", () => {
  assert.deepEqual(layoutCardText("直播技术方案与联排", { width: 60, measure: graphemeWidth }), ["直播技术方案", "与联排"]);
  assert.deepEqual(layoutCardText("场地预约", { width: 100, measure: graphemeWidth }), ["场地预约"]);
});

test("long multilingual titles and URLs stay within their width and line budget", () => {
  const texts = ["开发者活动预算的详细讨论与审批流程".repeat(50),
    "HC Developer Day 直播技术方案与联排 https://example.com/verylongidentifier".repeat(40),
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789".repeat(100)];
  for (const value of texts) {
    const lines = layoutCardText(value, { width: 160, measure: graphemeWidth });
    assert.equal(lines.length, 2);
    assert.ok(lines.every((line) => graphemeWidth(line) <= 160));
    assert.ok(lines[1].endsWith("…"));
  }
});

test("joined emoji, flags and combining marks are never split while truncating", () => {
  const glyphs = ["👩🏽‍💻", "👨‍👩‍👧‍👦", "🇨🇳", "e\u0301"];
  assert.deepEqual(cardGraphemes(glyphs.join("")), glyphs);
  const lines = layoutCardText(glyphs.join("").repeat(4), { width: 30, maxLines: 2, measure: graphemeWidth });
  assert.equal(lines.length, 2);
  assert.ok(lines[1].endsWith("…"));
  for (const glyph of cardGraphemes(lines.join("").replace("…", ""))) assert.ok(glyphs.includes(glyph));
});

test("wrapping prefers word boundaries and avoids Chinese hanging punctuation", () => {
  assert.deepEqual(layoutCardText("Developer Day live event", { width: 160, measure: graphemeWidth }), ["Developer Day", "live event"]);
  assert.deepEqual(layoutCardText("开发者活动，预算讨论", { width: 50, measure: graphemeWidth, maxLines: 3 }), ["开发者活", "动，预算讨", "论"]);
});

test("empty, whitespace, narrow widths and missing fields have safe display output", () => {
  assert.deepEqual(layoutCardText(undefined), []);
  assert.deepEqual(layoutCardText(" \n\t "), []);
  assert.deepEqual(layoutCardText("一", { width: 0 }), []);
  assert.deepEqual(layoutCardText("一", { width: 1 }), []);
  assert.deepEqual(layoutCardText(" A\n B\tC ", { width: 100, measure: graphemeWidth }), ["A B C"]);
});

test("balanced HC budget title avoids an isolated final Chinese character", () => {
  const title = layoutCardTitle("预算收口与批准", { zoom: 0.32 });
  assert.deepEqual(title.lines, ["预算收口", "与批准"]);
  assert.ok(title.lines.every((line) => cardGraphemes(line).length > 1));
  assert.equal(title.lines.join(""), "预算收口与批准");
  assert.equal(title.fontSize, 46.875);
});

test("long mixed HC title keeps its topic-bearing tail and complete English words", () => {
  for (const content of ["Developer Challenge 参赛规则与筹备推进", "Developer Challenge 开发者比赛筹备推进"]) {
    const title = layoutCardTitle(content, { zoom: 0.32 });
    assert.equal(title.lines.length, 3);
    assert.ok(title.fontSize <= 40);
    assert.ok(title.fontSize >= 28);
    assert.ok(title.lines.some((line) => line.includes("Developer")));
    assert.ok(title.lines.some((line) => line.includes("Challenge")));
    assert.equal(title.lines.join("").replace(/\s/g, ""), content.replace(/\s/g, ""));
    assert.ok(title.lines.at(-1).endsWith("筹备推进"));
    assert.ok(title.lines.every((line) => measureCardText(line, title.fontSize, 600) <= 296));
    assert.ok(title.y + (title.lines.length - 1) * title.lineHeight + title.fontSize < 60);
  }
});

test("full titles remain two lines while extremely long overview emoji remain bounded", () => {
  const glyph = "👨‍👩‍👧‍👦";
  for (const zoom of [0.01, 0.32, 0.61, 0.9]) {
    const title = layoutCardTitle(glyph.repeat(200), { zoom });
    assert.ok(title.lines.length <= (zoom < CARD_DETAIL_ZOOM ? 3 : 2));
    assert.ok(title.lines.at(-1).endsWith("…"));
    assert.ok(title.lines.every((line) => measureCardText(line, title.fontSize, 600) <= 296));
    assert.ok(title.y + (title.lines.length - 1) * title.lineHeight + title.fontSize < 60);
    for (const character of cardGraphemes(title.lines.join("").replace("…", ""))) assert.equal(character, glyph);
    if (zoom >= CARD_DETAIL_ZOOM) assert.equal(title.fontSize, 21);
  }
});

class StubRect {
  constructor() { this.shapes = new Map(); }
  getKeyStyle(attributes) { return { ...attributes }; }
  render(attributes) { this.baseAttributes = attributes; }
  upsert(name, Shape, style) {
    if (style === false) this.shapes.delete(name);
    else this.shapes.set(name, { Shape, style });
  }
}
class StubText {}
class StubCircle {}
class StubCanvasRect {}
const WorkstreamCard = createWorkstreamCardNode(StubRect, { Text: StubText, Circle: StubCircle, Rect: StubCanvasRect });
const fixture = (overrides = {}) => ({
  size: [340, 236], cardTitle: "HC Developer Day 直播技术方案与联排", cardOwner: "沈知远",
  cardAvatar: "沈", cardSummary: "导播那边说可以先跑通收音，画面布局周四再一起看。",
  cardSummaryLabel: "讨论摘要 · 记录摘取", cardAttention: "待确认 · 周四联排的参会人员与时间。", cardAttentionTone: "warning",
  cardProgress: "进行中", cardProgressTone: "positive", cardEvidence: 8, cardAccent: "#8175bd", cardZoom: 0.9,
  ...overrides,
});

test("full cards prioritize the summary and a distinct attention band under the title", () => {
  const card = new WorkstreamCard();
  card.render(fixture());
  assert.equal(card.baseAttributes.label, false);
  assert.equal(card.getLabelStyle(), false);
  const title = card.shapes.get("card-title-0").style;
  assert.equal(title.fontSize, 21);
  assert.equal(title.fontWeight, 600);
  assert.equal(title.x, -148);
  assert.equal(title.y, -96);
  assert.equal(title.textAlign, "left");
  assert.equal(title.textBaseline, "top");
  assert.equal(title.fontFamily, CARD_FONT);
  assert.equal(card.shapes.get("card-title-1").style.y, -70);
  assert.equal(card.shapes.get("card-summary-0").style.fontSize, 14);
  assert.equal(card.shapes.get("card-record-label").style.text, "讨论摘要 · 记录摘取");
  assert.equal(card.shapes.get("card-summary-0").style.y, -12);
  assert.equal(card.shapes.get("card-progress-background").style.height, 18);
  assert.equal(card.shapes.get("card-attention-background").style.y, 36);
  assert.equal(card.shapes.get("card-attention-background").style.height, 48);
  assert.equal(card.shapes.get("card-attention-0").style.fontSize, 13);
  assert.equal(card.shapes.get("card-attention-0").style.fill, "#926d24");
  assert.equal(card.shapes.get("card-divider").style.y, 88);
  assert.equal(card.shapes.get("card-owner").style.y, 102);
  assert.equal(card.shapes.get("card-evidence").style.text, "8 条原话 ↗");
});

test("overview removes detail shapes and restores them when zooming in", () => {
  const card = new WorkstreamCard();
  card.render(fixture());
  card.render(fixture({ cardZoom: 0.4 }));
  assert.ok([...card.shapes.keys()].every((name) => name.startsWith("card-title-") || name === "card-owner"));
  assert.equal(card.shapes.get("card-title-0").style.fontSize, 37.5);
  assert.equal(card.shapes.get("card-owner").style.fontSize, 25);
  assert.equal(card.shapes.get("card-owner").style.y, 80);
  card.render(fixture({ cardZoom: CARD_DETAIL_ZOOM }));
  assert.ok(card.shapes.has("card-summary-0"));
  assert.ok(card.shapes.has("card-progress-background"));
  assert.ok(card.shapes.has("card-attention-background"));
  assert.ok(card.shapes.has("card-attention-0"));
  assert.equal(card.shapes.get("card-title-0").style.fontSize, 21);
});

test("omitted generic attention gives a quote four rows and clears extra rows when attention returns", () => {
  const card = new WorkstreamCard();
  const long = "安全这边已经做完了，SSO、三套角色、离职回收和渗透复测全部通过，助理越权也已修复。".repeat(3);
  card.render(fixture({ cardSummary: long, cardAttention: "" }));
  assert.ok(card.shapes.has("card-summary-3"));
  assert.equal(card.shapes.get("card-summary-3").style.y, 48);
  assert.ok(card.shapes.get("card-summary-3").style.y + 14 < card.shapes.get("card-divider").style.y);
  assert.ok(!card.shapes.has("card-attention-background"));
  card.render(fixture({ cardSummary: long, cardAttention: "依赖记录｜等外贸区复验。" }));
  assert.ok(!card.shapes.has("card-summary-2"));
  assert.ok(!card.shapes.has("card-summary-3"));
  assert.ok(card.shapes.has("card-attention-background"));
  card.render(fixture({ cardSummary: long, cardAttention: "", cardZoom: 0.4 }));
  assert.ok([...card.shapes.keys()].every((name) => !name.startsWith("card-summary-")));
});

test("worst-case full card content occupies bounded non-overlapping reading rows", () => {
  const card = new WorkstreamCard();
  card.render(fixture({
    cardTitle: "HC Developer Day 线上直播技术方案与全体联排".repeat(6),
    cardSummaryLabel: "详细讨论摘要及当前记录来源".repeat(10),
    cardProgress: "当前业务进度尚待负责人确认".repeat(10),
    cardSummary: "周四画面布局已经交付，导播方案仍需逐项核对。".repeat(10),
    cardAttention: "等待相关负责人确认周四联排的人员与时间。".repeat(10),
  }));
  const get = (name) => card.shapes.get(name).style;
  const titleEnd = get("card-title-1").y + get("card-title-1").fontSize;
  const progress = get("card-progress-background");
  const label = get("card-record-label");
  assert.ok(titleEnd < progress.y, "even a two-line title must not collide with the provenance/status row");
  assert.ok(label.x + measureCardText(label.text, label.fontSize, label.fontWeight) + 10 <= progress.x);
  assert.ok(progress.y + progress.height + 10 <= get("card-summary-0").y);
  assert.equal(get("card-summary-1").y, 8);
  assert.ok(get("card-summary-1").y + get("card-summary-1").fontSize + 10 <= get("card-attention-background").y);
  assert.equal(get("card-attention-0").y, 43);
  assert.equal(get("card-attention-1").y, 61);
  assert.ok(get("card-attention-1").y + get("card-attention-1").fontSize < get("card-attention-background").y + get("card-attention-background").height);
  assert.ok(get("card-attention-background").y + get("card-attention-background").height < get("card-divider").y);
  assert.ok(get("card-avatar-background").cy + get("card-avatar-background").r < 118);
  for (const name of ["card-summary-0", "card-summary-1", "card-attention-0", "card-attention-1"]) {
    const style = get(name);
    assert.ok(measureCardText(style.text, style.fontSize, style.fontWeight) <= (name.startsWith("card-attention") ? 268 : 296));
  }
});

test("attention is not invented for missing data and old attention shapes are removed", () => {
  const card = new WorkstreamCard();
  card.render(fixture());
  assert.ok(card.shapes.has("card-attention-background"));
  card.render(fixture({ cardAttention: undefined, cardSummaryLabel: undefined }));
  assert.ok(![...card.shapes.keys()].some((name) => name.startsWith("card-attention-")));
  assert.equal(card.shapes.get("card-record-label").style.text, "记录摘取");
  card.render(fixture({ cardAttention: "已记录下一步", cardAttentionTone: "not-a-tone" }));
  assert.equal(card.shapes.get("card-attention-0").style.y, 53);
  assert.equal(card.shapes.get("card-attention-0").style.fill, "#626c7e");
});

test("every content shape ignores pointer events and resets opacity after refocusing", () => {
  const card = new WorkstreamCard();
  card.render(fixture({ opacity: 0.16, labelOpacity: 0.16 }));
  for (const { style } of card.shapes.values()) assert.equal(style.opacity, 0.16);
  assert.equal(card.getKeyStyle(fixture({ opacity: 0.16 })).opacity, 0.16);
  card.render(fixture({ opacity: 1, labelOpacity: 1 }));
  for (const { style } of card.shapes.values()) {
    assert.equal(style.pointerEvents, "none");
    assert.equal(style.opacity, 1);
  }
  const keyStyle = card.getKeyStyle(fixture({ opacity: 1 }));
  assert.equal(keyStyle.opacity, 1);
  assert.ok(!Object.keys(keyStyle).some((name) => name.startsWith("card")));
});

test("overview's third title line is removed on focus and restored with correct opacity", () => {
  const card = new WorkstreamCard();
  const attributes = fixture({ cardTitle: "Developer Challenge 开发者比赛筹备推进", cardZoom: 0.32, opacity: 0.16 });
  card.render(attributes);
  assert.ok(card.shapes.has("card-title-2"));
  assert.equal(card.shapes.get("card-title-2").style.opacity, 0.16);
  card.render({ ...attributes, cardZoom: 0.9, opacity: 1 });
  assert.ok(!card.shapes.has("card-title-2"));
  assert.equal(card.shapes.get("card-title-0").style.opacity, 1);
  card.render({ ...attributes, opacity: 1 });
  assert.equal(card.shapes.get("card-title-2").style.opacity, 1);
});

test("long owner names and evidence counts cannot collide in the footer", () => {
  const card = new WorkstreamCard();
  const attributes = fixture({ cardOwner: "International Developer Relations 开发者合作负责人 👩🏽‍💻", cardEvidence: 1234567890 });
  const original = structuredClone(attributes);
  card.render(attributes);
  const owner = card.shapes.get("card-owner").style;
  const evidence = card.shapes.get("card-evidence").style;
  assert.ok(owner.x + measureCardText(owner.text, owner.fontSize) + 12 <= evidence.x - measureCardText(evidence.text, evidence.fontSize));
  assert.deepEqual(attributes, original, "visual truncation must not mutate graph data");
});

test("semantic zoom and invalid input keep typography inside the fixed card", () => {
  for (const zoom of [0.01, 0.3, 0.61, 0.62, 1, 5, 0, undefined, NaN]) {
    const card = new WorkstreamCard();
    card.render(fixture({ cardTitle: "超长主题🚀SuperLongUnbrokenEnglishTitle".repeat(30), cardZoom: zoom }));
    for (const [name, { style }] of card.shapes) {
      if (!name.startsWith("card-title")) continue;
      assert.ok(measureCardText(style.text, style.fontSize, style.fontWeight) <= 296);
      assert.ok(style.y >= -96);
      assert.ok(style.y + style.fontSize <= 56);
    }
  }
});
