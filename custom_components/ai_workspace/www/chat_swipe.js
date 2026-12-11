/**
 * Swipe on the composer to switch between chats (a carousel over all chats). Touch only.
 *
 * Pure helpers (no DOM), so the gesture rules, the order and the carousel are testable:
 *   swipeStart / swipeMove          – horizontal intent on the composer bar
 *   swipeStepOf                     – finger direction → carousel step (Android gesture bar:
 *                                     left→right = next, right→left = back)
 *   swipeFrame / swipeRelease       – the whole chat view follows the finger, the neighbour slides
 *                                     in as a preview; commit (~35 % / flick) or spring back
 *   swipePeekPlan / createPeekStore – what the preview shows (cache or skeleton)
 *   swipeOrder                      – unread (newest first), then pinned, then the rest
 *   createSwipeCarousel             – frozen order per swipe sequence, "next" / "prev"
 *   swipeNudgeFrames                – the first-time hint animation
 */

// Touches that start this close to the left/right screen edge belong to the system back gesture.
export const SWIPE_EDGE_PX = 24;
// Movement before the direction is decided (taps and small jitters stay taps).
export const SWIPE_SLOP_PX = 10;
// Horizontal only while |dx| >= |dy| * ratio (about 34° from the horizontal).
export const SWIPE_RATIO = 1.5;
// Release: commit past this share of the width, or on a flick at least this fast (px/ms) …
export const SWIPE_COMMIT_SHARE = 0.35;
export const SWIPE_FLICK_SPEED = 0.45;
// … that also moved at least this far (a twitch is no flick).
export const SWIPE_FLICK_MIN_PX = 24;
// Velocity from the finger samples of the last this many ms.
export const SWIPE_VELOCITY_WINDOW_MS = 90;
// Snap (commit or spring back), ease-out; 0 with prefers-reduced-motion.
export const SWIPE_SNAP_MS = 250;
export const SWIPE_SNAP_EASING = "cubic-bezier(0.2, 0.8, 0.2, 1)";
// Gap between the two chat cards while dragging, and the subtle "card" look (Android recents).
export const SWIPE_GAP_PX = 16;
export const SWIPE_SCALE_MIN = 0.94;
export const SWIPE_RADIUS_PX = 18;
// At an end (nothing to go to): rubber band, at most this share of the width.
export const SWIPE_RUBBER_SHARE = 0.12;
// The preview shows the newest messages only.
export const SWIPE_PREVIEW_MESSAGES = 10;
// Per message, keeping its end (the part the real view shows at the bottom).
const PREVIEW_TEXT_CAP = 1200;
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

/** Which way the finger moved: "right" (dx > 0), "left" (dx < 0) or "" (not at all). */
export function swipeDirOf(dx) {
  const value = Number(dx) || 0;
  if (value > 0) return "right";
  if (value < 0) return "left";
  return "";
}

/**
 * Android gesture-bar model (since 1.6.4b26): finger left→right ("right") switches to the NEXT chat
 * in the carousel order – the open chat slides out to the right, the next one comes in from the
 * left. Right→left ("left") goes back to the chat you came from (it comes in from the right).
 */
export function swipeStepOf(dir) {
  if (dir === "right") return "next";
  if (dir === "left") return "prev";
  return "";
}

/** Finger samples for the release velocity: [{ t, x }], only the last SWIPE_VELOCITY_WINDOW_MS. */
export function swipeTrack(samples, t, x) {
  const list = Array.isArray(samples) ? samples : [];
  if (!Number.isFinite(t) || !Number.isFinite(x)) return list;
  const next = [...list, { t, x }];
  while (next.length > 2 && t - next[0].t > SWIPE_VELOCITY_WINDOW_MS) next.shift();
  return next;
}

/** px/ms from the samples (positive = to the right), 0 without enough of them. */
export function swipeVelocity(samples) {
  const list = Array.isArray(samples) ? samples : [];
  if (list.length < 2) return 0;
  const first = list[0];
  const last = list[list.length - 1];
  const dt = last.t - first.t;
  if (!(dt > 0)) return 0;
  return (last.x - first.x) / dt;
}

/**
 * The finger lifted after a horizontal drag. dir: which way the finger went; step: "next" / "prev";
 * commit: switch (past ~35 % of the width, or a flick that way), otherwise spring back. Never
 * commits without a target (an end), a flick against the drag cancels, a drag that drifted mostly
 * vertical by the release cancels too.
 */
export function swipeRelease({ dx = 0, dy = 0, width = 0, velocity = 0, hasTarget = true } = {}) {
  const x = Number(dx) || 0;
  const dir = swipeDirOf(x);
  const step = swipeStepOf(dir);
  const out = { dir, step, commit: false };
  if (!dir || !hasTarget) return out;
  const ax = Math.abs(x);
  if (ax < Math.abs(Number(dy) || 0) * SWIPE_RATIO) return out;
  const w = Math.max(1, Number(width) || 0);
  const v = Number(velocity) || 0;
  const flick = Math.abs(v) >= SWIPE_FLICK_SPEED;
  if (flick && Math.sign(v) !== Math.sign(x)) return out;
  out.commit = ax >= w * SWIPE_COMMIT_SHARE || (flick && ax >= SWIPE_FLICK_MIN_PX);
  return out;
}

/** At an end: the view gives a little, ever less, never past SWIPE_RUBBER_SHARE of the width. */
export function swipeRubber(dx, width) {
  const x = Number(dx) || 0;
  const limit = Math.max(1, (Number(width) || 0) * SWIPE_RUBBER_SHARE);
  const a = Math.abs(x) * 0.5;
  const moved = (limit * a) / (a + limit);
  return x < 0 ? -moved : moved;
}

/**
 * Where the two cards stand while dragging (dx from the start, width of the chat view):
 *   x       – the open chat (translateX)
 *   peekX   – the neighbour's preview, right next to it (null at an end: no preview)
 *   scale   – both cards shrink a little (to SWIPE_SCALE_MIN), radius – rounded corners
 */
export function swipeFrame(dx, width, { hasTarget = true } = {}) {
  const w = Math.max(1, Number(width) || 0);
  const raw = Number(dx) || 0;
  const x = hasTarget ? Math.max(-(w + SWIPE_GAP_PX), Math.min(w + SWIPE_GAP_PX, raw)) : swipeRubber(raw, w);
  const lift = Math.min(1, (Math.abs(x) / w) * 3);
  const scale = 1 - (1 - SWIPE_SCALE_MIN) * (hasTarget ? lift : lift * 0.5);
  const radius = Math.round(SWIPE_RADIUS_PX * lift * 10) / 10;
  const peekX = hasTarget && raw ? x - Math.sign(raw) * (w + SWIPE_GAP_PX) : null;
  return { x, peekX, scale, radius };
}

/** The end of a snap: commit → open chat out, preview at 0; spring back → both where they began. */
export function swipeSnapTarget(commit, dir, width) {
  const w = Math.max(1, Number(width) || 0);
  const sign = dir === "right" ? 1 : dir === "left" ? -1 : 0;
  if (!sign) return { x: 0, peekX: null, scale: 1, radius: 0 };
  const x = commit ? sign * (w + SWIPE_GAP_PX) : 0;
  return { x, peekX: x - sign * (w + SWIPE_GAP_PX), scale: 1, radius: 0 };
}

/** Snap duration: ~250 ms ease-out, none with prefers-reduced-motion. */
export function swipeSnapMs(reduceMotion = false) {
  return reduceMotion ? 0 : SWIPE_SNAP_MS;
}

function previewText(content) {
  let text = String(content || "");
  text = text.replace(/```[\s\S]*?(```|$)/g, " … ");
  text = text.replace(/!\[[^\]]*\]\([^)]*\)/g, " ");
  text = text.replace(/\[([^\]]*)\]\([^)]*\)/g, "$1");
  text = text.replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+[.)])\s+/gm, "");
  text = text.replace(/[*_`~]+/g, "");
  // Line breaks stay (paragraphs as in the real view), runs of spaces and blank lines shrink.
  text = text.replace(/\r\n?/g, "\n").replace(/[^\S\n]+/g, " ").replace(/ ?\n ?/g, "\n");
  text = text.replace(/\n{3,}/g, "\n\n").trim();
  // The real view at the bottom shows the END of a long reply: keep the tail, not the start.
  if (text.length > PREVIEW_TEXT_CAP) text = `…${text.slice(-(PREVIEW_TEXT_CAP - 1)).trimStart()}`;
  return text;
}

/** The newest user / assistant messages with text, as plain text (no markdown work while dragging). */
export function previewMessages(messages, limit = SWIPE_PREVIEW_MESSAGES) {
  return previewPick(messages, limit).shown;
}

function previewPick(messages, limit) {
  const out = [];
  let more = false;
  const list = Array.isArray(messages) ? messages : [];
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const message = list[i];
    const role = message?.role;
    if (role !== "user" && role !== "assistant") continue;
    const text = previewText(message.content);
    if (!text) continue;
    if (out.length >= limit) {
      more = true;
      break;
    }
    out.push({ role, text });
  }
  return { shown: out.reverse(), more };
}

/**
 * What the neighbour's preview card shows: from a cached chat (title + its newest messages) or,
 * not loaded yet, the title from the chat list and skeleton lines (filled in when it arrives).
 * filled: the chat has more than the preview shows, so the preview stands at the bottom (newest
 * message right above the composer) even when its few messages would not fill the card; a short
 * chat starts at the top under the header, as the real view does.
 */
export function swipePeekPlan(entry, fallbackTitle = "") {
  const title = String(entry?.title || fallbackTitle || "");
  // Not loaded yet: skeleton lines at the bottom too (most chats one swipes to have a history).
  if (!entry || !Array.isArray(entry.messages)) return { title, messages: [], skeleton: true, empty: false, filled: true };
  const { shown, more } = previewPick(entry.messages, SWIPE_PREVIEW_MESSAGES);
  return { title, messages: shown, skeleton: false, empty: !shown.length, filled: more };
}

/**
 * Where the preview log scrolls to: its end (like the real chat after the switch, pinned to the
 * bottom). Set after building, after a skeleton was replaced and once fonts are in.
 */
export function swipePeekScrollTop(scrollHeight, clientHeight) {
  return Math.max(0, (Number(scrollHeight) || 0) - (Number(clientHeight) || 0));
}

/**
 * Newest pages of chats seen or prefetched in this panel (memory only, a few chats), so a preview
 * and the switch after it paint at once. Same rows as the browser cache (trimChatForCache).
 */
export const SWIPE_PEEK_STORE_MAX = 12;
export const SWIPE_PEEK_FRESH_MS = 30_000;

export function createPeekStore(max = SWIPE_PEEK_STORE_MAX) {
  const rows = new Map();
  return {
    get(id) {
      return rows.get(String(id || ""))?.row || null;
    },
    set(id, row, now = Date.now()) {
      const key = String(id || "");
      if (!key || !row) return;
      rows.delete(key);
      rows.set(key, { row, at: now });
      while (rows.size > max) rows.delete(rows.keys().next().value);
    },
    /** Loaded within maxAge: no new prefetch needed. */
    fresh(id, now = Date.now(), maxAge = SWIPE_PEEK_FRESH_MS) {
      const hit = rows.get(String(id || ""));
      return Boolean(hit && now - hit.at < maxAge);
    },
    drop(id) {
      rows.delete(String(id || ""));
    },
    clear() {
      rows.clear();
    },
    get size() {
      return rows.size;
    },
  };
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

// First-time hint: the chat view slides ~40px to the right (towards "next") and springs back, twice.
export const SWIPE_NUDGE_PX = 40;
export const SWIPE_NUDGE_MS = 1700;

/** Keyframes for the hint nudge (Web Animations), or [] with reduced motion (text only). */
export function swipeNudgeFrames(reduceMotion = false) {
  if (reduceMotion) return [];
  const x = (px) => ({ transform: `translateX(${px}px)` });
  const out = SWIPE_NUDGE_PX;
  return [
    { ...x(0), offset: 0 },
    { ...x(out), offset: 0.16, easing: "cubic-bezier(0.3, 0.7, 0.4, 1)" },
    { ...x(-6), offset: 0.3 },
    { ...x(0), offset: 0.38 },
    { ...x(0), offset: 0.56 },
    { ...x(out), offset: 0.72, easing: "cubic-bezier(0.3, 0.7, 0.4, 1)" },
    { ...x(-6), offset: 0.86 },
    { ...x(0), offset: 1 },
  ];
}

/** The one-time hint: option on, touch screen, empty input, another chat to go to, not shown before. */
export function wantsSwipeHint({ enabled, touch, inputEmpty, hasTarget, seen }) {
  return Boolean(enabled && touch && inputEmpty && hasTarget && !seen);
}
