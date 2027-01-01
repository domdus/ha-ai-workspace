/**
 * Phone keyboard: the composer jumps, it does not follow.
 *
 * Replaces keyboard_inset.js (1.6.8b4-b8), which moved the composer on every keyboard frame. The
 * Android Companion app 2026.12 resizes the WebView on every frame of the keyboard animation, so a
 * composer that follows the layout (or the visual viewport) trails the keyboard and the chat behind it
 * re-lays out and re-anchors its scroll position on every frame ("rubber banding", shaking text).
 *
 * Now a keyboard movement is one *transition* with exactly two layout states: before and after.
 *
 * - Start: focus / blur of the prompt, or the first window / visualViewport resize.
 * - While it runs the chat's layout height is frozen (the .wrap gets a px height), so nothing inside
 *   the chat is laid out again, no scroll anchor moves and no ResizeObserver fires per frame. One
 *   requestAnimationFrame loop samples window.innerWidth/innerHeight and visualViewport.height/offsetTop
 *   (no layout reads) until the size was unchanged for STABLE_FRAMES frames and STABLE_MS.
 * - The composer changes its position once per transition: on the first frame the keyboard moves when
 *   the target is known from an earlier transition with the same width (memory below), otherwise at the
 *   end. The chat's scroll position (distance from the end) is corrected in the same single step.
 *
 * Two kinds of keyboards:
 * - "layout": the page itself gets smaller (Companion app, resizes-content). The target is the .wrap's
 *   natural height after the keyboard settled.
 * - "visual": only the visual viewport shrinks (WebView 139+ without host resize, Chrome default,
 *   iOS). The layout stays; the composer is lifted by the covered part (keyboardInset, as since 1.6.6).
 *
 * Pure helpers, testable in node (no DOM, no globals):
 *   keyboardInset({ chatBottom, viewportHeight, focused, open }) -> { inset, open }
 *   sampleViewport(win) -> { w, h, vh, top }
 *   createKeyboardTransition({ read, raf, now, onStart, onMove, onEnd, ... }) -> { start, poke, cancel, active }
 *   createKeyboardMemory(storage?) -> { remember, predict }
 */

/** A smaller gap is no keyboard (rounding, a browser toolbar). */
export const KEYBOARD_OPEN_PX = 80;
/** The size must stay the same this long (ms) and for this many frames before a transition ends. */
export const STABLE_MS = 100;
export const STABLE_FRAMES = 2;
/** Focus / blur without any size change (keyboard already up, hardware keyboard): end after this. */
export const IDLE_MS = 450;
/** Never hold the layout longer than this. */
export const MAX_MS = 1500;

export function keyboardInset({ chatBottom, viewportHeight, focused, open }) {
  if (!focused || viewportHeight == null || !Number.isFinite(viewportHeight)) return { inset: 0, open: false };
  const gap = Math.max(0, Math.round((Number(chatBottom) || 0) - viewportHeight));
  if (!open && gap <= KEYBOARD_OPEN_PX) return { inset: 0, open: false };
  if (gap <= 0) return { inset: 0, open: false };
  return { inset: gap, open: true };
}

/** Only viewport numbers: reading them never forces a layout. */
export function sampleViewport(win) {
  const vv = win?.visualViewport;
  const h = Number(win?.innerHeight) || 0;
  return {
    w: Number(win?.innerWidth) || 0,
    h,
    vh: vv ? Math.round(Number(vv.height) || 0) : h,
    top: vv ? Math.round(Number(vv.offsetTop) || 0) : 0,
  };
}

export function sameSample(a, b) {
  return Boolean(a && b) && a.w === b.w && a.h === b.h && a.vh === b.vh && a.top === b.top;
}

/** The visible height: what the keyboard leaves of the page. */
export function visibleHeight(s) {
  return Math.min(s.h, s.vh);
}

/**
 * One keyboard movement at a time.
 *
 *   start(reason)  focus / blur: begin (or extend) a transition
 *   poke(reason)   a resize event: begin one if none runs, and look at the size right now (the event
 *                  runs before the frame is painted, so a first move is handled in that very frame)
 *   cancel()       the width changed (rotation): stop without onEnd's placement
 *
 * Callbacks: onStart(base, reason); onMove(base, sample, opening) once, on the first size change;
 * onEnd(base, sample, { moved, reason }) when the size settled (or MAX_MS / IDLE_MS passed).
 */
export function createKeyboardTransition({
  read,
  raf = (fn) => globalThis.requestAnimationFrame(fn),
  caf = (id) => globalThis.cancelAnimationFrame?.(id),
  now = () => globalThis.performance.now(),
  onStart = () => {},
  onMove = () => {},
  onEnd = () => {},
  stableMs = STABLE_MS,
  stableFrames = STABLE_FRAMES,
  idleMs = IDLE_MS,
  maxMs = MAX_MS,
} = {}) {
  let active = false;
  let base = null;
  let last = null;
  let moved = false;
  let startAt = 0;
  let changeAt = 0;
  let stable = 0;
  let frame = 0;
  let reason = "";

  function look() {
    const s = read();
    if (sameSample(s, last)) return false;
    last = s;
    changeAt = now();
    stable = 0;
    if (!moved && !sameSample(s, base)) {
      moved = true;
      onMove(base, s, visibleHeight(s) < visibleHeight(base));
    }
    return true;
  }

  function tick() {
    frame = 0;
    if (!active) return;
    if (!look()) stable += 1;
    const t = now();
    const settled = moved && stable >= stableFrames && t - changeAt >= stableMs;
    const idle = !moved && t - startAt >= idleMs;
    if (settled || idle || t - startAt >= maxMs) {
      finish();
      return;
    }
    frame = raf(tick);
  }

  function finish() {
    active = false;
    if (frame) caf(frame);
    frame = 0;
    const from = base;
    base = null;
    onEnd(from, last, { moved, reason });
  }

  function begin(why, sample) {
    active = true;
    base = sample;
    last = sample;
    moved = false;
    reason = why;
    startAt = now();
    changeAt = startAt;
    stable = 0;
    onStart(base, why);
    frame = raf(tick);
  }

  /** `sample`: the size before this transition when it is already known (a resize reports the new one). */
  function start(why = "focus", sample = null) {
    if (active) {
      // Focus right after blur (or the other way round): one movement, measured from the same base.
      startAt = now();
      if (!moved) reason = why;
      return;
    }
    begin(why, sample || read());
  }

  function poke(why = "resize", before = null) {
    if (!active) begin(why, before || read());
    look();
  }

  function cancel() {
    if (!active) return;
    active = false;
    if (frame) caf(frame);
    frame = 0;
    base = null;
  }

  return { start, poke, cancel, active: () => active };
}

/**
 * Where the keyboard put the layout last time, per window width: so the next transition can jump to
 * its target on the first frame instead of waiting until the keyboard stopped.
 *
 *   remember(closed, open)  closed/open: { h, vh, wrapH, lift } measured after a settled transition
 *   predict(base, opening)  -> the other state's { wrapH, lift } when base matches a remembered state
 */
const MEMORY_KEY = "ai_workspace_keyboard";

export function createKeyboardMemory(storage = null) {
  let data = {};
  try {
    data = JSON.parse(storage?.getItem(MEMORY_KEY) || "{}") || {};
  } catch (_err) {
    data = {};
  }
  const near = (a, b) => Math.abs((Number(a) || 0) - (Number(b) || 0)) <= 1;
  const clean = (s) => ({
    h: Math.round(s.h),
    vh: Math.round(s.vh),
    wrapH: Math.round(s.wrapH),
    lift: Math.max(0, Math.round(s.lift || 0)),
  });

  function remember(width, closed, open) {
    if (!width || !closed || !open) return;
    if (!(closed.wrapH > 0) || !(open.wrapH > 0)) return;
    data[String(width)] = { closed: clean(closed), open: clean(open) };
    try {
      storage?.setItem(MEMORY_KEY, JSON.stringify(data));
    } catch (_err) {
      /* private mode: memory only */
    }
  }

  function predict(base, opening) {
    const entry = base ? data[String(base.w)] : null;
    if (!entry) return null;
    const from = opening ? entry.closed : entry.open;
    const to = opening ? entry.open : entry.closed;
    if (!near(base.h, from.h) || !near(base.vh, from.vh)) return null;
    return { wrapH: to.wrapH, lift: to.lift };
  }

  return { remember, predict, entry: (w) => data[String(w)] || null };
}
