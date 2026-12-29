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
 *   swipePeekKey / stripPreviewIds  – reuse of a prebuilt preview card, clean clones of the real view
 *   swipeOrder                      – unread (newest first), then pinned, then the rest
 *   createSwipeCarousel             – frozen order per swipe sequence, "next" / "prev"; continues
 *                                     after a pause (all chats reachable), never a dead end
 *   swipeAreaOf / bindComposerSwipe – the touch listeners on the composer (both composer variants)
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
// The preview paints the newest messages only (with the real chat renderer).
export const SWIPE_PREVIEW_MESSAGES = 10;
// Prebuilt preview cards kept for reuse (the two neighbours, plus one being swapped in).
export const SWIPE_PEEK_CARDS_MAX = 3;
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

/**
 * The newest messages the preview paints, as stored (role, content, events, created_at, id): the
 * real chat renderer draws them (markdown, bubbles, tool chips, reply rows), so the preview looks
 * exactly like the chat after the switch. Only the last `limit`, to keep the build cheap.
 */
export function previewMessages(messages, limit = SWIPE_PREVIEW_MESSAGES) {
  return previewPick(messages, limit).shown;
}

function previewPick(messages, limit) {
  const list = (Array.isArray(messages) ? messages : []).filter((message) => message && typeof message === "object");
  const cap = Math.max(1, Number(limit) || SWIPE_PREVIEW_MESSAGES);
  return { shown: list.slice(-cap), more: list.length > cap };
}

/**
 * What the neighbour's preview card shows: from a cached chat (title, agent/model and its newest
 * messages) or, not loaded yet, the title from the chat list and the real loading skeleton (filled
 * in when it arrives). filled: the chat has more than the preview paints, so the preview stands at
 * the bottom (newest message right above the composer) even when its few messages would not fill
 * the card; a short chat starts at the top under the header, as the real view does.
 */
export function swipePeekPlan(entry, fallbackTitle = "") {
  const title = String(entry?.title || fallbackTitle || "");
  const head = {
    title,
    provider: String(entry?.provider || ""),
    model: String(entry?.model || ""),
    effort: String(entry?.effort || ""),
    hasActivity: Boolean(entry?.has_activity),
  };
  // Not loaded yet: skeleton at the bottom too (most chats one swipes to have a history).
  if (!entry || !Array.isArray(entry.messages)) return { ...head, messages: [], skeleton: true, empty: false, filled: true };
  const { shown, more } = previewPick(entry.messages, SWIPE_PREVIEW_MESSAGES);
  return { ...head, messages: shown, skeleton: false, empty: !shown.length, filled: more };
}

/**
 * When a prebuilt preview card can be reused at drag start: same chat content, same usage line,
 * agent/model, draft and size. Anything else builds it again (once, never per frame).
 */
export function swipePeekKey({ signature = "", usage = "", agent = "", model = "", draft = "", width = 0, height = 0, theme = "" } = {}) {
  return JSON.stringify([String(signature), String(usage), String(agent), String(model), String(draft), Math.round(Number(width) || 0), Math.round(Number(height) || 0), String(theme)]);
}

/**
 * A cloned piece of the real chat view becomes part of the preview: no duplicate ids (and no
 * label pointing at one), no form names, no autofocus. Works on any node with querySelectorAll.
 */
export function stripPreviewIds(node) {
  if (!node) return node;
  const all = [node, ...(typeof node.querySelectorAll === "function" ? node.querySelectorAll("[id], [for], [name], [autofocus]") : [])];
  for (const el of all) {
    if (typeof el?.removeAttribute !== "function") continue;
    for (const attr of ["id", "for", "name", "autofocus"]) el.removeAttribute(attr);
  }
  return node;
}

/**
 * Where the preview scrolls to: its end (like the real chat after the switch, pinned to the
 * bottom). Set after building, after a skeleton was replaced, once fonts and markdown are in.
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
 * no wrap-around while swiping, the ends bounce. Opening or reading a chat does not reshuffle it.
 *
 * After `ttl` ms without a swipe the order is refreshed (new unread replies count), and the
 * sequence CONTINUES where the carousel stands (1.6.5b4): the chats behind stay behind (prev), the
 * ones not visited yet follow in the fresh order, so swiping at a reading pace gets past the pins.
 *
 * Never a dead end (1.6.5b10): 1.6.5b4 kept every visited chat behind for good. Once the walk had
 * reached the last chat, "next" found nothing ever again – not even a chat with a new unread
 * reply – and the page-wide carousel (sharedSwipeCarousel) kept that state across remounts, so the
 * swipe looked dead. Now
 *   - an unread chat is always ahead: one that got a reply after it was visited is queued again
 *     (also within the minute, appended at the end, so the frozen part does not reshuffle);
 *   - after a pause with everything visited, "next" starts a new round from the open chat in the
 *     fresh order (unread, pinned, by recency), like before 1.6.5b4; "prev" keeps the way back.
 * `unread(id)` says whether a chat has an unread reply now (the sidebar dot).
 * A fresh start also when the open chat is no longer the one the carousel stands on, or after
 * reset() (a chat opened by other means).
 */
export const SWIPE_SNAPSHOT_TTL_MS = 60_000;

export function createSwipeCarousel(ttl = SWIPE_SNAPSHOT_TTL_MS) {
  let ids = [];
  let index = -1;
  let last = 0;
  let live = false;
  const standing = (current) => live && current === (index >= 0 ? ids[index] : "");
  const orderOf = (build, current) =>
    ((typeof build === "function" ? build(current) : []) || []).map((id) => String(id || "")).filter(Boolean);
  const isUnread = (unread, id) => {
    try {
      return typeof unread === "function" && Boolean(unread(id));
    } catch (_error) {
      return false;
    }
  };
  // The snapshot a swipe in `dir` works on: kept (plus new unread), continued, a new round or new.
  const plan = (current, build, now, dir, unread) => {
    const order = orderOf(build, current);
    const others = order.filter((id) => id !== current);
    if (standing(current)) {
      if (now - last < ttl) {
        const queued = new Set(ids.slice(index + 1));
        const extra = others.filter((id) => !queued.has(id) && isUnread(unread, id));
        return { list: extra.length ? [...ids, ...extra] : ids, at: index };
      }
      const behind = ids.slice(0, index + 1);
      const seen = new Set(behind);
      const ahead = others.filter((id) => !seen.has(id) || isUnread(unread, id));
      if (ahead.length || dir === "prev") return { list: [...behind, ...ahead], at: index };
      // Every chat visited and nothing new: a new round from here (never a dead end).
    }
    return {
      list: current ? [current, ...others] : order,
      at: current ? 0 : -1,
    };
  };
  const walk = (list, at, dir, exists) => {
    const delta = dir === "next" ? 1 : -1;
    for (let i = at + delta; i >= 0 && i < list.length; i += delta) {
      if (list[i] && list[i] !== list[at] && exists(list[i])) return i;
    }
    return -1;
  };
  return {
    /**
     * One swipe (step: "next" | "prev", see swipeStepOf). build(currentId) gives the current order
     * (swipeOrder); exists(id) says the chat still exists; unread(id) whether it has an unread
     * reply. Returns the chat to open, or "" (an end: bounce).
     */
    step(dir, { currentId = "", build, exists = () => true, unread, now = Date.now() } = {}) {
      const current = String(currentId || "");
      const { list, at } = plan(current, build, now, dir, unread);
      ids = list;
      index = at;
      live = true;
      last = now;
      const found = walk(ids, index, dir, exists);
      if (found < 0) return "";
      index = found;
      return ids[found];
    },
    reset() {
      ids = [];
      index = -1;
      live = false;
    },
    /** A swipe in dir would go somewhere right now (no change to the snapshot). */
    peek(dir, { currentId = "", build, exists = () => true, unread, now = Date.now() } = {}) {
      const { list, at } = plan(String(currentId || ""), build, now, dir, unread);
      const found = walk(list, at, dir, exists);
      return found < 0 ? "" : list[found];
    },
    get snapshot() {
      return live ? { ids: [...ids], index, at: last } : null;
    },
  };
}

/**
 * One carousel per page (the module is loaded once): a remount of the chat view (settings
 * change, the app coming back) keeps the swipe sequence instead of starting over at the top.
 */
let sharedCarousel = null;
export function sharedSwipeCarousel() {
  if (!sharedCarousel) sharedCarousel = createSwipeCarousel();
  return sharedCarousel;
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

/**
 * The touch starts on the input row (standard: .composer-row, HA components: .composer-field),
 * not on the attach menu, the attachment chips or the "next" row. `path` is event.composedPath()
 * (from the target up; through the shadow roots of ha-textarea / ha-icon-button).
 */
export function swipeAreaOf(path) {
  let area = false;
  for (const node of path || []) {
    const cls = node?.classList;
    if (!cls) continue;
    if (cls.contains("attach-menu") || cls.contains("attach-row") || cls.contains("next-row")) return false;
    if (cls.contains("composer-row") || cls.contains("composer-field")) area = true;
    if (cls.contains("composer")) break;
  }
  return area;
}

/**
 * The gesture listeners on the composer form (capture, so ha-textarea / buttons cannot swallow
 * them). The view side comes in through `hooks`:
 *   allowed()       option on, not the floating chat, sidebar list there
 *   busy()          a drag or its snap is still running
 *   inputEmpty()    nothing typed, no dictation
 *   viewport()      screen width (edge exclusion)
 *   begin()         the drag became horizontal: the view starts to follow the finger
 *   move(dx)        follow
 *   hasTarget(dir)  a chat to go to on that side ("right" = next, "left" = back)
 *   width()         the card width for the commit threshold
 *   commit(dir) / cancel(dir)
 * A throwing hook never leaves the gesture stuck: it is logged (console.error) and the drag is
 * cancelled. Returns { state, unbind, clickBlocked }.
 */
export function bindComposerSwipe(form, hooks, { now = () => performance.now(), log = console } = {}) {
  let swipe = null;
  let clickBlock = 0;
  const report = (where, error) => {
    try {
      log?.error?.(`[ai_workspace] composer swipe (${where}) failed:`, error);
    } catch (_error) {
      // never let logging break the composer
    }
  };
  const safe = (where, fn) => (event) => {
    try {
      fn(event);
    } catch (error) {
      report(where, error);
      const was = swipe;
      swipe = null;
      if (was?.phase === "horizontal") {
        try {
          settle("cancel", hooks.cancel?.(""));
        } catch (inner) {
          report("cancel", inner);
        }
      }
    }
  };
  // commit / cancel are async in the view: a rejection is logged too.
  const settle = (where, value) => {
    if (value && typeof value.then === "function") value.then(null, (error) => report(where, error));
  };
  const pathOf = (event) => (typeof event.composedPath === "function" ? event.composedPath() : [event.target]);
  const listeners = [
    ["pointerdown", safe("pointerdown", (event) => {
      swipe = null;
      if (hooks.busy?.()) return;
      if (!hooks.allowed?.() || !swipeAreaOf(pathOf(event))) return;
      const started = swipeStart({
        enabled: true,
        pointerType: event.pointerType,
        isPrimary: event.isPrimary,
        x: event.clientX,
        y: event.clientY,
        width: hooks.viewport?.() || 0,
        inputEmpty: Boolean(hooks.inputEmpty?.()),
      });
      if (!started) return;
      started.pointerId = event.pointerId;
      started.samples = swipeTrack([], event.timeStamp || now(), event.clientX);
      swipe = started;
    }), { capture: true, passive: true }],
    ["pointermove", safe("pointermove", (event) => {
      if (!swipe || event.pointerId !== swipe.pointerId) return;
      const before = swipe.phase;
      const samples = swipeTrack(swipe.samples, event.timeStamp || now(), event.clientX);
      swipe = { ...swipeMove(swipe, event.clientX, event.clientY), samples };
      if (swipe.phase === "cancelled") {
        swipe = null;
        if (before === "horizontal") settle("cancel", hooks.cancel?.(""));
        return;
      }
      if (swipe.phase !== "horizontal") return;
      if (before !== "horizontal") hooks.begin?.();
      hooks.move?.(swipe.dx);
    }), { capture: true, passive: true }],
  ];
  const endSwipe = (event) => {
    if (!swipe || event.pointerId !== swipe.pointerId) return;
    const state = swipe;
    swipe = null;
    if (state.phase !== "horizontal") return;
    // A horizontal drag is never a tap on mic, attach or send.
    clickBlock = now() + SWIPE_CLICK_BLOCK_MS;
    if (event.type === "pointercancel") {
      settle("cancel", hooks.cancel?.(""));
      return;
    }
    const moved = swipeMove(state, event.clientX, event.clientY);
    const samples = swipeTrack(state.samples, event.timeStamp || now(), event.clientX);
    const release = swipeRelease({
      dx: moved.dx,
      dy: moved.dy,
      width: hooks.width?.() || 0,
      velocity: swipeVelocity(samples),
      hasTarget: Boolean(hooks.hasTarget?.(swipeDirOf(moved.dx))),
    });
    if (release.commit) settle("commit", hooks.commit?.(release.dir));
    else settle("cancel", hooks.cancel?.(release.dir));
  };
  listeners.push(
    ["pointerup", safe("pointerup", endSwipe), { capture: true, passive: true }],
    ["pointercancel", safe("pointercancel", endSwipe), { capture: true, passive: true }],
    // While the view follows the finger: no text selection, no scroll, no synthetic click/focus.
    ["touchmove", safe("touchmove", (event) => {
      if (swipe?.phase === "horizontal" && event.cancelable) event.preventDefault();
    }), { capture: true, passive: false }],
    ["touchend", safe("touchend", (event) => {
      if (now() < clickBlock && event.cancelable) event.preventDefault();
    }), { capture: true, passive: false }],
    ["click", safe("click", (event) => {
      if (now() >= clickBlock) return;
      clickBlock = 0;
      event.preventDefault();
      event.stopPropagation();
    }), { capture: true }],
  );
  for (const [type, fn, opts] of listeners) form.addEventListener(type, fn, opts);
  return {
    get state() {
      return swipe;
    },
    clickBlocked: () => now() < clickBlock,
    unbind() {
      for (const [type, fn, opts] of listeners) form.removeEventListener(type, fn, opts);
    },
  };
}
