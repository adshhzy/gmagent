// Resize the map/detail reading surface without changing graph focus or zoom.
const BREAKPOINT = "(max-width: 1000px)";
const SEPARATOR_SIZE = 14;
const DEFAULTS = { horizontal: 0.65, vertical: 0.42 };
const MINIMUMS = { horizontal: [280, 300], vertical: [150, 180] };
const STORAGE_PREFIX = "gmagent.mapSplitPane.ratio.";
const clamp = (value, low, high) => Math.max(low, Math.min(high, value));

export function createMapSplitPane({ container, separator, onResize } = {}) {
  const noop = { sync() {}, destroy() {} };
  // Old panel test doubles and partially rendered pages need no DOM polyfills.
  if (!container?.style?.setProperty || !container.getBoundingClientRect ||
      !separator?.addEventListener || !separator.setAttribute) return noop;
  const view = container.ownerDocument?.defaultView || globalThis.window || globalThis;
  let media;
  try { media = view.matchMedia?.(BREAKPOINT); } catch { /* Optional browser API. */ }
  const currentOrientation = () => (media ? media.matches : Number(view.innerWidth) <= 1000) ? "vertical" : "horizontal";
  const ratios = { ...DEFAULTS };
  for (const axis of Object.keys(ratios)) {
    try {
      const raw = view.localStorage?.getItem(STORAGE_PREFIX + axis);
      const value = raw === null || raw === undefined || raw.trim() === "" ? NaN : Number(raw);
      if (Number.isFinite(value) && value >= 0 && value <= 1) ratios[axis] = value;
    } catch { /* Storage can be denied in private/sandboxed contexts. */ }
  }
  let orientation = currentOrientation();
  let destroyed = false;
  let drag = null;
  let frame = null;
  let pendingRatio = null;
  let lastSize = null;
  let lastLayout = null;
  let lastMetrics = null;
  const cleanups = [];
  const requestFrame = view.requestAnimationFrame?.bind(view) || globalThis.requestAnimationFrame || ((callback) => setTimeout(callback, 16));
  const cancelFrame = view.cancelAnimationFrame?.bind(view) || globalThis.cancelAnimationFrame || clearTimeout;

  function listen(target, type, handler) {
    if (!target?.addEventListener) return;
    target.addEventListener(type, handler);
    cleanups.push(() => target.removeEventListener?.(type, handler));
  }
  function persist(axis = orientation) {
    try { view.localStorage?.setItem(STORAGE_PREFIX + axis, String(ratios[axis])); } catch { /* Resizing remains usable. */ }
  }
  function measure() {
    const width = Number(container.clientWidth);
    const height = Number(container.clientHeight);
    if (container.hidden || container.isConnected === false || container.classList?.contains("hidden") ||
        container.classList?.contains("detail-collapsed") || !Number.isFinite(width) || !Number.isFinite(height) ||
        width <= 0 || height <= 0) return null;
    const available = Math.max(0, (orientation === "horizontal" ? width : height) - SEPARATOR_SIZE);
    if (!available) return null;
    const [mapMinimum, detailMinimum] = MINIMUMS[orientation];
    const scale = Math.min(1, available / (mapMinimum + detailMinimum));
    const minimum = mapMinimum * scale;
    const maximum = Math.max(minimum, available - detailMinimum * scale);
    return { width, height, available, minimum, maximum };
  }
  function cancelPending() {
    if (frame !== null) cancelFrame(frame);
    frame = null;
    pendingRatio = null;
  }
  function finishDrag({ flush = false } = {}) {
    if (!drag) { cancelPending(); return; }
    const previous = drag;
    const finalRatio = pendingRatio;
    cancelPending();
    drag = null;
    container.classList?.remove("is-resizing");
    if (flush && finalRatio !== null && !destroyed) commitRatio(finalRatio);
    persist(previous.orientation);
    try { separator.releasePointerCapture?.(previous.pointerId); } catch { /* Already released/cancelled. */ }
  }
  function sync() {
    if (destroyed) return;
    const nextOrientation = currentOrientation();
    if (orientation !== nextOrientation) {
      finishDrag();
      orientation = nextOrientation;
      lastLayout = null;
    }
    if (container.dataset) container.dataset.splitOrientation = orientation;
    separator.setAttribute("role", "separator");
    separator.setAttribute("aria-label", "调整脑图与详情区域大小");
    separator.setAttribute("aria-orientation", orientation === "horizontal" ? "vertical" : "horizontal");
    const direction = orientation === "horizontal" ? "左右" : "上下";
    separator.setAttribute("title", `${direction}拖动调整脑图与详情；方向键微调，Shift 加速，双击恢复默认`);
    const metrics = measure();
    separator.setAttribute("aria-disabled", String(!metrics));
    separator.setAttribute("tabindex", metrics ? "0" : "-1");
    if (!metrics) {
      finishDrag();
      lastMetrics = null;
      lastLayout = null;
      return;
    }
    const primary = clamp(metrics.available * ratios[orientation], metrics.minimum, metrics.maximum);
    const asPercent = (value) => Math.round(value / metrics.available * 10000) / 100;
    const percent = asPercent(primary);
    separator.setAttribute("aria-valuemin", String(asPercent(metrics.minimum)));
    separator.setAttribute("aria-valuemax", String(asPercent(metrics.maximum)));
    separator.setAttribute("aria-valuenow", String(percent));
    separator.setAttribute("aria-valuetext", `脑图 ${percent}%，详情 ${Math.round((100 - percent) * 100) / 100}%；${direction}分栏`);
    lastMetrics = { ...metrics, primary };
    // Stable subpixel strings and signatures avoid a ResizeObserver feedback loop.
    const size = `${Math.round(primary * 1000) / 1000}px`;
    if (size !== lastSize) {
      container.style.setProperty("--map-primary-size", size);
      lastSize = size;
    }
    const layout = `${orientation}:${metrics.width}:${metrics.height}:${size}`;
    if (layout !== lastLayout) {
      lastLayout = layout;
      onResize?.();
    }
  }
  function commitRatio(value, save = false) {
    const metrics = measure();
    if (!metrics || !Number.isFinite(value)) return;
    ratios[orientation] = clamp(value, metrics.minimum / metrics.available, metrics.maximum / metrics.available);
    sync();
    if (save) persist();
  }
  function scheduleRatio(value) {
    pendingRatio = value;
    if (frame !== null) return;
    // A sentinel also works with synchronous RAF shims in older unit tests.
    frame = -1;
    const scheduled = requestFrame(() => {
      frame = null;
      const next = pendingRatio;
      pendingRatio = null;
      if (!drag || destroyed) return;
      if (!measure() || currentOrientation() !== orientation) { sync(); return; }
      commitRatio(next);
    });
    if (frame !== null) frame = scheduled;
  }
  function pointerCoordinate(event) {
    return orientation === "horizontal" ? event.clientX : event.clientY;
  }
  function pointerDown(event) {
    if (destroyed || drag || event.isPrimary === false || (event.button !== undefined && event.button !== 0)) return;
    sync();
    const coordinate = pointerCoordinate(event);
    if (!lastMetrics || !Number.isFinite(coordinate) || event.pointerId === undefined) return;
    event.preventDefault?.();
    drag = { pointerId: event.pointerId, orientation, coordinate, ratio: lastMetrics.primary / lastMetrics.available };
    container.classList?.add("is-resizing");
    separator.focus?.({ preventScroll: true });
    try { separator.setPointerCapture?.(event.pointerId); } catch { /* Window listeners provide a fallback. */ }
  }
  function pointerMove(event) {
    if (!drag || event.pointerId !== drag.pointerId) return;
    const metrics = measure();
    if (!metrics || currentOrientation() !== orientation) { sync(); return; }
    const coordinate = pointerCoordinate(event);
    if (!Number.isFinite(coordinate)) return;
    event.preventDefault?.();
    scheduleRatio(drag.ratio + (coordinate - drag.coordinate) / metrics.available);
  }
  function pointerUp(event) {
    if (!drag || event.pointerId !== drag.pointerId) return;
    pointerMove(event);
    finishDrag({ flush: true });
  }
  function pointerCancel(event) {
    if (drag && (event.pointerId === undefined || event.pointerId === drag.pointerId)) finishDrag();
  }
  function keyDown(event) {
    if (destroyed) return;
    sync();
    if (!lastMetrics || event.altKey || event.ctrlKey || event.metaKey) return;
    const negative = orientation === "horizontal" ? "ArrowLeft" : "ArrowUp";
    const positive = orientation === "horizontal" ? "ArrowRight" : "ArrowDown";
    if (![negative, positive, "Home", "End"].includes(event.key)) return;
    event.preventDefault?.();
    finishDrag();
    const { primary, available, minimum, maximum } = lastMetrics;
    const value = event.key === "Home" ? minimum / available : event.key === "End" ? maximum / available :
      primary / available + (event.key === negative ? -1 : 1) * (event.shiftKey ? 0.1 : 0.02);
    commitRatio(value, true);
  }
  function reset(event) {
    if (destroyed) return;
    sync();
    if (!lastMetrics) return;
    event.preventDefault?.();
    finishDrag();
    ratios[orientation] = DEFAULTS[orientation];
    persist();
    sync();
  }

  listen(separator, "pointerdown", pointerDown);
  listen(separator, "pointermove", pointerMove);
  listen(separator, "pointerup", pointerUp);
  listen(separator, "pointercancel", pointerCancel);
  listen(separator, "lostpointercapture", pointerCancel);
  listen(separator, "keydown", keyDown);
  listen(separator, "dblclick", reset);
  // Captured events normally target the separator; these also recover if a
  // browser refuses pointer capture. Repeated bubbling events coalesce by frame.
  listen(view, "pointermove", pointerMove);
  listen(view, "pointerup", pointerUp);
  listen(view, "pointercancel", pointerCancel);
  listen(view, "blur", () => finishDrag());
  listen(view, "resize", sync);
  if (media?.addEventListener) listen(media, "change", sync);
  else if (media?.addListener) {
    media.addListener(sync);
    cleanups.push(() => media.removeListener?.(sync));
  }
  const Observer = view.ResizeObserver || globalThis.ResizeObserver;
  if (typeof Observer === "function") {
    const observer = new Observer(sync);
    observer.observe(container);
    cleanups.push(() => observer.disconnect());
  }
  sync();
  return {
    sync,
    destroy() {
      if (destroyed) return;
      destroyed = true;
      finishDrag();
      for (const cleanup of cleanups) cleanup();
      if (!container.style.getPropertyValue || container.style.getPropertyValue("--map-primary-size") === lastSize) {
        container.style.removeProperty?.("--map-primary-size");
      }
      separator.setAttribute("aria-disabled", "true");
      separator.setAttribute("tabindex", "-1");
    },
  };
}
