/**
 * Swipe on the composer between chats (1.6.4b22, all chats as a carousel since 1.6.4b23, Android
 * gesture-bar style with the whole view and a live preview since 1.6.4b26): gesture recognition
 * (edge exclusion, empty input, taps and vertical scroll untouched), direction mapping, commit /
 * cancel thresholds and flicks, rubber band at the ends, preview from cache vs skeleton, seamless
 * swap, order (unread, pinned, rest), frozen snapshot, hint nudge, reduced motion, option off.
 * Run: node tests/test_chat_swipe.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { trimChatForCache, sameChat } from "../custom_components/ai_workspace/www/chat_cache.js";
import {
  SWIPE_EDGE_PX,
  SWIPE_SLOP_PX,
  SWIPE_HINT_KEY,
  SWIPE_COMMIT_SHARE,
  SWIPE_FLICK_SPEED,
  SWIPE_FLICK_MIN_PX,
  SWIPE_SNAP_MS,
  SWIPE_GAP_PX,
  SWIPE_SCALE_MIN,
  SWIPE_RUBBER_SHARE,
  SWIPE_PREVIEW_MESSAGES,
  SWIPE_PEEK_STORE_MAX,
  SWIPE_PEEK_FRESH_MS,
  swipeStart,
  swipeMove,
  swipeDirOf,
  swipeStepOf,
  swipeTrack,
  swipeVelocity,
  swipeRelease,
  swipeRubber,
  swipeFrame,
  swipeSnapTarget,
  swipeSnapMs,
  previewMessages,
  swipePeekPlan,
  swipePeekKey,
  stripPreviewIds,
  SWIPE_PEEK_CARDS_MAX,
  swipePeekScrollTop,
  createPeekStore,
  SWIPE_SNAPSHOT_TTL_MS,
  SWIPE_NUDGE_PX,
  SWIPE_NUDGE_MS,
  SWIPE_CLICK_BLOCK_MS,
  swipeOrder,
  unreadTargets,
  createSwipeCarousel,
  sharedSwipeCarousel,
  swipeNudgeFrames,
  wantsSwipeHint,
} from "../custom_components/ai_workspace/www/chat_swipe.js";

const W = 400;
const touch = (x, y = 600, extra = {}) => swipeStart({ x, y, width: W, inputEmpty: true, ...extra });

// A drag over the composer: the release decision (width W, no flick unless given).
function drag(x0, y0, points, { velocity = 0, hasTarget = true } = {}) {
  let state = touch(x0, y0);
  assert.ok(state, "gesture starts");
  for (const [x, y] of points) state = swipeMove(state, x, y);
  if (state.phase !== "horizontal") return null;
  return swipeRelease({ dx: state.dx, dy: state.dy, width: W, velocity, hasTarget });
}
const far = Math.ceil(W * SWIPE_COMMIT_SHARE);

// --- Start: touch only, primary, empty input, not at the screen edges, option on ---
assert.ok(touch(200));
assert.equal(touch(SWIPE_EDGE_PX - 1), null, "left edge: Android back gesture");
assert.equal(touch(W - SWIPE_EDGE_PX + 1), null, "right edge: Android back gesture");
assert.ok(touch(SWIPE_EDGE_PX), "just inside the left edge zone counts");
assert.ok(touch(W - SWIPE_EDGE_PX), "just inside the right edge zone counts");
assert.equal(touch(200, 600, { inputEmpty: false }), null, "text in the input: normal cursor/selection");
assert.equal(touch(200, 600, { pointerType: "mouse" }), null, "mouse: no gesture");
assert.equal(touch(200, 600, { pointerType: "pen" }), null, "pen: no gesture");
assert.equal(touch(200, 600, { isPrimary: false }), null, "second finger: no gesture");
assert.equal(touch(200, 600, { enabled: false }), null, "option off: no gesture");
assert.equal(swipeStart({ x: NaN, y: 1, width: W, inputEmpty: true }), null);

// --- Direction (Android gesture bar): finger left→right = next chat, right→left = back ---
assert.equal(swipeStepOf("right"), "next", "finger left→right: next chat (comes in from the left)");
assert.equal(swipeStepOf("left"), "prev", "finger right→left: back to where you came from");
assert.equal(swipeStepOf(null), "");
assert.equal(swipeDirOf(30), "right");
assert.equal(swipeDirOf(-30), "left");
assert.equal(swipeDirOf(0), "");
{
  const next = drag(60, 600, [[100, 601], [60 + far, 602]]);
  assert.deepEqual(next, { dir: "right", step: "next", commit: true });
  const back = drag(340, 600, [[300, 599], [340 - far, 598]]);
  assert.deepEqual(back, { dir: "left", step: "prev", commit: true });
}
// A tap (no movement, or a small jitter) is never a swipe: mic, attach, send, pickers keep their tap.
assert.equal(drag(200, 600, [[200, 600]]), null);
assert.equal(drag(200, 600, [[204, 603], [206, 602]]), null);
let jitter = swipeMove(touch(200), 200 + SWIPE_SLOP_PX - 1, 600);
assert.equal(jitter.phase, "pending", "within the slop the direction is still open");
// Vertical scroll: cancelled for good, even if it later moves sideways.
let vertical = swipeMove(touch(200), 202, 560);
assert.equal(vertical.phase, "cancelled");
vertical = swipeMove(vertical, 60, 560);
assert.equal(vertical.phase, "cancelled");
// Diagonal (about 45°): not horizontal enough.
assert.equal(drag(300, 600, [[280, 580], [200, 500]]), null);

// --- Commit / cancel on release: ~35 % of the width, or a flick that way ---
assert.equal(SWIPE_COMMIT_SHARE, 0.35);
assert.equal(drag(40, 600, [[60, 600], [40 + far - 2, 600]]).commit, false, "just short: springs back");
assert.equal(drag(40, 600, [[60, 600], [40 + far, 600]]).commit, true, "past ~35 %: switches");
assert.equal(drag(360, 600, [[340, 600], [360 - far + 2, 600]]).commit, false);
assert.equal(drag(360, 600, [[340, 600], [360 - far, 600]]).commit, true);
// Flick: short but fast in the drag direction switches; a twitch or a flick against it does not.
assert.equal(drag(100, 600, [[115, 600], [160, 600]], { velocity: SWIPE_FLICK_SPEED }).commit, true, "flick right");
assert.equal(drag(300, 600, [[285, 600], [240, 600]], { velocity: -SWIPE_FLICK_SPEED }).commit, true, "flick left");
assert.equal(drag(100, 600, [[115, 600], [100 + SWIPE_FLICK_MIN_PX - 2, 600]], { velocity: 2 }).commit, false, "a twitch is no flick");
assert.equal(drag(100, 600, [[115, 600], [160, 600]], { velocity: SWIPE_FLICK_SPEED * 0.8 }).commit, false, "too slow");
assert.equal(drag(40, 600, [[60, 600], [40 + far + 40, 600]], { velocity: -1 }).commit, false, "far, but flung back: cancel");
// Started horizontal, then drifted mostly vertical by the release: no switch.
assert.equal(drag(100, 600, [[120, 600], [100 + far, 900]]).commit, false);
// An end (no chat that way): never commits, however far.
assert.equal(drag(40, 600, [[60, 600], [380, 600]], { hasTarget: false }).commit, false, "end: rubber band, back");
assert.deepEqual(swipeRelease({}), { dir: "", step: "", commit: false });

// --- Release velocity from the last finger samples ---
{
  let samples = [];
  for (let t = 0; t <= 300; t += 16) samples = swipeTrack(samples, t, t < 200 ? 100 : 100 + (t - 200) * 2);
  assert.ok(samples.length >= 2 && samples[samples.length - 1].t - samples[0].t <= 100, "only the last ~90 ms");
  assert.ok(Math.abs(swipeVelocity(samples) - 2) < 0.01, "2 px/ms at the end of the drag");
  assert.equal(swipeVelocity([]), 0);
  assert.equal(swipeVelocity([{ t: 5, x: 1 }]), 0);
  assert.equal(swipeVelocity([{ t: 5, x: 1 }, { t: 5, x: 9 }]), 0, "no time, no speed");
}

// --- While dragging: the whole view follows, the neighbour sits right next to it ---
{
  const f = swipeFrame(120, W);
  assert.equal(f.x, 120, "1:1 with the finger");
  assert.equal(f.peekX, 120 - W - SWIPE_GAP_PX, "next chat comes in from the left");
  assert.ok(f.scale < 1 && f.scale >= SWIPE_SCALE_MIN, "a little smaller, subtle");
  assert.ok(f.radius > 0, "rounded corners while dragging");
  const b = swipeFrame(-120, W);
  assert.equal(b.peekX, -120 + W + SWIPE_GAP_PX, "back: comes in from the right");
  const rest = swipeFrame(0, W);
  assert.deepEqual([rest.x, rest.peekX, rest.scale, rest.radius], [0, null, 1, 0]);
  assert.ok(SWIPE_SCALE_MIN >= 0.9, "scale stays subtle");
  assert.equal(swipeFrame(5000, W).x, W + SWIPE_GAP_PX, "never past the width");
}
// --- Ends: rubber band, no preview ---
{
  const limit = W * SWIPE_RUBBER_SHARE;
  const r = swipeFrame(200, W, { hasTarget: false });
  assert.equal(r.peekX, null, "nothing to show");
  assert.ok(r.x > 0 && r.x < 200 / 2, "gives way, much less than the finger");
  assert.ok(swipeRubber(5000, W) < limit, "capped");
  assert.ok(swipeRubber(-5000, W) > -limit);
  assert.ok(swipeRubber(100, W) > swipeRubber(50, W), "monotonic");
  assert.equal(swipeRubber(0, W), 0);
}
// --- Snap: commit → view out, preview in; cancel → both back; ~250 ms, none with reduced motion ---
{
  assert.deepEqual(swipeSnapTarget(true, "right", W), { x: W + SWIPE_GAP_PX, peekX: 0, scale: 1, radius: 0 }, "current out to the right");
  assert.deepEqual(swipeSnapTarget(true, "left", W), { x: -(W + SWIPE_GAP_PX), peekX: 0, scale: 1, radius: 0 });
  assert.deepEqual(swipeSnapTarget(false, "right", W), { x: 0, peekX: -(W + SWIPE_GAP_PX), scale: 1, radius: 0 }, "spring back");
  assert.deepEqual(swipeSnapTarget(false, "left", W), { x: 0, peekX: W + SWIPE_GAP_PX, scale: 1, radius: 0 });
  assert.equal(swipeSnapTarget(true, "", W).peekX, null);
  assert.equal(SWIPE_SNAP_MS, 250);
  assert.equal(swipeSnapMs(false), 250);
  assert.equal(swipeSnapMs(true), 0, "prefers-reduced-motion: no snap animation");
}

// --- Preview: newest ~10 messages from the cache (as stored, for the real renderer), else skeleton ---
{
  const messages = [];
  for (let i = 0; i < 30; i += 1) {
    messages.push({ id: `u${i}`, role: "user", content: `Frage ${i}`, created_at: `2026-12-11T08:${String(i).padStart(2, "0")}:00Z` });
    messages.push({ id: `a${i}`, role: "assistant", content: `**Antwort** ${i}\n\n\`\`\`yaml\nkey: 1\n\`\`\`\n- [Link](https://x)`, events: [{ type: "tool", name: "ha", text: "ha" }] });
  }
  const shown = previewMessages(messages);
  assert.equal(shown.length, SWIPE_PREVIEW_MESSAGES);
  assert.equal(SWIPE_PREVIEW_MESSAGES, 10);
  assert.equal(shown[shown.length - 1], messages[messages.length - 1], "newest last, the stored message itself (markdown, events, time)");
  assert.equal(shown[shown.length - 1].content.includes("**Antwort** 29"), true, "markdown kept for the real renderer");
  assert.deepEqual(shown[shown.length - 1].events, [{ type: "tool", name: "ha", text: "ha" }], "tool chips come along");
  assert.equal(shown[0].id, "u25");
  assert.equal(previewMessages([null, { role: "user", content: "x" }]).length, 1, "junk rows skipped");
  const row = trimChatForCache({ id: "c1", title: "Licht Küche", provider: "claude", model: "opus", has_activity: true, messages });
  const plan = swipePeekPlan(row, "ignored");
  assert.equal(plan.skeleton, false, "cached: messages at once");
  assert.equal(plan.title, "Licht Küche");
  assert.equal(plan.provider, "claude", "the target chat's agent for its composer pickers");
  assert.equal(plan.model, "opus");
  assert.equal(plan.hasActivity, true, "history button in the newest reply row");
  assert.equal(plan.messages.length, SWIPE_PREVIEW_MESSAGES);
  assert.equal(plan.filled, true, "more than the preview shows: bottom-aligned");
  assert.equal(plan.messages[plan.messages.length - 1].id, "a29", "newest message last (bottom edge)");
  assert.equal(plan.messages[plan.messages.length - 1].created_at, undefined);
  assert.equal(plan.messages[plan.messages.length - 2].created_at, "2026-12-11T08:29:00Z", "times for the reply rows");
  const short = swipePeekPlan({ id: "c3", title: "Kurz", messages: [{ role: "user", content: "Hi" }, { role: "assistant", content: "Hallo" }] });
  assert.equal(short.filled, false, "a short chat starts at the top, like the real view");
  const exact = [];
  for (let i = 0; i < SWIPE_PREVIEW_MESSAGES; i += 1) exact.push({ role: "user", content: `m${i}` });
  assert.equal(swipePeekPlan({ messages: exact }).filled, false, "exactly the limit: nothing more above");
  assert.equal(swipePeekPlan({ messages: [{ role: "user", content: "older" }, ...exact] }).filled, true);
  const missing = swipePeekPlan(null, "Aus der Liste");
  assert.deepEqual(
    missing,
    { title: "Aus der Liste", provider: "", model: "", effort: "", hasActivity: false, messages: [], skeleton: true, empty: false, filled: true },
    "not loaded: title + skeleton at the bottom",
  );
  const empty = swipePeekPlan({ id: "c2", title: "Neu", messages: [] });
  assert.equal(empty.skeleton, false);
  assert.equal(empty.empty, true, "an empty chat: welcome layout as in the real view");
  assert.equal(empty.filled, false);
}
// --- Prebuilt cards: reused only while chat, usage, pickers, draft and size are the same ---
{
  const base = { signature: "s1", usage: "u", agent: "claude", model: "opus", draft: "", width: 400, height: 800, theme: "chat" };
  assert.equal(swipePeekKey(base), swipePeekKey({ ...base }), "same content: the prebuilt card is reused");
  assert.equal(swipePeekKey(base), swipePeekKey({ ...base, width: 400.3 }), "sub-pixel size noise does not rebuild");
  for (const [field, value] of [["signature", "s2"], ["usage", "v"], ["agent", "codex"], ["model", "sonnet"], ["draft", "Hallo"], ["width", 600], ["height", 500], ["theme", "chat dark"]]) {
    assert.notEqual(swipePeekKey(base), swipePeekKey({ ...base, [field]: value }), `${field} changed: built again`);
  }
  assert.equal(SWIPE_PEEK_CARDS_MAX, 3, "two neighbours plus the one being swapped in");
}
// --- Copies of the real header / composer: no duplicate ids, labels, names ---
{
  const fake = (attrs, kids = []) => ({
    attrs: { ...attrs },
    removeAttribute(name) {
      delete this.attrs[name];
    },
    querySelectorAll(selector) {
      assert.equal(selector, "[id], [for], [name], [autofocus]");
      const out = [];
      const walk = (node) => node.kids.forEach((kid) => (out.push(kid), walk(kid)));
      walk(this);
      return out;
    },
    kids,
  });
  const textarea = fake({ id: "ai-message", class: "message", placeholder: "Nachricht an die KI senden" });
  const label = fake({ for: "ai-message", class: "sr" });
  const haField = fake({ id: "message-input", name: "m", autofocus: "" });
  const form = fake({ class: "composer" }, [fake({ class: "composer-row" }, [label, textarea]), haField]);
  assert.equal(stripPreviewIds(form), form);
  assert.deepEqual(textarea.attrs, { class: "message", placeholder: "Nachricht an die KI senden" }, "id gone, placeholder stays");
  assert.deepEqual(label.attrs, { class: "sr" });
  assert.deepEqual(haField.attrs, {});
  assert.equal(stripPreviewIds(null), null);
}
// --- Preview scroll position: always the end ---
{
  assert.equal(swipePeekScrollTop(2400, 700), 1700, "scrolled to the bottom");
  assert.equal(swipePeekScrollTop(500, 700), 0, "fits: no scroll");
  assert.equal(swipePeekScrollTop(undefined, 700), 0);
}
// --- Peek store: prefetched pages in memory, newest kept, fresh for a while ---
{
  const store = createPeekStore(3);
  store.set("a", { id: "a", messages: [] }, 0);
  store.set("b", { id: "b", messages: [] }, 0);
  store.set("c", { id: "c", messages: [] }, 0);
  store.set("d", { id: "d", messages: [] }, 0);
  assert.equal(store.size, 3);
  assert.equal(store.get("a"), null, "oldest goes first");
  assert.ok(store.get("d"));
  assert.equal(store.fresh("d", SWIPE_PEEK_FRESH_MS - 1), true, "no second prefetch while fresh");
  assert.equal(store.fresh("d", SWIPE_PEEK_FRESH_MS), false, "prefetched again later");
  assert.equal(store.fresh("x", 0), false);
  store.drop("d");
  assert.equal(store.get("d"), null, "deleted chat: gone from the store");
  store.set("", { id: "" });
  store.set("e", null);
  assert.equal(store.size, 2);
  assert.ok(SWIPE_PEEK_STORE_MAX >= 6 && SWIPE_PEEK_STORE_MAX <= 30);
}
// --- Seamless swap: the prefetched row paints the chat at once; the server's answer then only adds
// older messages above (sameChat), so the bottom of the view does not move ---
{
  const server = { id: "c3", title: "T", provider: "claude", model: "m", messages: [] };
  for (let i = 0; i < 60; i += 1) server.messages.push({ id: `m${i}`, role: i % 2 ? "assistant" : "user", content: `x${i}`, events: [] });
  const row = trimChatForCache(server);
  assert.ok(row.messages.length < server.messages.length);
  assert.equal(sameChat(row, server), true, "no repaint after the switch");
  assert.equal(row.provider, "claude", "model picker set from the row, no flicker");
}

// --- Order: unread (newest reply first), then pinned (pin order), then the rest (sidebar order) ---
// Sidebar order: pinned first (in pin order), then by recency.
const chats = [
  { id: "p1", pinned: true, updated_at: "2026-12-01T08:00:00Z" },
  { id: "p2", pinned: true, unread: true, updated_at: "2026-12-10T07:00:00Z" },
  { id: "p3", pinned: true, updated_at: "2026-12-09T08:00:00Z" },
  { id: "r1", updated_at: "2026-12-10T12:00:00Z" },
  { id: "r2", unread: true, updated_at: "2026-12-10T11:00:00Z" },
  { id: "r3", updated_at: "2026-12-10T10:00:00Z" },
  { id: "r4", unread: true, updated_at: "2026-12-10T13:00:00Z" },
  { id: "r5", updated_at: "2026-12-09T10:00:00Z" },
];
assert.deepEqual(swipeOrder(chats, ""), ["r4", "r2", "p2", "p1", "p3", "r1", "r3", "r5"]);
assert.deepEqual(swipeOrder(chats, "r1"), ["r4", "r2", "p2", "p1", "p3", "r3", "r5"], "the open chat is not in the order");
assert.deepEqual(swipeOrder(chats, "p1"), ["r4", "r2", "p2", "p3", "r1", "r3", "r5"]);
assert.deepEqual(swipeOrder([{ id: "a" }, { id: "a" }, { id: "" }, null, { id: "b" }], ""), ["a", "b"], "no duplicates, no empty ids");
assert.deepEqual(swipeOrder(null, "x"), []);
assert.deepEqual(
  swipeOrder([{ id: "u1", unread: true }, { id: "u2", unread: true, updated_at: "2026-12-10T00:00:00Z" }, { id: "u3", unread: true }], ""),
  ["u2", "u1", "u3"],
  "unread without a date keep their sidebar order after dated ones",
);
assert.deepEqual(unreadTargets(chats, "r4"), ["r2", "p2"]);

// --- Carousel: frozen order, next / prev, the ends bounce ---
{
  const carousel = createSwipeCarousel();
  let list = chats.map((chat) => ({ ...chat }));
  const build = (current) => swipeOrder(list, current);
  let now = 1_000;
  let current = "r1";
  const swipeTo = (dir) => {
    const id = carousel.step(dir, { currentId: current, build, now });
    if (id) {
      current = id;
      // Opening a chat reads it: its unread dot goes away (would reshuffle a live order).
      list = list.map((chat) => (chat.id === id ? { ...chat, unread: false } : chat));
    }
    now += 2_000;
    return id;
  };
  assert.equal(carousel.peek("prev", { currentId: current, build, now }), "", "at the start: nothing behind");
  assert.equal(swipeTo("prev"), "", "back at the start: bounce");
  assert.equal(carousel.snapshot.ids[0], "r1", "the open chat stands at the start of the sequence");
  const forward = [];
  for (let i = 0; i < 10; i += 1) {
    const id = swipeTo("next");
    if (!id) break;
    forward.push(id);
  }
  assert.deepEqual(forward, ["r4", "r2", "p2", "p1", "p3", "r3", "r5"], "every chat once, frozen while reading");
  assert.equal(current, "r5");
  assert.equal(swipeTo("next"), "", "the last chat: bounce, no wrap-around");
  assert.equal(current, "r5", "a bounce stays");
  const back = [];
  for (let i = 0; i < 10; i += 1) {
    const id = swipeTo("prev");
    if (!id) break;
    back.push(id);
  }
  assert.deepEqual(back, ["r3", "p3", "p1", "p2", "r2", "r4", "r1"], "back walks back to the chat the sequence began in");
  assert.equal(swipeTo("prev"), "", "start again: bounce");
  assert.equal(swipeTo("next"), "r4", "and forward again on the same snapshot");
}
{
  // About a minute without a swipe: a fresh order (reads in between count now).
  const carousel = createSwipeCarousel();
  let list = [{ id: "a" }, { id: "b", unread: true, updated_at: 5 }, { id: "c", unread: true, updated_at: 9 }];
  const build = (current) => swipeOrder(list, current);
  assert.equal(carousel.step("next", { currentId: "a", build, now: 0 }), "c");
  list = list.map((chat) => (chat.id === "c" ? { ...chat, unread: false } : chat));
  assert.equal(carousel.step("next", { currentId: "c", build, now: 59_000 }), "b", "within the minute: same order");
  list = list.map((chat) => (chat.id === "b" ? { ...chat, unread: false } : chat));
  // After it, "back" still walks the way back (the sequence goes on, no restart) …
  assert.equal(carousel.peek("prev", { currentId: "b", build, now: 59_000 + SWIPE_SNAPSHOT_TTL_MS }), "c", "the way back is kept");
  // … and with every chat visited "next" starts a new round from b in the fresh order (1.6.5b10:
  // 1.6.5b4 returned "" here for good – the swipe looked dead).
  assert.equal(carousel.step("next", { currentId: "b", build, now: 59_000 + SWIPE_SNAPSHOT_TTL_MS }), "a", "all visited: a new round, never a dead end");
  assert.deepEqual(carousel.snapshot.ids, ["b", "a", "c"]);
  assert.equal(carousel.step("prev", { currentId: "a", build, now: 60_000 + SWIPE_SNAPSHOT_TTL_MS }), "b", "and back again");
  assert.equal(SWIPE_SNAPSHOT_TTL_MS, 60_000);
}

// --- Regression 1.6.5b4: every chat is reachable (pinned + unpinned + unread, long list, reading pace) ---
{
  const makeList = () => {
    const list = [];
    for (let i = 1; i <= 4; i += 1) list.push({ id: `p${i}`, pinned: true, updated_at: `2026-11-0${i}T00:00:00Z` });
    for (let i = 1; i <= 80; i += 1) list.push({ id: `c${i}`, updated_at: Date.UTC(2026, 11, 1) - i * 60_000 });
    list[1].unread = true; // p2
    list[4 + 9].unread = true; // c10
    list[4 + 69].unread = true; // c70
    list[4 + 69].updated_at = Date.UTC(2026, 11, 2);
    return list;
  };
  const walkAll = ({ gap, start = "p1" }) => {
    let list = makeList();
    const build = (current) => swipeOrder(list, current);
    const carousel = createSwipeCarousel();
    let current = start;
    let now = 0;
    const visited = [current];
    for (let i = 0; i < 200; i += 1) {
      const id = carousel.step("next", { currentId: current, build, now });
      // The end of a round: a new one starts (1.6.5b10), the walk is complete.
      if (!id || visited.includes(id)) break;
      current = id;
      visited.push(id);
      list = list.map((chat) => (chat.id === id ? { ...chat, unread: false } : chat));
      now += gap;
    }
    return visited;
  };
  const all = makeList().map((chat) => chat.id).sort();
  const fast = walkAll({ gap: 2_000 });
  assert.deepEqual([...fast].sort(), all, "fast swiping: every chat once");
  assert.deepEqual(fast.slice(0, 7), ["p1", "c70", "c10", "p2", "p3", "p4", "c1"], "unread newest first, pins, then the rest by recency");
  const slow = walkAll({ gap: SWIPE_SNAPSHOT_TTL_MS + 5_000 });
  assert.deepEqual([...slow].sort(), all, "reading each chat > 1 min: still every chat, unpinned ones included");
  assert.ok(slow.includes("c80"), "the oldest chat at the end of a long list is reached");
  assert.equal(new Set(slow).size, slow.length, "no ping-pong between pins");
  const fromRest = walkAll({ gap: SWIPE_SNAPSHOT_TTL_MS * 2, start: "c40" });
  assert.deepEqual([...fromRest].sort(), all, "starting on an unpinned chat: every chat reachable");
}
{
  // A new unread reply while reading slowly: it comes next, the walk then goes on (no restart).
  const carousel = createSwipeCarousel();
  let list = [{ id: "p1", pinned: true }, { id: "p2", pinned: true }, { id: "a" }, { id: "b" }, { id: "c" }];
  const build = (current) => swipeOrder(list, current);
  const late = SWIPE_SNAPSHOT_TTL_MS + 1;
  assert.equal(carousel.step("next", { currentId: "p1", build, now: 0 }), "p2");
  assert.equal(carousel.step("next", { currentId: "p2", build, now: late }), "a");
  list = list.map((chat) => (chat.id === "c" ? { ...chat, unread: true, updated_at: 5 } : chat));
  assert.equal(carousel.peek("next", { currentId: "a", build, now: 2 * late }), "c", "the new reply first");
  assert.equal(carousel.step("next", { currentId: "a", build, now: 2 * late }), "c");
  list = list.map((chat) => (chat.id === "c" ? { ...chat, unread: false } : chat));
  assert.equal(carousel.step("next", { currentId: "c", build, now: 3 * late }), "b", "then on with the rest, never back to p1");
  assert.equal(carousel.peek("prev", { currentId: "b", build, now: 4 * late }), "c", "all seen: back still goes back");
  assert.equal(carousel.step("next", { currentId: "b", build, now: 4 * late }), "p1", "all seen: a new round (pins first), no dead end");
  assert.equal(carousel.step("prev", { currentId: "p1", build, now: 4 * late + 1 }), "b");
}
{
  // One carousel per page: a remount of the chat view keeps the sequence.
  assert.equal(sharedSwipeCarousel(), sharedSwipeCarousel());
  const shared = sharedSwipeCarousel();
  shared.reset();
  const list = [{ id: "p1", pinned: true }, { id: "p2", pinned: true }, { id: "x" }, { id: "y" }];
  const build = (current) => swipeOrder(list, current);
  assert.equal(shared.step("next", { currentId: "p1", build, now: 0 }), "p2");
  assert.equal(sharedSwipeCarousel().step("next", { currentId: "p2", build, now: 1 }), "x", "after a remount: on to the unpinned chats");
  shared.reset();
}
{
  // A chat opened by other means: the snapshot no longer applies.
  const carousel = createSwipeCarousel();
  const list = [{ id: "a" }, { id: "b" }, { id: "c" }, { id: "d" }];
  const build = (current) => swipeOrder(list, current);
  assert.equal(carousel.step("next", { currentId: "a", build, now: 0 }), "b");
  // The user tapped "d" in the chat list: the carousel does not stand there, so it rebuilds.
  assert.equal(carousel.step("prev", { currentId: "d", build, now: 1 }), "", "d is the new start");
  assert.deepEqual(carousel.snapshot.ids, ["d", "a", "b", "c"]);
  // reset() (openSession from the list) drops it even if the user came back to the same chat.
  assert.equal(carousel.step("next", { currentId: "d", build, now: 2 }), "a");
  carousel.reset();
  assert.equal(carousel.snapshot, null);
  assert.equal(carousel.step("next", { currentId: "a", build, now: 3 }), "b");
  assert.deepEqual(carousel.snapshot.ids, ["a", "b", "c", "d"]);
}
{
  // Deleted chats are skipped; a new chat (no id yet) starts before the first entry.
  const carousel = createSwipeCarousel();
  const list = [{ id: "a" }, { id: "b" }, { id: "c" }];
  const build = (current) => swipeOrder(list, current);
  const exists = (id) => id !== "b";
  assert.equal(carousel.step("next", { currentId: "a", build, exists, now: 0 }), "c");
  assert.equal(carousel.step("prev", { currentId: "c", build, exists, now: 1 }), "a");
  const fresh = createSwipeCarousel();
  assert.equal(fresh.step("prev", { currentId: "", build, now: 0 }), "", "new chat: nothing behind");
  assert.equal(fresh.step("next", { currentId: "", build, now: 1 }), "a");
  assert.equal(fresh.step("prev", { currentId: "a", build, now: 2 }), "", "the new chat itself is not a stop");
  const lone = createSwipeCarousel();
  assert.equal(lone.step("next", { currentId: "a", build: () => [], now: 0 }), "", "only one chat: bounce");
  assert.equal(lone.peek("next", { currentId: "a", build: () => [], now: 0 }), "");
}

// --- First-time hint animation: the view slides right ~40px (towards next) and springs back, twice; reduced motion: none ---
{
  const frames = swipeNudgeFrames(false);
  const xs = frames.map((frame) => Number(/translateX\((-?\d+)px\)/.exec(frame.transform)[1]));
  assert.equal(xs[0], 0);
  assert.equal(xs[xs.length - 1], 0, "ends where it started");
  assert.equal(Math.max(...xs), SWIPE_NUDGE_PX, "pushes the view to the right (the new next direction)");
  assert.ok(Math.min(...xs) > -SWIPE_NUDGE_PX / 2, "never a nudge to the left");
  assert.equal(SWIPE_NUDGE_PX, 40);
  assert.equal(xs.filter((x) => x === SWIPE_NUDGE_PX).length, 2, "two nudges");
  assert.ok(xs.some((x) => x < 0), "springs back past the rest position");
  const offsets = frames.map((frame) => frame.offset);
  assert.deepEqual([...offsets].sort((a, b) => a - b), offsets, "offsets ascending");
  const firstOut = xs.indexOf(SWIPE_NUDGE_PX);
  const secondOut = xs.lastIndexOf(SWIPE_NUDGE_PX);
  const rest = frames.slice(firstOut, secondOut).filter((frame, i, all) => i && /\(0px\)/.test(frame.transform) && /\(0px\)/.test(all[i - 1]?.transform || ""));
  assert.ok(rest.length >= 1, "pause between the nudges");
  assert.ok(SWIPE_NUDGE_MS >= 1200 && SWIPE_NUDGE_MS <= 2500);
  assert.deepEqual(swipeNudgeFrames(true), [], "prefers-reduced-motion: text only");
}

// --- One-time hint ---
const hint = { enabled: true, touch: true, inputEmpty: true, hasTarget: true, seen: false };
assert.equal(wantsSwipeHint(hint), true);
assert.equal(wantsSwipeHint({ ...hint, enabled: false }), false, "option off: no hint");
assert.equal(wantsSwipeHint({ ...hint, touch: false }), false, "desktop: no hint");
assert.equal(wantsSwipeHint({ ...hint, inputEmpty: false }), false);
assert.equal(wantsSwipeHint({ ...hint, hasTarget: false }), false);
assert.equal(wantsSwipeHint({ ...hint, seen: true }), false, "once per browser");
assert.equal(SWIPE_HINT_KEY, "ai_workspace_swipe_hint");

// --- Wiring in chat.js ---
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
const chatSwipeSrc = readFileSync(new URL("../custom_components/ai_workspace/www/chat_swipe.js", import.meta.url), "utf8");
assert.ok(chat.includes("./chat_swipe.js${CACHE}"), "module imported with the cache key");
assert.ok(chat.includes("setSwipeChats(body.swipe_unread !== false)"), "option from /ui, on by default");
assert.match(chat, /function swipeAllowed\(\) \{\s*return swipeChats && !compact && Boolean\(sessionsEl\);/, "option off / overlay: no gesture");
assert.match(chat, /if \(!swipeChats\) \{\s*swipeCarousel\.reset\(\);\s*dropSwipeDrag\(\);/, "option off mid-drag: the view goes back at once");
assert.match(chat, /enabled: swipeAllowed\(\) && chatVisible\(\)/, "option off: no hint");
assert.ok(chat.includes('unread: row.dataset.unread === "1"'), "the same rows that drive the unread dot");
assert.match(chat, /build: \(current\) => swipeOrder\(swipeChatsList\(\), current\)/, "order from the sidebar list");
assert.ok(chat.includes("const swipeCarousel = sharedSwipeCarousel();"), "one carousel per page, survives a remount");
assert.ok(chat.includes("if (id !== swipeOpening && sessionId && id !== sessionId) swipeCarousel.reset();"), "the first chat of a mount keeps the sequence");
assert.match(chat, /if \(id !== swipeOpening && sessionId && id !== sessionId\) swipeCarousel\.reset\(\);/, "a chat opened by other means: fresh order");
assert.match(chat, /const composerSwipe = bindComposerSwipe\(form, \{/, "the gesture listeners on the composer form (chat_swipe.js)");
assert.match(chat, /unread: swipeUnread,/, "the carousel knows the unread dots (a read-again chat with a new reply comes next)");
assert.equal(SWIPE_CLICK_BLOCK_MS, 300);
assert.ok(chat.includes("swipeCarousel.step(swipeStepOf(dir), swipeCarouselArgs())"), "finger direction mapped to next / prev on commit");
assert.ok(chat.includes("targets[swipeStepOf(dir)]"), "the preview on each side is the chat that side commits to");
// The whole chat view (header, log, composer) moves, GPU transform, one write per frame.
assert.match(chat, /chatEl\.style\.transform = `translate3d\(\$\{frame\.x\}px, 0, 0\) scale\(\$\{frame\.scale\}\)`/);
assert.match(chat, /swipeDrag\.raf = requestAnimationFrame\(/, "rAF-throttled");
assert.ok(chatSwipeSrc.includes("if (before !== \"horizontal\") hooks.begin?.();") && chat.includes("begin: beginSwipeDrag,"), "previews built once, when the drag starts");
assert.match(chat, /function beginSwipeDrag\(\) \{[\s\S]*?swipePrefetch\(targets\.next\);\s*swipePrefetch\(targets\.prev\);/, "both neighbours prefetched at drag start");
assert.match(chat, /peeks\[dir\] = \{ id, el: ensureSwipePeek\(id, rect, host\) \}/, "drag start reuses the prebuilt card");
assert.match(chat, /finishSwipeCommit\(drag, dir\);[\s\S]*?prefetchSwipeNeighbours\(\);/, "next neighbours prefetched after a switch");
assert.match(chat, /if \(card\.el\.classList\.contains\("is-loading"\)\) \{\s*const view = swipePeekView\(id\);\s*fillSwipePeekEl\(card\.el, id, view\);/, "skeleton filled in when the chat arrives");
assert.ok(/function swipeOpen\(id\) \{[\s\S]*?openSession\(id\);/.test(chat), "switches through the normal open path (URL, cache, usage line, mark read)");
assert.ok(chat.includes("readChatCache(localStorage, chatCacheSlot(), id) || peekStore.get(id)"), "the prefetched page paints the switch at once");
assert.ok(chat.includes("if (peekRow) peekStore.set(id, peekRow);"), "opened chats feed the preview store");
assert.ok(chat.includes("peekStore.drop(id);") && chat.includes("peekStore.drop(session.id);"), "gone / deleted chats leave the store");
assert.match(chat, /peek\.classList\.add\("is-covering"\)[\s\S]*?swipeOpen\(id\);[\s\S]*?clearSwipeCard\(\);[\s\S]*?await settleSwipeBottom\(\);[\s\S]*?is-leaving/, "seamless swap: preview covers, real view opens under it at the bottom, preview fades");
assert.match(chat, /swipeNudgeFrames\(reduceMotion\)/, "nudge respects prefers-reduced-motion");
assert.match(chat, /chatEl\.animate\(frames/, "the hint nudges the whole view");
assert.ok(chat.includes("swipeSnapMs(reduceMotion)"), "snap respects prefers-reduced-motion");
assert.match(chat, /swipeToast\(t\("swipe_hint"\), \{ hint: true \}\);\s*swipeNudge\(\);/, "hint: text plus nudge");
assert.ok(!chat.includes('icon: "mdi:forum-outline", mark'), "no switch toast any more: the preview shows the title");
assert.ok(chatSwipeSrc.includes('cls.contains("composer-row") || cls.contains("composer-field")'), "standard and HA composer rows");
assert.ok(chat.includes("navigator.vibrate?.(10)"), "light haptic");
assert.ok(css.includes("touch-action: pan-y pinch-zoom"), "vertical scroll stays with the browser");
assert.ok(css.includes(".swipe-toast"));
assert.ok(css.includes(".swipe-peek") && css.includes(".chat.is-swipe-card"));
assert.ok(!/\.swipe-peek-(head|title|log|msg|composer|field|dot|pin|spacer)\b/.test(css), "no look of its own: the real chat's rules style the preview");
assert.match(css, /\.swipe-peek \{[^}]*pointer-events: none/, "the preview never takes a tap");
assert.match(css, /\.swipe-peek > \.chat \{[^}]*height: 100%;[^}]*overflow: hidden/, "the copied chat view is the card's scroll container (scrolled to its end)");
assert.match(css, /\.swipe-peek > \.chat\.is-filled \.log \{[^}]*flex: 1 0 auto;[^}]*justify-content: flex-end/, "long chats stand at the bottom (free space only, the log grows with its content)");
assert.doesNotMatch(css, /\.swipe-peek \{[^}]*will-change/, "parked cards get no layer of their own");
assert.match(css, /\.swipe-peek\.is-covering \{[^}]*will-change: transform/);
{
  const fn = (name) => {
    const at = chat.indexOf(`function ${name}(`);
    assert.ok(at >= 0, name);
    return chat.slice(at, chat.indexOf("\n  }\n", at));
  };
  assert.match(fn("bottomSwipePeek"), /view\.scrollTop = swipePeekScrollTop\(view\.scrollHeight, view\.clientHeight\)/);
  assert.match(fn("bottomSwipePeek"), /classList\.toggle\("scrolled", view\.scrollTop > 0\)/, "header shadow as on the real view");
  const build = fn("buildSwipePeek");
  assert.ok(build.indexOf("wrap.append(el)") < build.indexOf("fillSwipePeekEl(el, id, view)"), "filled once laid out (usage line fits, scrolled to its end) before it is shown");
  assert.match(build, /headerEl\.cloneNode\(true\)/, "the real header markup");
  assert.match(build, /stripPreviewIds\(headerEl\.cloneNode\(true\)\)/, "no duplicate ids");
  assert.match(build, /previewComposer\(\)/);
  assert.match(build, /setAttribute\("inert", ""\)/, "inert: no focus, no taps");
  assert.match(build, /setAttribute\("aria-hidden", "true"\)/);
  assert.match(build, /new ResizeObserver\(\(\) => bottomSwipePeek\(el\)\)/, "stays at its end while markdown renders");
  assert.match(build, /document\.fonts\?\.ready\?\.then\(\(\) => bottomSwipePeek\(el\)\)/, "again once fonts are in");
  const composer = fn("previewComposer");
  assert.match(composer, /stripPreviewIds\(form\.cloneNode\(true\)\)/, "the real composer (placeholder, attach / mic / send, pickers), cloned without ids or listeners");
  assert.match(composer, /ha-dropdown-item/, "menu items stay with the real pickers");
  assert.match(composer, /input\[type='file'\]/);
  const log = fn("paintPreviewLog");
  assert.match(log, /paintPlan\(plan\.messages\)/, "same paint plan as the real log");
  assert.match(log, /addBubble\(message\.role, message\.content, message\.events, \{[\s\S]*?preview: true,/, "the real message renderer (markdown, bubbles, chips)");
  assert.match(log, /settleTools\(log\)/, "tool chips collapsed as in the real view");
  assert.match(log, /paintReplyRows\(replyEntries\(log\), \{ chatId: view\.id, preview: true \}\)/, "reply rows (copy / speak / branch, time)");
  assert.match(log, /previewHistoryButton\(\)/, "history icon in the newest reply row");
  assert.match(log, /messageSkeleton\(\)/, "not loaded: the real loading skeleton");
  assert.match(fn("syncReplyRows"), /paintReplyRows\(entries, \{ busy: streaming \|\| liveStream, chatId: sessionId \}\)/, "one row builder for both");
  const bubble = fn("addBubble");
  assert.match(bubble, /if \(!opts\.preview\) \{\s*const empty = logEl\.querySelector\("\.empty"\);/, "painting the preview never touches the open chat");
  assert.match(bubble, /if \(!opts\.preview\) markDelivered\(steerState, steered\)/);
  const head = fn("paintPreviewHeader");
  assert.match(head, /displayTitle\(view\.plan\.title\)/);
  assert.match(fn("paintPreviewUsage"), /showChatSummary\(view\.usage, \{ el: line, agentId: view\.choice\.agentId \}\)/, "usage line by the real header code, for the target's agent");
  const pickers = fn("paintPreviewComposer");
  assert.match(pickers, /choice\.agentText/);
  assert.match(pickers, /choice\.modelText/);
  assert.match(fn("choiceView"), /agentFor\(agent\)/, "same agent resolution as the open chat");
  assert.match(fn("selectedAgent"), /return agentFor\(chatAgent\);/);
  assert.match(fn("swipePrefetch"), /swipeUsagePrefetch\(id\)/, "usage line prefetched with the page");
  assert.match(fn("swipeUsagePrefetch"), /rememberChatUsage\(id, body\.session\)/);
  assert.match(fn("refreshChatUsage"), /rememberChatUsage\(ticket\.id, summary\)/);
  assert.match(chat, /paintSession\(cached, gen\);\s*\/\/[^\n]*\n\s*paintKnownUsage\(id\);/, "after the switch the header shows the same usage line at once");
  assert.match(fn("prefetchSwipeNeighbours"), /Promise\.all\(loads\)\.then\(warmSwipePeeks\)/, "cards prebuilt while idle");
  assert.match(fn("warmSwipePeeks"), /requestIdleCallback/);
  assert.match(fn("ensureSwipePeek"), /card\.key === key/, "reused while it matches");
  assert.match(fn("dropSwipeDrag"), /parkSwipePeek\(peek\.el\)/, "kept for the next drag");
  assert.match(fn("paintSwipeCards"), /bottomSwipePeek\(peek\.el\)/, "coming into view: still at the end");
  assert.doesNotMatch(fn("paintSwipeCards"), /fillSwipePeekEl|buildSwipePeek|addBubble/, "no building per frame");
  assert.doesNotMatch(fn("moveSwipeDrag"), /fillSwipePeekEl|buildSwipePeek|addBubble/, "no building per frame");
  const commit = fn("finishSwipeCommit");
  assert.ok(commit.indexOf("await settleSwipeBottom()") >= 0 && commit.indexOf("await settleSwipeBottom()") < commit.indexOf("is-leaving"), "real view at the bottom before the preview fades");
  const settle = fn("settleSwipeBottom");
  assert.match(settle, /clipToBottom\(\)/);
  assert.match(settle, /writeScrollTop\(followMax\(\)\)/);
  assert.match(settle, /document\.fonts/);
}
assert.ok(!/\.swipe-(toast|peek)[^{]*\{[^}]*#fff/i.test(css), "colours from the theme (light/dark)");

const i18n = readFileSync(new URL("../custom_components/ai_workspace/www/i18n.js", import.meta.url), "utf8");
const hints = [...i18n.matchAll(/swipe_hint: "([^"]*)"/g)].map((m) => m[1]);
assert.equal(hints.length, 15, "hint in all languages");
assert.ok(hints.every((text) => text.startsWith("← →")), "hint shows both directions");
assert.ok(hints.includes("← → Wischen zum Wechseln zwischen Chats"));

console.log("chat_swipe: ok");
