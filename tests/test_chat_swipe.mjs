/**
 * Swipe on the composer between chats (1.6.4b22, all chats as a carousel since 1.6.4b23): gesture
 * recognition (edge exclusion, empty input, taps and vertical scroll untouched), order (unread,
 * pinned, rest), frozen snapshot, back/forward, bouncing ends, hint nudge, option off.
 * Run: node tests/test_chat_swipe.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  SWIPE_EDGE_PX,
  SWIPE_SLOP_PX,
  SWIPE_TRIGGER_PX,
  SWIPE_FOLLOW_MAX_PX,
  SWIPE_HINT_KEY,
  swipeStart,
  swipeMove,
  swipeEnd,
  swipeStepOf,
  swipeFollow,
  SWIPE_SNAPSHOT_TTL_MS,
  SWIPE_NUDGE_PX,
  SWIPE_NUDGE_MS,
  SWIPE_CLICK_BLOCK_MS,
  swipeOrder,
  unreadTargets,
  createSwipeCarousel,
  swipeNudgeFrames,
  wantsSwipeHint,
} from "../custom_components/ai_workspace/www/chat_swipe.js";

const W = 400;
const touch = (x, y = 600, extra = {}) => swipeStart({ x, y, width: W, inputEmpty: true, ...extra });

function drag(x0, y0, points) {
  let state = touch(x0, y0);
  assert.ok(state, "gesture starts");
  for (const [x, y] of points.slice(0, -1)) state = swipeMove(state, x, y);
  const [xe, ye] = points[points.length - 1];
  return swipeEnd(state, xe, ye);
}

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

// --- Direction ---
assert.equal(drag(300, 600, [[250, 602], [200, 604]]), "left");
assert.equal(drag(100, 600, [[150, 598], [200, 596]]), "right");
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
assert.equal(swipeEnd(vertical, 60, 560), null);
// Diagonal (about 45°): not horizontal enough.
assert.equal(drag(300, 600, [[280, 580], [200, 500]]), null);
// Horizontal but too short to switch: the composer springs back.
assert.equal(drag(300, 600, [[280, 600], [300 - SWIPE_TRIGGER_PX + 1, 600]]), null);
assert.equal(drag(300, 600, [[280, 600], [300 - SWIPE_TRIGGER_PX, 600]]), "left");
// Started horizontal, then drifted mostly vertical by the release: no switch.
assert.equal(drag(300, 600, [[280, 600], [220, 760]]), null);
assert.equal(swipeEnd(null, 0, 0), null);

// --- The composer follows the finger a bit ---
assert.equal(swipeFollow(0), 0);
assert.ok(swipeFollow(-40) < 0 && swipeFollow(-40) > -40, "damped");
assert.equal(swipeFollow(-1000), -SWIPE_FOLLOW_MAX_PX, "capped");
assert.equal(swipeFollow(1000), SWIPE_FOLLOW_MAX_PX);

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

// --- Gallery model (1.6.4b23, again since 1.6.4b25): finger right→left = next chat, left→right = back ---
assert.equal(swipeStepOf("left"), "next", "bar pushed to the left: next chat");
assert.equal(swipeStepOf("right"), "prev", "bar pushed to the right: back");
assert.equal(swipeStepOf(null), "");
assert.equal(swipeStepOf(drag(300, 600, [[250, 602], [200, 604]])), "next", "a right→left drag goes forward");
assert.equal(swipeStepOf(drag(100, 600, [[150, 598], [200, 596]])), "prev", "a left→right drag goes back");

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
  assert.equal(carousel.step("next", { currentId: "b", build, now: 59_000 + SWIPE_SNAPSHOT_TTL_MS }), "a", "after it: new order [b, a, c]");
  assert.deepEqual(carousel.snapshot.ids, ["b", "a", "c"]);
  assert.equal(SWIPE_SNAPSHOT_TTL_MS, 60_000);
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

// --- First-time hint animation: slide left ~40px (towards next) and spring back, twice; reduced motion: none ---
{
  const frames = swipeNudgeFrames(false);
  const xs = frames.map((frame) => Number(/translateX\((-?\d+)px\)/.exec(frame.transform)[1]));
  assert.equal(xs[0], 0);
  assert.equal(xs[xs.length - 1], 0, "ends where it started");
  assert.equal(Math.min(...xs), -SWIPE_NUDGE_PX, "pushes the bar to the left");
  assert.ok(Math.max(...xs) < SWIPE_NUDGE_PX / 2, "never a nudge to the right");
  assert.equal(SWIPE_NUDGE_PX, 40);
  assert.equal(xs.filter((x) => x === -SWIPE_NUDGE_PX).length, 2, "two nudges");
  assert.ok(xs.some((x) => x > 0), "springs back past the rest position");
  const offsets = frames.map((frame) => frame.offset);
  assert.deepEqual([...offsets].sort((a, b) => a - b), offsets, "offsets ascending");
  // A pause at rest between the two nudges.
  const firstOut = xs.indexOf(-SWIPE_NUDGE_PX);
  const secondOut = xs.lastIndexOf(-SWIPE_NUDGE_PX);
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
assert.ok(chat.includes("./chat_swipe.js${CACHE}"), "module imported with the cache key");
assert.ok(chat.includes("setSwipeChats(body.swipe_unread !== false)"), "option from /ui, on by default");
assert.match(chat, /function swipeAllowed\(\) \{\s*return swipeChats && !compact && Boolean\(sessionsEl\);/, "option off / overlay: no gesture");
assert.match(chat, /enabled: swipeAllowed\(\) && chatVisible\(\)/, "option off: no hint");
assert.ok(chat.includes('unread: row.dataset.unread === "1"'), "the same rows that drive the unread dot");
assert.match(chat, /build: \(current\) => swipeOrder\(swipeChatsList\(\), current\)/, "order from the sidebar list");
assert.match(chat, /if \(id !== swipeOpening && id !== sessionId\) swipeCarousel\.reset\(\);/, "a chat opened by other means: fresh order");
assert.ok(chat.includes("swipeClickBlock = performance.now() + SWIPE_CLICK_BLOCK_MS"), "click suppression after a drag");
assert.equal(SWIPE_CLICK_BLOCK_MS, 300);
assert.ok(chat.includes("swipeCarousel.step(swipeStepOf(dir), {"), "finger direction mapped to next / prev");
assert.match(chat, /swipeNudgeFrames\(reduceMotion\)/, "nudge respects prefers-reduced-motion");
assert.match(chat, /swipeToast\(t\("swipe_hint"\), \{ hint: true \}\);\s*swipeNudge\(\);/, "hint: text plus nudge");
assert.ok(chat.includes('mark: swipeMark(id)'), "toast marks unread / pinned");
assert.ok(css.includes(".swipe-toast-dot") && css.includes(".swipe-toast-pin"));
assert.ok(chat.includes('cls.contains("composer-row") || cls.contains("composer-field")'), "standard and HA composer rows");
assert.ok(chat.includes("navigator.vibrate?.(10)"), "light haptic");
assert.ok(/function swipeOpen\(id\) \{[\s\S]*?openSession\(id\);/.test(chat), "switches like a tap on the chat row (URL, cache, usage line)");
assert.ok(css.includes("touch-action: pan-y pinch-zoom"), "vertical scroll stays with the browser");
assert.ok(css.includes(".swipe-toast"));
assert.ok(!/\.swipe-toast[^{]*\{[^}]*#fff/i.test(css), "toast colours from the theme (light/dark)");

const i18n = readFileSync(new URL("../custom_components/ai_workspace/www/i18n.js", import.meta.url), "utf8");
const hints = [...i18n.matchAll(/swipe_hint: "([^"]*)"/g)].map((m) => m[1]);
assert.equal(hints.length, 15, "hint in all languages");
assert.ok(hints.every((text) => text.startsWith("← →")), "hint shows both directions");
assert.ok(hints.includes("← → Wischen zum Wechseln zwischen Chats"));

console.log("chat_swipe: ok");
