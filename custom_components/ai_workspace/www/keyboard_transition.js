/**
 * Phone keyboard: the composer stays visible and jumps once, the chat holds still.
 *
 * A keyboard movement is one *transition* (1.6.8b9; reworked in 1.6.8b10 after tests in the Android
 * Companion app 2026.12.3, which resizes the WebView on every keyboard frame, and 2026.12.6, where only
 * the visual viewport shrinks).
 *
 * Rule of 1.6.8b10: the focused prompt field never leaves the visible area. When it does, Android scrolls
 * the focused field into view itself, on every keyboard frame and in every scrollable ancestor (the chat,
 * the Home Assistant shell): that was the chat jumping up and down while the keyboard opened. So
 *
 * - Opening, target known (remembered from an earlier transition at this width): on the keyboard's first
 *   frame the composer jumps to its target once (above the keyboard, so inside the still larger visible
 *   area); the chat's height changes once in the same step and its scroll position is corrected once.
 * - Opening, nothing remembered (first time on a device / width): the composer rides on top of the
 *   keyboard (layout keyboard: plain layout, no JS per frame; visual keyboard: the lift per resize event),
 *   the chat text holds its place (scrollTop unchanged) and is corrected once at the end.
 * - Closing: everything stays where it is (the composer above the keyboard that slides away, the area below
 *   it in the panel's background) until the keyboard settled; then one jump to the end position.
 *
 * The end: the viewport size (innerWidth/innerHeight, visualViewport.height/offsetTop; no layout reads)
 * unchanged for STABLE_FRAMES frames and STABLE_MS, or IDLE_MS without any movement, at most MAX_MS.
 * When the final visible height is known (closing: the height before the keyboard; opening: the remembered
 * keyboard) and not reached yet, a pause counts as the end only after STALL_MS (a stalled animation).
 *
 * Two kinds of keyboards:
 * - "layout": the page itself gets smaller (Companion app 2026.12.3, resizes-content).
 * - "visual": only the visual viewport shrinks (Companion app 2026.12.6, Chrome default, iOS). The layout
 *   stays; the composer is lifted by the covered part (keyboardInset, as since 1.6.6).
 *
 * Pure helpers, testable in node (no DOM, no globals):
 *   keyboardInset({ chatBottom, viewportHeight, focused, open }) -> { inset, open }
 *   sampleViewport(win) -> { w, h, vh, top }
 *   createKeyboardTransition({ read, raf, now, onStart, onMove, onEnd, ... }) -> { start, poke, cancel, active }
 *   createKeyboardMemory(storage?) -> { remember, predict, entry }
 *   keyboardKind(base, sample) -> "layout" | "visual"
 */

/** A smaller gap is no keyboard (rounding, a browser toolbar). */
export const KEYBOARD_OPEN_PX = 80;
/** The size must stay the same this long (ms) and for this many frames before a transition ends
 * (a stalled keyboard animation on a slow phone must not count as the end). */
export const STABLE_MS = 160;
export const STABLE_FRAMES = 3;
/** Focus / blur without any size change (keyboard already up, hardware keyboard): end after this. */
export const IDLE_MS = 450;
/** A keyboard that has not reached its known final height yet: this long without movement (ms). */
export const STALL_MS = 500;
/** Within this (px) of the known final visible height the keyboard counts as arrived. */
export const ARRIVED_PX = 2;
/** Never hold the layout longer than this. */
export const MAX_MS = 2000;
/** A remembered keyboard applies while the visible height differs from its state by at most this (px). */
export const PREDICT_TOLERANCE_PX = 48;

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

/** Which keyboard moved: the page itself ("layout", innerHeight changes) or only the visual viewport. */
export function keyboardKind(base, sample) {
  if (base && sample && base.h !== sample.h) return "layout";
  return "visual";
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
 * expect(base, sample, opening) once with onMove: the final visible height if known, else null;
 * onChange(base, sample) on every size change (after onMove; only while following a keyboard without a
 * remembered target, chat.js ignores it otherwise);
 * onEnd(base, sample, { moved, reason }) when the size settled (or MAX_MS / IDLE_MS passed).
 */
export function createKeyboardTransition({
  read,
  raf = (fn) => globalThis.requestAnimationFrame(fn),
  caf = (id) => globalThis.cancelAnimationFrame?.(id),
  now = () => globalThis.performance.now(),
  onStart = () => {},
  onMove = () => {},
  onChange = () => {},
  onEnd = () => {},
  expect = () => null,
  stableMs = STABLE_MS,
  stallMs = STALL_MS,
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
  let goal = null;

  function look() {
    const s = read();
    if (sameSample(s, last)) return false;
    last = s;
    changeAt = now();
    stable = 0;
    if (!moved && !sameSample(s, base)) {
      moved = true;
      const opening = visibleHeight(s) < visibleHeight(base);
      const want = Number(expect(base, s, opening));
      goal = Number.isFinite(want) && want > 0 ? want : null;
      onMove(base, s, opening);
    }
    if (moved) onChange(base, s);
    return true;
  }

  function tick() {
    frame = 0;
    if (!active) return;
    if (!look()) stable += 1;
    const t = now();
    // Not at its known final height yet: a pause is a stalled animation unless it lasts STALL_MS.
    const away = goal != null && last && Math.abs(visibleHeight(last) - goal) > ARRIVED_PX;
    const settled = moved && stable >= stableFrames && t - changeAt >= (away ? stallMs : stableMs);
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
    goal = null;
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
 * Where the keyboard put the layout last time, per window width: so the next opening can jump to its
 * target on the first frame instead of riding on the keyboard.
 *
 *   remember(width, closed, open)  closed/open: { h, vh, wrapH, lift } measured after a settled transition
 *   predict(base, opening, wrapH?) -> the other state's { wrapH, lift } when base is near a remembered
 *     state (PREDICT_TOLERANCE_PX). With the .wrap's height now (wrapH) the target keeps the remembered
 *     difference, so a slightly different start (toolbar, inset) still lands above the keyboard.
 */
const MEMORY_KEY = "ai_workspace_keyboard";

export function createKeyboardMemory(storage = null) {
  let data = {};
  try {
    data = JSON.parse(storage?.getItem(MEMORY_KEY) || "{}") || {};
  } catch (_err) {
    data = {};
  }
  const near = (a, b) => Math.abs((Number(a) || 0) - (Number(b) || 0)) <= PREDICT_TOLERANCE_PX;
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

  function predict(base, opening, wrapH = 0) {
    const entry = base ? data[String(base.w)] : null;
    if (!entry) return null;
    const from = opening ? entry.closed : entry.open;
    const to = opening ? entry.open : entry.closed;
    if (!near(base.h, from.h) || !near(visibleHeight(base), visibleHeight(from))) return null;
    const target = wrapH > 0 ? Math.round(wrapH + (to.wrapH - from.wrapH)) : to.wrapH;
    if (!(target > 0)) return null;
    return { wrapH: target, lift: to.lift };
  }

  return { remember, predict, entry: (w) => data[String(w)] || null };
}
