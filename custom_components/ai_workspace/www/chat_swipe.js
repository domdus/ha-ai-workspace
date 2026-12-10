/**
 * Swipe on the composer to switch between chats with a new (unread) reply. Touch only.
 *
 * Pure helpers (no DOM), so the gesture rules, the target order and the back stack are testable:
 *   swipeStart / swipeMove / swipeEnd – horizontal intent on the composer bar
 *   unreadTargets / nextUnread      – which chat a left swipe opens
 *   createSwipeHistory              – where a right swipe goes back to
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
export const SWIPE_HISTORY_MAX = 20;
export const SWIPE_HINT_KEY = "ai_workspace_swipe_hint";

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

/** The finger lifted: "left" (next unread chat), "right" (back) or null (nothing). */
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

function stamp(value) {
  if (typeof value === "number") return value;
  const parsed = Date.parse(String(value || ""));
  return Number.isFinite(parsed) ? parsed : 0;
}

/**
 * Chats with an unread reply, newest reply first, without the open one.
 * sessions: the chat list ({ id, updated_at }); unreadIds: ids with the unread dot right now
 * (the same rows that drive the dot on the chat-list button). Ids missing from sessions keep
 * their order after the dated ones.
 */
export function unreadTargets(sessions, unreadIds, currentId = "") {
  const byId = new Map();
  (sessions || []).forEach((session, index) => {
    if (session?.id) byId.set(String(session.id), { at: stamp(session.updated_at), index });
  });
  const seen = new Set();
  const ids = [];
  for (const raw of unreadIds || []) {
    const id = String(raw || "");
    if (!id || id === String(currentId || "") || seen.has(id)) continue;
    seen.add(id);
    ids.push(id);
  }
  return ids
    .map((id, order) => ({ id, order, info: byId.get(id) }))
    .sort((a, b) => {
      if (a.info && b.info) return b.info.at - a.info.at || a.info.index - b.info.index;
      if (a.info) return -1;
      if (b.info) return 1;
      return a.order - b.order;
    })
    .map((item) => item.id);
}

export function nextUnread(sessions, unreadIds, currentId = "") {
  return unreadTargets(sessions, unreadIds, currentId)[0] || "";
}

/**
 * Where a right swipe goes: the chat a left swipe came from. Only while the user is still in the
 * chat that swipe opened; any other navigation in between drops the stack.
 */
export function createSwipeHistory(max = SWIPE_HISTORY_MAX) {
  let stack = [];
  return {
    push(from, to) {
      if (!from || !to || from === to) return;
      stack.push({ from: String(from), to: String(to) });
      if (stack.length > max) stack = stack.slice(-max);
    },
    /** The chat to go back to from currentId, or "" (stack empty, or the user went elsewhere). */
    back(currentId, exists = () => true) {
      while (stack.length) {
        const top = stack[stack.length - 1];
        if (top.to !== String(currentId || "")) {
          stack = [];
          return "";
        }
        stack.pop();
        if (exists(top.from)) return top.from;
        // A deleted chat: the one before it is the next way back.
        currentId = top.from;
        if (stack.length && stack[stack.length - 1].to === top.from) continue;
        stack = [];
        return "";
      }
      return "";
    },
    /** A right swipe would go somewhere (no change to the stack). */
    canGoBack(currentId) {
      return Boolean(stack.length && stack[stack.length - 1].to === String(currentId || ""));
    },
    clear() {
      stack = [];
    },
    get size() {
      return stack.length;
    },
  };
}

/** The one-time hint: option on, touch screen, empty input, an unread chat, not shown before. */
export function wantsSwipeHint({ enabled, touch, inputEmpty, hasTarget, seen }) {
  return Boolean(enabled && touch && inputEmpty && hasTarget && !seen);
}
