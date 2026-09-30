// All truncation in this module is presentation-only. The graph's source text
// remains available, unchanged, in its detail panel.
export const CARD_FONT = 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", sans-serif';
export const CARD_DETAIL_ZOOM = 0.62;

let canvasContext;
const graphemeSegmenter = typeof Intl?.Segmenter === "function"
  ? new Intl.Segmenter(undefined, { granularity: "grapheme" }) : null;
const wordSegmenter = typeof Intl?.Segmenter === "function"
  ? new Intl.Segmenter("zh-CN", { granularity: "word" }) : null;

export function cardGraphemes(value) {
  const text = String(value ?? "");
  if (graphemeSegmenter) return Array.from(graphemeSegmenter.segment(text), (part) => part.segment);
  // Keep combining marks, variation selectors and joined emoji intact even on
  // older clients without Intl.Segmenter.
  const result = [];
  for (const character of Array.from(text)) {
    const previous = result[result.length - 1];
    const isRegional = /[\u{1F1E6}-\u{1F1FF}]/u.test(character);
    const joinsPrevious = previous && (/\p{Mark}|[\uFE0E\uFE0F\u200D\u{1F3FB}-\u{1F3FF}]/u.test(character)
      || previous.endsWith("\u200D")
      || (isRegional && /^[\u{1F1E6}-\u{1F1FF}]$/u.test(previous)));
    if (joinsPrevious) result[result.length - 1] += character;
    else result.push(character);
  }
  return result;
}

export function measureCardText(text, fontSize = 14, fontWeight = 400) {
  if (canvasContext === undefined) {
    canvasContext = typeof document !== "undefined" ? document.createElement("canvas").getContext("2d") : null;
  }
  if (canvasContext) {
    canvasContext.font = `${fontWeight} ${fontSize}px ${CARD_FONT}`;
    return canvasContext.measureText(text).width;
  }
  // A conservative fallback is useful for SSR and headless geometry tests.
  return cardGraphemes(text).reduce((width, character) => width + fontSize * (/^[\x00-\x7F]$/u.test(character) ? 0.65 : 1.05), 0);
}

function fittingPrefix(characters, width, measure) {
  let low = 0;
  let high = characters.length;
  while (low < high) {
    const middle = Math.ceil((low + high) / 2);
    if (measure(characters.slice(0, middle).join("")) <= width) low = middle;
    else high = middle - 1;
  }
  return low;
}

function balanceCardLines(content, lines, width, measureText) {
  const characters = cardGraphemes(content);
  if (lines.length < 2 || lines.at(-1).endsWith("…") || characters.length > 256) return lines;
  const memo = new Map();
  const widths = new Map();
  const wordBoundaries = new Set();
  let boundary = 0;
  for (const part of wordSegmenter?.segment(content) || []) {
    boundary += cardGraphemes(part.segment).length;
    wordBoundaries.add(boundary);
  }
  const latin = (value) => /^[\p{Script=Latin}\p{Number}_]/u.test(value || "");
  const costFor = (line, end) => {
    let cost = (width - measureText(line)) ** 2;
    if (cardGraphemes(line).length === 1) cost += width ** 2 * 3;
    if (/^[，。！？；：、）】》」』,.;:!?)]/u.test(line) || /[（【《「『(]$/u.test(line)) cost += width ** 2 * 4;
    if (latin(characters[end - 1]) && latin(characters[end])) cost += width ** 2 * 12;
    // Prefer natural Chinese word boundaries (方案, 场地, etc.) over a
    // perfectly even character count; segmentation only affects line breaks.
    if (wordBoundaries.size && end < characters.length && !wordBoundaries.has(end)) cost += width ** 2 * 2;
    return cost;
  };
  const solve = (start, count) => {
    while (characters[start] === " ") start += 1;
    const key = `${start}:${count}`;
    if (memo.has(key)) return memo.get(key);
    let best = null;
    for (let end = characters.length; end > start; end -= 1) {
      if (count === 1 && end !== characters.length) break;
      const line = characters.slice(start, end).join("").trim();
      if (!line) continue;
      const range = `${start}:${end}`;
      if (!widths.has(range)) widths.set(range, measureText(line));
      if (widths.get(range) > width) continue;
      let next = end;
      while (characters[next] === " ") next += 1;
      if (count === 1) {
        best = { cost: costFor(line, end), lines: [line] };
        break;
      }
      if (next >= characters.length) continue;
      const rest = solve(next, count - 1);
      if (!rest) continue;
      const cost = costFor(line, end) + rest.cost;
      // Iterating longer first makes equally balanced Chinese lines put the
      // extra character on the first line, rather than leaving an orphan.
      if (!best || cost < best.cost) best = { cost, lines: [line, ...rest.lines] };
    }
    memo.set(key, best);
    return best;
  };
  return solve(0, lines.length)?.lines || lines;
}

export function layoutCardText(value, { width = 296, fontSize = 14, fontWeight = 400, maxLines = 2, measure, balance = false } = {}) {
  const content = String(value ?? "").replace(/\s+/gu, " ").trim();
  if (!content || width <= 0 || maxLines <= 0) return [];
  const measureText = measure || ((text) => measureCardText(text, fontSize, fontWeight));
  let remaining = cardGraphemes(content);
  const lines = [];
  while (remaining.length && lines.length < maxLines) {
    const whole = remaining.join("");
    if (measureText(whole) <= width) {
      lines.push(whole);
      break;
    }
    if (lines.length === maxLines - 1) {
      if (measureText("…") > width) break;
      const count = fittingPrefix(remaining, width - measureText("…"), measureText);
      let last = remaining.slice(0, count).join("").trimEnd();
      // Kerning can make the whole string slightly wider than the sum.
      while (last && measureText(`${last}…`) > width) last = cardGraphemes(last).slice(0, -1).join("").trimEnd();
      lines.push(`${last}…`);
      break;
    }
    let count = fittingPrefix(remaining, width, measureText);
    if (!count) {
      if (measureText("…") <= width) lines.push("…");
      break;
    }
    // Prefer a word boundary for Latin text, but allow long URLs/identifiers to
    // wrap safely instead of extending beyond the card.
    const prefix = remaining.slice(0, count).join("");
    const lastSpace = prefix.lastIndexOf(" ");
    if (lastSpace > 0 && measureText(prefix.slice(0, lastSpace)) >= width * 0.55) {
      count = cardGraphemes(prefix.slice(0, lastSpace)).length;
    }
    // Avoid a hanging closing mark or opening quote at a Chinese line break.
    if (count > 1 && /^[，。！？；：、）】》」』,.;:!?)]$/u.test(remaining[count] || "")) count -= 1;
    if (count > 1 && /^[（【《「『(]$/u.test(remaining[count - 1] || "")) count -= 1;
    lines.push(remaining.slice(0, count).join("").trim());
    remaining = remaining.slice(count);
    while (remaining.length && /^\s$/u.test(remaining[0])) remaining.shift();
  }
  return balance ? balanceCardLines(content, lines, width, measureText) : lines;
}

export function layoutCardTitle(value, { zoom = 1, width = 296 } = {}) {
  const overview = zoom < CARD_DETAIL_ZOOM;
  let fontSize = overview ? Math.max(22, Math.min(48, 15 / zoom)) : 21;
  const layout = (size, maxLines) => layoutCardText(value, { width, fontSize: size, fontWeight: 600, maxLines, balance: true });
  let lines = layout(fontSize, 2);
  if (overview && lines.at(-1)?.endsWith("…")) {
    // Long mixed-language titles get a third line before sacrificing their
    // topic-bearing tail. The bounded font reduction keeps overview readable.
    fontSize = Math.min(40, fontSize);
    const minimumSize = Math.min(28, fontSize);
    lines = layout(fontSize, 3);
    while (lines.at(-1)?.endsWith("…") && fontSize > minimumSize) {
      fontSize = Math.max(minimumSize, fontSize - 2);
      lines = layout(fontSize, 3);
    }
  }
  return { lines, fontSize, lineHeight: overview ? fontSize * 1.2 : 26, y: overview ? -86 : -96 };
}

const TONES = {
  neutral: { background: "#f0f2f6", foreground: "#626c7e", dot: "#9ba4b4" },
  positive: { background: "#e8f6f0", foreground: "#28775c", dot: "#38a47c" },
  warning: { background: "#fff4df", foreground: "#926d24", dot: "#d4a243" },
  danger: { background: "#fff0ed", foreground: "#b45d52", dot: "#d78578" },
};

const SHAPE_TYPES = {
  "card-title-0": "Text", "card-title-1": "Text", "card-title-2": "Text", "card-progress-background": "Rect",
  "card-progress-dot": "Circle", "card-progress-text": "Text", "card-record-label": "Text",
  "card-summary-0": "Text", "card-summary-1": "Text", "card-summary-2": "Text", "card-summary-3": "Text", "card-attention-background": "Rect",
  "card-attention-accent": "Rect", "card-attention-0": "Text", "card-attention-1": "Text", "card-divider": "Rect",
  "card-avatar-background": "Circle", "card-avatar-text": "Text", "card-owner": "Text", "card-evidence": "Text",
};
const passiveStyle = { pointerEvents: "none", opacity: 1, fillOpacity: 1, strokeOpacity: 1, stroke: "transparent", lineWidth: 0 };

// Returning a class avoids loading a browser renderer in pure typography tests.
// g6-global.js supplies the installed G6 Rect and @antv/g shapes once at startup.
export function createWorkstreamCardNode(BaseRect, shapes) {
  return class WorkstreamCard extends BaseRect {
    getLabelStyle() { return false; }

    getKeyStyle(attributes) {
      const style = { ...super.getKeyStyle(attributes), opacity: attributes.opacity ?? 1 };
      for (const key of Object.keys(style)) if (key.startsWith("card")) delete style[key];
      return style;
    }

    render(attributes = this.parsedAttributes, container = this) {
      super.render({ ...attributes, label: false, icon: false, badge: false }, container);
      const zoom = Number(attributes.cardZoom);
      const effectiveZoom = Number.isFinite(zoom) && zoom > 0 ? zoom : 1;
      const isOverview = effectiveZoom < CARD_DETAIL_ZOOM;
      const ownerSize = isOverview ? Math.max(18, Math.min(30, 10 / effectiveZoom)) : 12;
      const title = layoutCardTitle(attributes.cardTitle, { zoom: effectiveZoom });
      const contentOpacity = attributes.opacity ?? 1;
      const active = {};
      const text = (name, value, style) => {
        if (!value) return;
        active[name] = { ...passiveStyle, opacity: contentOpacity, fontFamily: CARD_FONT, fontSize: 14, fontWeight: 400,
          fill: "#525e73", textAlign: "left", textBaseline: "top", wordWrap: false,
          text: value, x: -148, y: 0, ...style };
      };
      const shape = (name, style) => { active[name] = { ...passiveStyle, opacity: contentOpacity, ...style }; };
      title.lines.forEach((line, index) => text(`card-title-${index}`, line, {
        y: title.y + index * title.lineHeight,
        fontSize: title.fontSize, fontWeight: 600, fill: "#253149",
      }));

      if (isOverview) {
        const owner = layoutCardText(attributes.cardOwner, { fontSize: ownerSize, width: 296, maxLines: 1 })[0];
        text("card-owner", owner, { y: 80, fontSize: ownerSize, fill: "#798396", textBaseline: "middle" });
      } else {
        const tone = TONES[attributes.cardProgressTone] || TONES.neutral;
        // Reading order: topic → what is being discussed → what needs attention.
        // Status remains available, but does not take a whole content row away
        // from the summary. Text provenance is supplied by the read model.
        const progress = layoutCardText(attributes.cardProgress, { fontSize: 10, width: 110, maxLines: 1 })[0];
        const progressWidth = progress ? measureCardText(progress, 10) + 27 : 0;
        if (progress) {
          const progressX = 148 - progressWidth;
          shape("card-progress-background", { x: progressX, y: -43, width: progressWidth,
            height: 18, radius: 9, fill: tone.background, stroke: "transparent", lineWidth: 0 });
          shape("card-progress-dot", { cx: progressX + 9, cy: -34, r: 2.5, fill: tone.dot });
          text("card-progress-text", progress, { x: progressX + 17, y: -34, fontSize: 10, fill: tone.foreground, textBaseline: "middle" });
        }
        const summaryLabel = layoutCardText(attributes.cardSummaryLabel || "记录摘取", {
          fontSize: 10, fontWeight: 500, width: 296 - (progressWidth ? progressWidth + 12 : 0), maxLines: 1,
        })[0];
        text("card-record-label", summaryLabel, { y: -34, fontSize: 10, fill: "#8e98aa", fontWeight: 500, textBaseline: "middle" });
        const summaryLines = layoutCardText(attributes.cardSummary, { fontSize: 14, maxLines: attributes.cardAttention ? 2 : 4 });
        summaryLines.forEach((line, index) => text(`card-summary-${index}`, line, { y: -12 + index * 20 }));
        const attentionLines = layoutCardText(attributes.cardAttention, { fontSize: 13, fontWeight: 500, width: 268, maxLines: 2 });
        if (attentionLines.length) {
          const attentionTone = TONES[attributes.cardAttentionTone] || TONES.neutral;
          shape("card-attention-background", { x: -148, y: 36, width: 296, height: 48, radius: 9, fill: attentionTone.background });
          shape("card-attention-accent", { x: -148, y: 45, width: 3, height: 30, radius: 1.5, fill: attentionTone.dot });
          attentionLines.forEach((line, index) => text(`card-attention-${index}`, line, {
            x: -134, y: attentionLines.length === 1 ? 53 : 43 + index * 18, fontSize: 13, fill: attentionTone.foreground, fontWeight: 500,
          }));
        }
        shape("card-divider", { x: -148, y: 88, width: 296, height: 1, fill: "#edf0f5", lineWidth: 0 });
        const accent = attributes.cardAccent || "#8175bd";
        shape("card-avatar-background", { cx: -137, cy: 102, r: 9, fill: accent, fillOpacity: 0.1 });
        const avatar = cardGraphemes(attributes.cardAvatar)[0] || cardGraphemes(attributes.cardOwner)[0] || "·";
        text("card-avatar-text", avatar, { x: -137, y: 102, textAlign: "center", textBaseline: "middle", fontSize: 10, fontWeight: 500, fill: accent });
        const count = Number(attributes.cardEvidence);
        const evidence = `${Number.isFinite(count) ? Math.max(0, Math.floor(count)) : 0} 条原话 ↗`;
        const evidenceLabel = layoutCardText(evidence, { fontSize: 12, width: 114, maxLines: 1 })[0];
        const evidenceWidth = measureCardText(evidenceLabel || "", 12);
        const owner = layoutCardText(attributes.cardOwner, { fontSize: 12, width: Math.max(90, 246 - evidenceWidth), maxLines: 1 })[0];
        text("card-owner", owner, { x: -119, y: 102, fontSize: 12, textBaseline: "middle", fill: "#737e92" });
        text("card-evidence", evidenceLabel, { x: 148, y: 102, fontSize: 12, textAlign: "right", textBaseline: "middle", fill: "#8c849f" });
      }

      // Explicitly remove full-detail shapes when zooming out and reset every
      // child's own opacity on every update. G6's CustomElement does not
      // reliably propagate its opacity to pre-existing custom child shapes.
      for (const [name, kind] of Object.entries(SHAPE_TYPES)) {
        this.upsert(name, shapes[kind], active[name] || false, container);
      }
    }
  };
}
