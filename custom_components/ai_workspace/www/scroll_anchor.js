// Keeps the chat's reading position across layout changes (phone rotation, window resize,
// split screen, sidebar toggle). Tested in tests/test_scroll_anchor.mjs.
//
// A plain scrollTop in px means a different place once text reflows to another width, and
// skipped (content-visibility) bubbles change height when they render again. So the position
// is kept as "pinned to the bottom" or as "this bubble's top sits N px below the chat's top",
// captured while the layout is still the old one and written back instantly (never smooth)
// on every frame until the new layout has settled.

/** Within this many px of the end counts as "at the bottom". */
export const PIN_SLACK = 72;
/** Keep restoring at least this long after a layout change (late reflows, skipped bubbles). */
export const SETTLE_MIN_MS = 120;
/** Give up restoring after this long (a layout that never settles must not lock the scroll). */
export const SETTLE_MAX_MS = 1000;
/** Frames in a row without a correction before the layout counts as settled. */
export const SETTLE_STABLE_FRAMES = 3;

function maxScroll(chatEl) {
  return Math.max(0, (chatEl.scrollHeight || 0) - (chatEl.clientHeight || 0));
}

/** Set scrollTop without animation, even when CSS asks for smooth scrolling. */
export function instantScroll(chatEl, top) {
  const style = chatEl.style;
  const prev = style ? style.scrollBehavior : "";
  if (style) style.scrollBehavior = "auto";
  chatEl.scrollTop = top;
  if (style) style.scrollBehavior = prev || "";
  return chatEl.scrollTop;
}

function anchorItems(logEl) {
  if (!logEl) return [];
  return [...(logEl.children || [])].filter((el) => !el.classList?.contains("history-load-more"));
}

/** Topmost log row that is (at least partly) visible below the chat's top edge. */
export function topVisibleItem(chatEl, logEl) {
  const items = anchorItems(logEl);
  if (!items.length) return null;
  const top = chatEl.getBoundingClientRect().top;
  let lo = 0;
  let hi = items.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (items[mid].getBoundingClientRect().bottom > top + 1) {
      found = mid;
      hi = mid - 1;
    } else {
      lo = mid + 1;
    }
  }
  return found < 0 ? null : items[found];
}

/**
 * Where the reader is: ``{ bottom: true }`` when pinned to / near the end, otherwise the
 * topmost visible row and how far its top sits below the chat's top edge.
 */
export function captureScrollAnchor(chatEl, logEl, { pinned = false, slack = PIN_SLACK } = {}) {
  const max = maxScroll(chatEl);
  if (pinned || max <= 0 || max - chatEl.scrollTop < slack) return { bottom: true };
  const el = topVisibleItem(chatEl, logEl);
  if (!el) return { bottom: false, el: null, scrollTop: chatEl.scrollTop };
  return {
    bottom: false,
    el,
    offset: el.getBoundingClientRect().top - chatEl.getBoundingClientRect().top,
    scrollTop: chatEl.scrollTop,
  };
}

/** Put the reader back where ``anchor`` says, instantly. True when scrollTop had to move. */
export function restoreScrollAnchor(chatEl, anchor) {
  if (!anchor) return false;
  const max = maxScroll(chatEl);
  let target;
  if (anchor.bottom) {
    target = max;
  } else if (anchor.el && anchor.el.isConnected !== false) {
    const now = anchor.el.getBoundingClientRect().top - chatEl.getBoundingClientRect().top;
    target = chatEl.scrollTop + (now - anchor.offset);
  } else {
    return false;
  }
  target = Math.max(0, Math.min(max, target));
  if (Math.abs(chatEl.scrollTop - target) < 0.5) return false;
  instantScroll(chatEl, target);
  return true;
}

/**
 * Watches the chat's box size and keeps the reading position across changes.
 *
 * - ``capture()`` after every scroll / content change records the current anchor (ignored
 *   while a layout change is being settled, so the pre-change anchor survives).
 * - ``checkLayout()`` from resize/orientation/ResizeObserver: when the chat's size changed
 *   it starts settling: restore now and on every frame until stable.
 */
export function createLayoutKeeper({
  chatEl,
  logEl,
  isPinned = () => false,
  onWrite = () => {},
  onSettled = () => {},
  raf = null,
  now = null,
  minMs = SETTLE_MIN_MS,
  maxMs = SETTLE_MAX_MS,
  stableFrames = SETTLE_STABLE_FRAMES,
} = {}) {
  const frame =
    raf ||
    (typeof globalThis.requestAnimationFrame === "function"
      ? globalThis.requestAnimationFrame.bind(globalThis)
      : (fn) => setTimeout(fn, 16));
  const clock = now || (() => (globalThis.performance?.now ? globalThis.performance.now() : Date.now()));
  let anchor = null;
  let width = null;
  let height = null;
  let active = false;
  let pending = false;
  let start = 0;
  let stable = 0;

  function size() {
    return { w: chatEl.offsetWidth || 0, h: chatEl.offsetHeight || 0 };
  }

  function snapshot() {
    return captureScrollAnchor(chatEl, logEl, { pinned: Boolean(isPinned()) });
  }

  function capture() {
    if (active) return anchor;
    const { w, h } = size();
    // Hidden (another page is open): keep what was there before.
    if (!w || !h) return anchor;
    if (width == null) {
      width = w;
      height = h;
    }
    anchor = snapshot();
    return anchor;
  }

  function apply() {
    const moved = restoreScrollAnchor(chatEl, anchor);
    if (moved) onWrite();
    return moved;
  }

  function finish() {
    active = false;
    anchor = snapshot();
    onSettled();
  }

  function tick() {
    pending = false;
    if (!active) return;
    stable = apply() ? 0 : stable + 1;
    const elapsed = clock() - start;
    if ((elapsed >= minMs && stable >= stableFrames) || elapsed >= maxMs) {
      finish();
      return;
    }
    pending = true;
    frame(tick);
  }

  function begin() {
    if (!anchor) anchor = snapshot();
    active = true;
    start = clock();
    stable = 0;
    apply();
    if (!pending) {
      pending = true;
      frame(tick);
    }
  }

  /**
   * ``watchHeight: false`` ignores height-only changes (the on-screen keyboard has its own
   * handling). ``force`` starts settling even before the size changed (orientationchange).
   * Returns true when a layout change is being settled.
   */
  function checkLayout({ watchHeight = true, force = false } = {}) {
    const { w, h } = size();
    if (!w || !h) return active;
    if (width == null) {
      width = w;
      height = h;
      if (!anchor) anchor = snapshot();
      return active;
    }
    const changed = Math.abs(w - width) >= 1 || (watchHeight && Math.abs(h - height) >= 1);
    width = w;
    height = h;
    if (changed || force) {
      begin();
      return true;
    }
    return active;
  }

  /** The reader took over (touch, wheel, drag): stop restoring. */
  function cancel() {
    if (!active) return;
    active = false;
    anchor = snapshot();
  }

  return {
    capture,
    checkLayout,
    cancel,
    settling: () => active,
    anchor: () => anchor,
  };
}
