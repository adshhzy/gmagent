import test from "node:test";
import assert from "node:assert/strict";
import { createMapSplitPane } from "../web/map-split-pane.js";

class EventTargetStub {
  constructor() { this.listeners = new Map(); }
  addEventListener(type, listener) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(listener);
  }
  removeEventListener(type, listener) { this.listeners.get(type)?.delete(listener); }
  emit(type, values = {}) {
    const event = { preventDefault() { this.prevented = true; }, ...values };
    for (const listener of this.listeners.get(type) || []) listener(event);
    return event;
  }
  listenerCount() { return [...this.listeners.values()].reduce((total, listeners) => total + listeners.size, 0); }
}

function harness({ width = 1200, height = 900, mobile = false, stored = {}, storageFailure = "" } = {}) {
  const view = new EventTargetStub();
  const media = new EventTargetStub();
  media.matches = mobile;
  const values = new Map(Object.entries(stored));
  const storage = {
    getItem(key) { if (storageFailure === "methods") throw new Error("storage denied"); return values.get(key) ?? null; },
    setItem(key, value) { if (storageFailure === "methods") throw new Error("quota exceeded"); values.set(key, value); },
  };
  Object.defineProperty(view, "localStorage", { get() {
    if (storageFailure === "getter") throw new Error("origin denied");
    return storage;
  } });
  view.matchMedia = (query) => { assert.equal(query, "(max-width: 1000px)"); return media; };
  const frames = new Map();
  let nextFrame = 1;
  view.requestAnimationFrame = (callback) => { const id = nextFrame++; frames.set(id, callback); return id; };
  view.cancelAnimationFrame = (id) => frames.delete(id);
  let resizeObserver;
  view.ResizeObserver = class {
    constructor(callback) { this.callback = callback; resizeObserver = this; }
    observe(target) { this.target = target; }
    disconnect() { this.disconnected = true; }
  };
  const container = new EventTargetStub();
  const classes = new Set();
  const styles = new Map();
  let styleWrites = 0;
  container.clientWidth = width;
  container.clientHeight = height;
  container.isConnected = true;
  container.dataset = {};
  container.ownerDocument = { defaultView: view };
  container.getBoundingClientRect = () => ({ left: 0, top: 0, width: container.clientWidth, height: container.clientHeight });
  container.classList = { contains: (name) => classes.has(name), add: (name) => classes.add(name), remove: (name) => classes.delete(name) };
  container.style = {
    setProperty(name, value) { styles.set(name, value); styleWrites += 1; },
    getPropertyValue: (name) => styles.get(name) ?? "",
    removeProperty: (name) => styles.delete(name),
  };
  const separator = new EventTargetStub();
  separator.attributes = {};
  separator.setAttribute = (name, value) => { separator.attributes[name] = value; };
  separator.capture = new Set();
  separator.setPointerCapture = (id) => separator.capture.add(id);
  separator.releasePointerCapture = (id) => {
    if (separator.capture.delete(id)) separator.emit("lostpointercapture", { pointerId: id });
  };
  separator.focus = () => { separator.focused = true; };
  let resizeCount = 0;
  const pane = createMapSplitPane({ container, separator, onResize: () => { resizeCount += 1; } });
  return {
    pane, container, separator, view, media, values, frames, styles,
    get resizeCount() { return resizeCount; }, get styleWrites() { return styleWrites; },
    get observer() { return resizeObserver; },
    get primary() { return Number.parseFloat(styles.get("--map-primary-size")); },
    flush() { const queued = [...frames.values()]; frames.clear(); queued.forEach((callback) => callback()); },
    pointer(type, values = {}, target = separator) {
      return target.emit(type, { pointerId: 7, button: 0, isPrimary: true, clientX: 400, clientY: 200, ...values });
    },
    key(key, values = {}) { return separator.emit("keydown", { key, ...values }); },
  };
}

const close = (actual, expected) => assert.ok(Math.abs(actual - expected) < 0.002, `${actual} should equal ${expected}`);
const storageKey = (axis) => `gmagent.mapSplitPane.ratio.${axis}`;

test("desktop starts at 65% with an accessible vertical separator and stable resize writes", () => {
  const ui = harness();
  close(ui.primary, (1200 - 14) * 0.65);
  assert.equal(ui.container.dataset.splitOrientation, "horizontal");
  assert.equal(ui.separator.attributes["aria-orientation"], "vertical");
  assert.equal(ui.separator.attributes["aria-valuenow"], "65");
  assert.match(ui.separator.attributes["aria-valuetext"], /脑图 65%，详情 35%/);
  assert.match(ui.separator.attributes.title, /左右拖动/);
  assert.equal(ui.separator.attributes.tabindex, "0");
  assert.equal(ui.separator.attributes.role, "separator");
  const before = [ui.styleWrites, ui.resizeCount];
  ui.pane.sync(); ui.observer.callback(); ui.view.emit("resize");
  assert.deepEqual([ui.styleWrites, ui.resizeCount], before);
});

test("mobile starts at 42% with an accessible horizontal separator", () => {
  const ui = harness({ mobile: true });
  close(ui.primary, (900 - 14) * 0.42);
  assert.equal(ui.container.dataset.splitOrientation, "vertical");
  assert.equal(ui.separator.attributes["aria-orientation"], "horizontal");
  assert.match(ui.separator.attributes.title, /上下拖动/);
  assert.equal(ui.key("ArrowRight").prevented, undefined);
  assert.equal(ui.key("ArrowDown").prevented, true);
  close(ui.primary, (900 - 14) * 0.44);
});

test("keyboard supports 2%, Shift 10%, Home/End and ignores irrelevant modifiers", () => {
  const ui = harness();
  ui.key("ArrowRight"); close(ui.primary, 1186 * 0.67);
  ui.key("ArrowLeft", { shiftKey: true }); close(ui.primary, 1186 * 0.57);
  ui.key("Home"); close(ui.primary, 280);
  ui.key("End"); close(ui.primary, 1186 - 300);
  const before = ui.primary;
  assert.equal(ui.key("ArrowUp").prevented, undefined);
  assert.equal(ui.key("ArrowLeft", { ctrlKey: true }).prevented, undefined);
  close(ui.primary, before);
  assert.ok(Number(ui.values.get(storageKey("horizontal"))) > 0);
});

test("horizontal and vertical preferences are remembered independently across breakpoints", () => {
  const ui = harness({ stored: { [storageKey("horizontal")]: "0.6", [storageKey("vertical")]: "0.5" } });
  close(ui.primary, 1186 * 0.6);
  ui.key("ArrowRight");
  ui.media.matches = true; ui.media.emit("change");
  close(ui.primary, 886 * 0.5);
  ui.key("ArrowDown");
  ui.media.matches = false; ui.media.emit("change");
  close(ui.primary, 1186 * 0.62);
  close(Number(ui.values.get(storageKey("horizontal"))), 0.62);
  close(Number(ui.values.get(storageKey("vertical"))), 0.52);
});

test("double click restores only the current orientation default", () => {
  const ui = harness({ stored: { [storageKey("horizontal")]: "0.6", [storageKey("vertical")]: "0.5" } });
  assert.equal(ui.separator.emit("dblclick").prevented, true);
  close(ui.primary, 1186 * 0.65);
  assert.equal(ui.values.get(storageKey("horizontal")), "0.65");
  assert.equal(ui.values.get(storageKey("vertical")), "0.5");
});

test("invalid storage ratios are ignored", () => {
  for (const value of ["", "NaN", "Infinity", "-0.1", "1.1", "{}", "undefined"]) {
    const ui = harness({ stored: { [storageKey("horizontal")]: value } });
    close(ui.primary, 1186 * 0.65);
  }
});

for (const storageFailure of ["getter", "methods"]) {
  test(`storage ${storageFailure} failures do not prevent keyboard, drag or reset`, () => {
    const ui = harness({ storageFailure });
    assert.doesNotThrow(() => {
      ui.key("ArrowRight");
      ui.pointer("pointerdown"); ui.pointer("pointermove", { clientX: 450 }); ui.flush(); ui.pointer("pointerup", { clientX: 450 });
      ui.separator.emit("dblclick");
    });
    close(ui.primary, 1186 * 0.65);
  });
}

test("space-constrained panes scale minimums proportionally with valid ARIA bounds", () => {
  for (const mobile of [false, true]) {
    const ui = harness({ width: 300, height: 200, mobile });
    const available = (mobile ? 200 : 300) - 14;
    close(ui.primary, available * (mobile ? 150 / 330 : 280 / 580));
    const attrs = ui.separator.attributes;
    assert.ok(Number(attrs["aria-valuemin"]) <= Number(attrs["aria-valuenow"]));
    assert.ok(Number(attrs["aria-valuenow"]) <= Number(attrs["aria-valuemax"]));
    ui.key("End"); assert.ok(ui.primary >= 0 && ui.primary <= available);
  }
});

test("zero or invalid dimensions suspend layout without negative or NaN CSS", () => {
  for (const width of [0, 10, NaN, Infinity]) {
    const ui = harness({ width });
    assert.equal(ui.styles.has("--map-primary-size"), false);
    assert.equal(ui.separator.attributes["aria-disabled"], "true");
    assert.equal(ui.resizeCount, 0);
  }
});

test("container resize clamps a preference without overwriting it", () => {
  const ui = harness();
  ui.container.clientWidth = 700; ui.observer.callback();
  close(ui.primary, 686 - 300);
  ui.container.clientWidth = 1200; ui.observer.callback();
  close(ui.primary, 1186 * 0.65);
  const before = ui.resizeCount;
  ui.container.clientHeight = 950; ui.observer.callback();
  assert.equal(ui.resizeCount, before + 1, "cross-axis canvas resize still reaches the renderer");
});

test("pointer moves use capture, preserve the grab offset and coalesce to one frame", () => {
  const ui = harness();
  const start = ui.primary;
  ui.pointer("pointerdown");
  assert.ok(ui.separator.capture.has(7));
  assert.ok(ui.container.classList.contains("is-resizing"));
  ui.pointer("pointermove", { clientX: 410 });
  ui.pointer("pointermove", { clientX: 420 });
  ui.pointer("pointermove", { clientX: 430 });
  assert.equal(ui.frames.size, 1);
  assert.equal(ui.resizeCount, 1);
  close(ui.primary, start);
  ui.flush(); close(ui.primary, start + 30);
  assert.equal(ui.resizeCount, 2);
  ui.pointer("pointerup", { clientX: 440 });
  close(ui.primary, start + 40);
  assert.equal(ui.frames.size, 0);
  assert.equal(ui.separator.capture.size, 0);
  assert.equal(ui.container.classList.contains("is-resizing"), false);
});

test("pointer capture failure still supports window move and release", () => {
  const ui = harness();
  ui.separator.setPointerCapture = () => { throw new Error("capture unavailable"); };
  const start = ui.primary;
  ui.pointer("pointerdown");
  ui.pointer("pointermove", { clientX: 450 }, ui.view);
  ui.pointer("pointerup", { clientX: 460 }, ui.view);
  close(ui.primary, start + 60);
  assert.equal(ui.container.classList.contains("is-resizing"), false);
});

test("cancel, lost capture and blur discard pending moves and release drag state", () => {
  for (const type of ["pointercancel", "lostpointercapture", "blur"]) {
    const ui = harness();
    const start = ui.primary;
    ui.pointer("pointerdown"); ui.pointer("pointermove", { clientX: 450 });
    ui.pointer(type, {}, type === "blur" ? ui.view : ui.separator);
    ui.flush(); close(ui.primary, start);
    assert.equal(ui.separator.capture.size, 0);
    assert.equal(ui.container.classList.contains("is-resizing"), false);
  }
});

test("nonprimary buttons and unrelated pointers cannot seize or move a drag", () => {
  const ui = harness();
  ui.pointer("pointerdown", { button: 2 });
  ui.pointer("pointerdown", { isPrimary: false });
  assert.equal(ui.separator.capture.size, 0);
  ui.pointer("pointerdown");
  ui.pointer("pointermove", { pointerId: 8, clientX: 700 });
  ui.pointer("pointercancel", { pointerId: 8 });
  assert.ok(ui.separator.capture.has(7));
  assert.equal(ui.frames.size, 0);
  ui.pointer("pointercancel");
});

test("collapsed/hidden layout cancels dragging and resumes on first visibility", () => {
  for (const className of ["hidden", "detail-collapsed"]) {
    const ui = harness();
    const start = ui.primary;
    ui.pointer("pointerdown"); ui.pointer("pointermove", { clientX: 450 });
    ui.container.classList.add(className); ui.pane.sync();
    ui.flush(); close(ui.primary, start);
    assert.equal(ui.separator.capture.size, 0);
    assert.equal(ui.frames.size, 0);
    assert.equal(ui.separator.attributes.tabindex, "-1");
    const before = ui.resizeCount;
    ui.key("ArrowRight"); ui.observer.callback();
    assert.equal(ui.resizeCount, before);
    ui.container.classList.remove(className); ui.pane.sync();
    assert.equal(ui.resizeCount, before + 1);
    assert.equal(ui.separator.attributes.tabindex, "0");
  }
});

test("hiding between pointer events and a frame also cancels safely", () => {
  const ui = harness();
  ui.pointer("pointerdown"); ui.pointer("pointermove", { clientX: 450 });
  ui.container.clientWidth = 0;
  ui.flush();
  assert.equal(ui.container.classList.contains("is-resizing"), false);
  assert.equal(ui.separator.capture.size, 0);
});

test("changing breakpoint during a drag releases capture and restores the other ratio", () => {
  const ui = harness();
  ui.pointer("pointerdown"); ui.pointer("pointermove", { clientX: 450 });
  ui.media.matches = true; ui.media.emit("change");
  ui.flush();
  close(ui.primary, 886 * 0.42);
  assert.equal(ui.separator.capture.size, 0);
  assert.equal(ui.container.dataset.splitOrientation, "vertical");
});

test("destroy is idempotent and removes observers, listeners, pending work and owned CSS", () => {
  const ui = harness();
  ui.pointer("pointerdown"); ui.pointer("pointermove", { clientX: 450 });
  ui.pane.destroy(); ui.pane.destroy();
  assert.ok(ui.observer.disconnected);
  assert.equal(ui.view.listenerCount() + ui.separator.listenerCount() + ui.media.listenerCount(), 0);
  assert.equal(ui.frames.size, 0);
  assert.equal(ui.separator.capture.size, 0);
  assert.equal(ui.styles.has("--map-primary-size"), false);
  const before = ui.resizeCount;
  ui.pane.sync(); ui.observer.callback(); ui.flush();
  assert.equal(ui.resizeCount, before);
});

test("missing DOM and legacy panel stubs return harmless lifecycle methods", () => {
  for (const options of [undefined, {}, { container: {}, separator: {} },
    { container: { clientWidth: 1200, clientHeight: 800 }, separator: new EventTargetStub() }]) {
    assert.doesNotThrow(() => { const pane = createMapSplitPane(options); pane.sync(); pane.destroy(); });
  }
});
