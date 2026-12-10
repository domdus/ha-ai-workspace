/**
 * Swipe on the composer to switch between chats (a carousel over all chats). Touch only.
 *
 * Pure helpers (no DOM), so the gesture rules, the order and the carousel are testable:
 *   swipeStart / swipeMove / swipeEnd – horizontal intent on the composer bar
 *   swipeOrder                      – unread (newest first), then pinned, then the rest
 *   swipeStepOf                     – finger direction → carousel step (left = next, right = back)
 *   createSwipeCarousel             – frozen order per swipe sequence, "next" / "prev"
 *   swipeNudgeFrames                – the first-time hint animation
 */

// Touches that start this close to the left/right screen edge belong to the system back gesture.
export const SWIPE_EDGE_PX = 24;
// Movement before the direction is decided (taps and small jitters stay taps).
export const SWIPE_SLOP_PX = 10;
// Horizontal distance that switches the chat on release.
export const SWIPE_TRIGGER_PX = 64;
// Horizontal only while |dx| >= |dy| * ratio (about 34° from the horizontal).
export const SWIPE_RATIO = 1.5;
// How far the composer follows the finger, at most.
export const SWIPE_FOLLOW_MAX_PX = 56;
const SWIPE_FOLLOW_FACTOR = 0.35;
export const SWIPE_HINT_KEY = "ai_workspace_swipe_hint";
// After a horizontal drag, the click it would synthesize on mic/attach/send is swallowed this long.
export const SWIPE_CLICK_BLOCK_MS = 300;

/**
 * A touch went down on the composer. Returns the gesture state, or null when the gesture does not
 * apply: option off, not a touch, not the primary pointer, text in the input, or at a screen edge.
 */
export function swipeStart({ enabled = true, pointerType = "touch", isPrimary = true, x, y, width, inputEmpty }) {
  if (!enabled || !isPrimary) return null;
  if (pointerType !== "touch") return null;
  if (!inputEmpty) return null;
  if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
  const w = Number(width) || 0;
  if (x < SWIPE_EDGE_PX) return null;
  if (w && x > w - SWIPE_EDGE_PX) return null;
  return { x0: x, y0: y, dx: 0, dy: 0, phase: "pending" };
}

/**
 * The finger moved. phase: "pending" until the slop is passed, then "horizontal" (the gesture owns
 * the touch) or "cancelled" (vertical scroll or a diagonal: left to the browser for good).
 */
export function swipeMove(state, x, y) {
  if (!state || state.phase === "cancelled") return state;
  const dx = x - state.x0;
  const dy = y - state.y0;
  const next = { ...state, dx, dy };
  if (state.phase === "pending") {
    const ax = Math.abs(dx);
    const ay = Math.abs(dy);
    if (ax < SWIPE_SLOP_PX && ay < SWIPE_SLOP_PX) return next;
    next.phase = ax >= ay * SWIPE_RATIO ? "horizontal" : "cancelled";
  }
  return next;
}

/** The finger lifted: "left" / "right" (the direction the finger moved) or null (nothing). */
export function swipeEnd(state, x, y) {
  if (!state) return null;
  const done = Number.isFinite(x) && Number.isFinite(y) ? swipeMove(state, x, y) : state;
  if (done.phase !== "horizontal") return null;
  if (Math.abs(done.dx) < SWIPE_TRIGGER_PX) return null;
  if (Math.abs(done.dx) < Math.abs(done.dy) * SWIPE_RATIO) return null;
  return done.dx < 0 ? "left" : "right";
}

/** How far the composer moves under the finger: damped, capped. */
export function swipeFollow(dx) {
  const value = Number(dx) || 0;
  const moved = Math.min(SWIPE_FOLLOW_MAX_PX, Math.abs(value) * SWIPE_FOLLOW_FACTOR);
  return value < 0 ? -moved : moved;
}

/**
 * Gallery / carousel model (as in 1.6.4b23; 1.6.4b24 had it swapped, back since 1.6.4b25):
 * finger right→left ("left", bar pushed to the left) = the next chat in the carousel order;
 * left→right ("right") = previous / back.
 */
export function swipeStepOf(dir) {
  if (dir === "left") return "next";
  if (dir === "right") return "prev";
  return "";
}

function stamp(value) {
  if (typeof value === "number") return value;
  const parsed = Date.parse(String(value || ""));
  return Number.isFinite(parsed) ? parsed : 0;
}

/**
 * The swipe order over all chats (1.6.4b23):
 *   1. chats with an unread reply, newest reply first,
 *   2. pinned chats, in the sidebar's pin order,
 *   3. all other chats, by recency (the sidebar order).
 * chats: the sidebar list in its order ({ id, pinned, unread, updated_at }). The open chat is left
 * out here; the carousel puts it at the start of a swipe sequence.
 */
export function swipeOrder(chats, currentId = "") {
  const current = String(currentId || "");
  const seen = new Set();
  const unread = [];
  const pinned = [];
  const rest = [];
  (chats || []).forEach((chat, index) => {
    const id = String(chat?.id || "");
    if (!id || id === current || seen.has(id)) return;
    seen.add(id);
    if (chat.unread) unread.push({ id, at: stamp(chat.updated_at), index });
    else if (chat.pinned) pinned.push(id);
    else rest.push(id);
  });
  unread.sort((a, b) => b.at - a.at || a.index - b.index);
  return [...unread.map((item) => item.id), ...pinned, ...rest];
}

/** Chats with an unread reply, newest first, without the open one (kept for the hint and tests). */
export function unreadTargets(chats, currentId = "") {
  return swipeOrder((chats || []).filter((chat) => chat?.unread), currentId);
}

/**
 * A carousel over all chats with a frozen order. The first swipe of a sequence takes a snapshot:
 * [open chat, ...swipeOrder()]. "next" goes forward, "prev" back to where the sequence began;
 * no wrap-around, the ends bounce. Opening or reading a chat does not reshuffle it while swiping.
 * The snapshot is dropped after `ttl` ms without a swipe, when the open chat is no longer the one
 * the carousel stands on, or by reset() (a chat opened by other means).
 */
export const SWIPE_SNAPSHOT_TTL_MS = 60_000;

export function createSwipeCarousel(ttl = SWIPE_SNAPSHOT_TTL_MS) {
  let ids = [];
  let index = -1;
  let last = 0;
  let live = false;
  const valid = (currentId, now) =>
    live && now - last < ttl && String(currentId || "") === (index >= 0 ? ids[index] : "");
  return {
    /**
     * One swipe (step: "next" | "prev", see swipeStepOf). build(currentId) gives the current order (swipeOrder); exists(id) says the chat
     * still exists. Returns the chat to open, or "" (an end: bounce).
     */
    step(dir, { currentId = "", build, exists = () => true, now = Date.now() } = {}) {
      const current = String(currentId || "");
      if (!valid(current, now)) {
        const order = (typeof build === "function" ? build(current) : []) || [];
        ids = current ? [current, ...order.filter((id) => id !== current)] : [...order];
        index = current ? 0 : -1;
        live = true;
      }
      last = now;
      const delta = dir === "next" ? 1 : -1;
      for (let at = index + delta; at >= 0 && at < ids.length; at += delta) {
        if (!exists(ids[at])) continue;
        index = at;
        return ids[at];
      }
      return "";
    },
    reset() {
      ids = [];
      index = -1;
      live = false;
    },
    /** A swipe in dir would go somewhere right now (no change to the snapshot). */
    peek(dir, { currentId = "", build, exists = () => true, now = Date.now() } = {}) {
      const current = String(currentId || "");
      let list = ids;
      let at = index;
      if (!valid(current, now)) {
        const order = (typeof build === "function" ? build(current) : []) || [];
        list = current ? [current, ...order.filter((id) => id !== current)] : [...order];
        at = current ? 0 : -1;
      }
      const delta = dir === "next" ? 1 : -1;
      for (let i = at + delta; i >= 0 && i < list.length; i += delta) if (exists(list[i])) return list[i];
      return "";
    },
    get snapshot() {
      return live ? { ids: [...ids], index, at: last } : null;
    },
  };
}

// First-time hint: the composer slides ~40px left (towards "next") and springs back, twice.
export const SWIPE_NUDGE_PX = 40;
export const SWIPE_NUDGE_MS = 1700;

/** Keyframes for the hint nudge (Web Animations), or [] with reduced motion (text only). */
export function swipeNudgeFrames(reduceMotion = false) {
  if (reduceMotion) return [];
  const x = (px) => ({ transform: `translateX(${px}px)` });
  const out = -SWIPE_NUDGE_PX;
  return [
    { ...x(0), offset: 0 },
    { ...x(out), offset: 0.16, easing: "cubic-bezier(0.3, 0.7, 0.4, 1)" },
    { ...x(6), offset: 0.3 },
    { ...x(0), offset: 0.38 },
    { ...x(0), offset: 0.56 },
    { ...x(out), offset: 0.72, easing: "cubic-bezier(0.3, 0.7, 0.4, 1)" },
    { ...x(6), offset: 0.86 },
    { ...x(0), offset: 1 },
  ];
}

/** The one-time hint: option on, touch screen, empty input, another chat to go to, not shown before. */
export function wantsSwipeHint({ enabled, touch, inputEmpty, hasTarget, seen }) {
  return Boolean(enabled && touch && inputEmpty && hasTarget && !seen);
}
