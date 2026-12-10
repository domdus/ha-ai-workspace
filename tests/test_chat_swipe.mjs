/**
 * Swipe on the composer between chats with a new reply (1.6.4b22): gesture recognition (edge
 * exclusion, empty input, taps and vertical scroll untouched), target order, back stack, option off.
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
  swipeFollow,
  unreadTargets,
  nextUnread,
  createSwipeHistory,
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

// --- Targets: unread chats, newest reply first, without the open one ---
const sessions = [
  { id: "a", updated_at: "2026-12-10T08:00:00Z" },
  { id: "b", updated_at: "2026-12-10T10:00:00Z" },
  { id: "c", updated_at: "2026-12-10T09:00:00Z" },
  { id: "d", updated_at: "2026-12-10T11:00:00Z" },
];
assert.deepEqual(unreadTargets(sessions, ["a", "b", "c"], ""), ["b", "c", "a"]);
assert.deepEqual(unreadTargets(sessions, ["a", "b", "c"], "b"), ["c", "a"], "the open chat is never a target");
assert.deepEqual(unreadTargets(sessions, ["d", "d", ""], "x"), ["d"], "no duplicates, no empty ids");
assert.deepEqual(unreadTargets(sessions, [], "a"), []);
assert.deepEqual(unreadTargets(sessions, ["zz", "a", "yy"], ""), ["a", "zz", "yy"], "unknown ids after dated ones");
assert.deepEqual(unreadTargets(null, ["q"], ""), ["q"]);
assert.equal(nextUnread(sessions, ["a", "c"], "d"), "c");
assert.equal(nextUnread(sessions, ["d"], "d"), "", "only the open chat is unread: nothing to go to");

// Repeated left swipes walk through the rest: opening one marks it read (its dot goes away).
{
  let unread = ["a", "b", "c"];
  let current = "d";
  const visited = [];
  for (;;) {
    const id = nextUnread(sessions, unread, current);
    if (!id) break;
    visited.push(id);
    current = id;
    unread = unread.filter((x) => x !== id);
  }
  assert.deepEqual(visited, ["b", "c", "a"]);
}

// --- Back stack ---
{
  const history = createSwipeHistory();
  assert.equal(history.back("d"), "", "empty: nothing to go back to");
  history.push("d", "b");
  history.push("b", "c");
  assert.equal(history.size, 2);
  assert.equal(history.canGoBack("c"), true);
  assert.equal(history.back("c"), "b");
  assert.equal(history.back("b"), "d");
  assert.equal(history.back("d"), "", "back at the start");
  assert.equal(history.size, 0);
}
{
  // Opened another chat by hand in between: the stack no longer applies.
  const history = createSwipeHistory();
  history.push("d", "b");
  assert.equal(history.canGoBack("x"), false);
  assert.equal(history.back("x"), "");
  assert.equal(history.size, 0);
}
{
  // A chat on the way back was deleted: skip it.
  const history = createSwipeHistory();
  history.push("a", "b");
  history.push("b", "c");
  assert.equal(history.back("c", (id) => id !== "b"), "a");
  // The only way back is gone: nothing.
  const lone = createSwipeHistory();
  lone.push("a", "b");
  assert.equal(lone.back("b", () => false), "");
}
{
  const history = createSwipeHistory(3);
  history.push("", "b");
  history.push("b", "b");
  assert.equal(history.size, 0, "no empty or self entries");
  for (let i = 0; i < 6; i += 1) history.push(`s${i}`, `s${i + 1}`);
  assert.equal(history.size, 3, "bounded");
  history.clear();
  assert.equal(history.size, 0);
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
assert.ok(chat.includes('".session-row[data-unread=\'1\']"'), "the same rows that drive the unread dot");
assert.match(chat, /unreadTargets\(cachedSessions, unreadRowIds\(\), sessionId\)/);
assert.ok(chat.includes('cls.contains("composer-row") || cls.contains("composer-field")'), "standard and HA composer rows");
assert.ok(chat.includes("navigator.vibrate?.(10)"), "light haptic");
assert.ok(/function swipeOpen\(id\) \{[\s\S]*?openSession\(id\);/.test(chat), "switches like a tap on the chat row (URL, cache, usage line)");
assert.ok(css.includes("touch-action: pan-y pinch-zoom"), "vertical scroll stays with the browser");
assert.ok(css.includes(".swipe-toast"));
assert.ok(!/\.swipe-toast[^{]*\{[^}]*#fff/i.test(css), "toast colours from the theme (light/dark)");

console.log("chat_swipe: ok");
