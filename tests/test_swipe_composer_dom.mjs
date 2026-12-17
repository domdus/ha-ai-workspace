/**
 * Regression 1.6.5b10: the composer swipe "did nothing" on 1.6.5b4 to b9.
 *
 * End-to-end-ish: the REAL composer markup from chat.js (standard and HA-components variant) is
 * built into a small DOM, the real listeners (bindComposerSwipe) are bound to the form, and touch
 * drags are played as pointer events through composedPath (incl. the ha-textarea shadow root). The
 * view side mirrors chat.js: sidebar rows -> swipeOrder -> the page-wide carousel, peek at drag
 * start, step on commit. Asserted: a horizontal drag switches chats with and without unread
 * replies, with pinned and unpinned chats, every chat reachable at reading pace and never a dead
 * end (the 1.6.5b4 bug), a chat that got a reply after it was visited comes next, a single chat
 * bounces, and everything that must NOT start a swipe does not.
 * Run: node tests/test_swipe_composer_dom.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  bindComposerSwipe,
  swipeAreaOf,
  swipeOrder,
  swipeStepOf,
  createSwipeCarousel,
  SWIPE_SNAPSHOT_TTL_MS,
  SWIPE_EDGE_PX,
} from "../custom_components/ai_workspace/www/chat_swipe.js";

const www = new URL("../custom_components/ai_workspace/www/", import.meta.url);
const chatSrc = readFileSync(new URL("chat.js", www), "utf8");
const css = readFileSync(new URL("chat.css", www), "utf8");

// --- The real composer markup of chat.js --------------------------------------------------------

function composerMarkup(haUi) {
  const from = chatSrc.indexOf("  const scrollBottomMarkup = ");
  const to = chatSrc.indexOf("  // Inline, so it applies before the theme sheets");
  assert.ok(from > 0 && to > from, "markup constants found in chat.js");
  const formFrom = chatSrc.indexOf('<form class="composer">');
  const formTo = chatSrc.indexOf("</form>", formFrom) + "</form>".length;
  assert.ok(formFrom > 0 && formTo > formFrom, "composer form template found in chat.js");
  const body = `${chatSrc.slice(from, to)}\nreturn \`${chatSrc.slice(formFrom, formTo)}\`;`;
  const t = (key) => key;
  // eslint-disable-next-line no-new-func
  return new Function("t", "haUi", "FILE_ACCEPT", "IMAGE_ACCEPT", "compact", "hassObj", body)(
    t,
    haUi,
    "image/*,.txt",
    "image/*",
    false,
    () => null,
  );
}

// --- A tiny DOM: elements with classList, parents and a composedPath ----------------------------

class El extends EventTarget {
  constructor(tag, attrs = {}) {
    super();
    this.tagName = tag.toUpperCase();
    this.attrs = attrs;
    this.parent = null;
    this.children = [];
    const names = String(attrs.class || "").split(/\s+/).filter(Boolean);
    this.classList = { contains: (name) => names.includes(name), names };
    this.value = "";
  }
  append(child) {
    child.parent = this;
    this.children.push(child);
    return child;
  }
  *walk() {
    yield this;
    for (const child of this.children) yield* child.walk();
  }
  query(test) {
    for (const node of this.walk()) if (test(node)) return node;
    return null;
  }
  byClass(name) {
    return this.query((node) => node.classList.contains(name));
  }
  byTag(tag) {
    return this.query((node) => node.tagName === tag.toUpperCase());
  }
}

const VOID = new Set(["input", "br", "img", "hr", "meta", "link"]);

function parse(html) {
  const top = new El("#root");
  let at = top;
  const tags = /<!--[\s\S]*?-->|<\/([a-zA-Z][\w-]*)\s*>|<([a-zA-Z][\w-]*)((?:\s+[^\s=>"']+(?:="[^"]*")?)*)\s*\/?>/g;
  for (const m of html.matchAll(tags)) {
    if (m[0].startsWith("<!--")) continue;
    if (m[1]) {
      assert.equal(at.tagName, m[1].toUpperCase(), `well-formed composer markup (</${m[1]}>)`);
      at = at.parent;
      continue;
    }
    const attrs = {};
    for (const a of (m[3] || "").matchAll(/([^\s=>"']+)(?:="([^"]*)")?/g)) attrs[a[1]] = a[2] ?? "";
    const el = at.append(new El(m[2], attrs));
    // ha-textarea / ha-icon-button: the touch lands in their shadow root.
    if (m[2] === "ha-textarea") el.append(new El("textarea", { part: "shadow-input" }));
    if (!VOID.has(m[2])) at = el;
  }
  assert.equal(at, top, "every composer tag closed");
  return top.children.find((node) => node.tagName === "FORM");
}

// composedPath from the touched node up to the form (and beyond: chat, wrap), like a browser.
function pathFrom(node, above) {
  const path = [];
  for (let el = node; el; el = el.parent) path.push(el);
  return [...path, ...above];
}

class TouchEvent extends Event {
  constructor(type, { path, x, y, pointerType = "touch", pointerId = 1, isPrimary = true, timeStamp }) {
    super(type, { cancelable: true });
    this.clientX = x;
    this.clientY = y;
    this.pointerType = pointerType;
    this.pointerId = pointerId;
    this.isPrimary = isPrimary;
    this._path = path;
    this._time = timeStamp;
  }
  get timeStamp() {
    return this._time;
  }
  composedPath() {
    return this._path;
  }
}

// --- The view side, as wired in chat.js ----------------------------------------------------------

function mountView({ haUi, chats, open, carousel = createSwipeCarousel() }) {
  const form = parse(composerMarkup(haUi));
  assert.ok(form, "the composer form");
  const chatEl = new El("section", { class: "chat" });
  const wrap = new El("div", { class: "wrap swipe-chats" });
  chatEl.append(form);
  wrap.append(chatEl);
  const above = [chatEl, wrap];
  const message = haUi ? form.byTag("ha-textarea") : form.byTag("textarea");
  assert.ok(message?.classList.contains("message"), "the message input");
  const state = {
    current: open,
    list: chats.map((chat) => ({ ...chat })),
    clock: 1_000,
    begun: 0,
    commits: [],
    cancels: [],
    option: true,
    drag: null,
    errors: [],
  };
  const args = () => ({
    currentId: state.current,
    build: (current) => swipeOrder(state.list, current),
    exists: (id) => state.list.some((chat) => chat.id === id),
    unread: (id) => Boolean(state.list.find((chat) => chat.id === id)?.unread),
    now: state.clock,
  });
  const hooks = {
    allowed: () => state.option,
    busy: () => false,
    inputEmpty: () => !String(message.value || "").trim(),
    viewport: () => 400,
    begin: () => {
      state.begun += 1;
      state.drag = { targets: { next: carousel.peek("next", args()), prev: carousel.peek("prev", args()) } };
    },
    move: () => {},
    hasTarget: (dir) => Boolean(state.drag?.targets[swipeStepOf(dir)]),
    width: () => 400,
    commit: (dir) => {
      const id = carousel.step(swipeStepOf(dir), args());
      state.drag = null;
      if (!id) return;
      state.commits.push(id);
      state.current = id;
      // Opening a chat reads it: its unread dot goes.
      state.list = state.list.map((chat) => (chat.id === id ? { ...chat, unread: false } : chat));
    },
    cancel: (dir) => {
      state.cancels.push(dir);
      state.drag = null;
    },
  };
  const log = { error: (...parts) => state.errors.push(parts) };
  const binding = bindComposerSwipe(form, hooks, { now: () => state.clock, log });

  // One finger drag from (x0, y) by dx/dy in a few moves.
  function drag(dx, { on = message.children[0] || message, x0 = 200, y = 700, dy = 0, pointerType = "touch" } = {}) {
    const path = pathFrom(on, above);
    const fire = (type, x, yy) => {
      state.clock += 16;
      form.dispatchEvent(new TouchEvent(type, { path, x, y: yy, pointerType, timeStamp: state.clock }));
    };
    const before = state.commits.length;
    fire("pointerdown", x0, y);
    for (let i = 1; i <= 4; i += 1) fire("pointermove", x0 + (dx * i) / 4, y + (dy * i) / 4);
    fire("pointerup", x0 + dx, y + dy);
    return state.commits.length > before ? state.commits[state.commits.length - 1] : "";
  }
  return { form, message, state, hooks, binding, drag, carousel };
}

const RIGHT = 220; // finger left -> right: next chat (past 35 % of 400px)
const LEFT = -220; // right -> left: back

// --- CSS: the browser leaves horizontal moves on the input row to the gesture (both variants) ---
assert.match(css, /\.wrap\.swipe-chats \.composer-row,\s*\.wrap\.swipe-chats \.composer-field \{\s*touch-action: pan-y pinch-zoom;/);

for (const haUi of [false, true]) {
  const variant = haUi ? "HA components" : "standard";
  const markup = composerMarkup(haUi);
  const form = parse(markup);
  const row = form.byClass(haUi ? "composer-field" : "composer-row");
  assert.ok(row, `${variant}: the input row the gesture listens on`);
  const input = haUi ? row.byTag("ha-textarea") : row.byTag("textarea");
  assert.ok(input, `${variant}: the message input sits in the swipe row`);
  assert.equal(swipeAreaOf(pathFrom(input.children[0] || input, [])), true, `${variant}: touch on the input starts a swipe`);
  assert.equal(swipeAreaOf(pathFrom(row.byClass("send"), [])), true, `${variant}: and on the send button`);
  assert.equal(swipeAreaOf(pathFrom(form.byClass("attach-row"), [])), false, `${variant}: not on the attachment chips`);
  assert.equal(swipeAreaOf(pathFrom(form.byClass("next-row"), [])), false, `${variant}: not on the "next" row`);
  assert.equal(swipeAreaOf(pathFrom(form.byClass("approvals"), [])), false, `${variant}: not on an approval card`);

  // 1) With unread replies: the newest unread first, then pins, then the rest.
  {
    const view = mountView({
      haUi,
      open: "r1",
      chats: [
        { id: "p1", pinned: true, updated_at: "2026-12-01T00:00:00Z" },
        { id: "p2", pinned: true, updated_at: "2026-12-02T00:00:00Z" },
        { id: "r1", updated_at: "2026-12-10T00:00:00Z" },
        { id: "r2", unread: true, updated_at: "2026-12-11T00:00:00Z" },
        { id: "r3", unread: true, updated_at: "2026-12-12T00:00:00Z" },
        { id: "r4", updated_at: "2026-12-09T00:00:00Z" },
      ],
    });
    assert.equal(view.drag(RIGHT), "r3", `${variant}: unread, newest first`);
    assert.equal(view.state.begun, 1, `${variant}: the view followed the finger (drag started once)`);
    assert.equal(view.drag(RIGHT), "r2", `${variant}: the next unread`);
    assert.equal(view.drag(RIGHT), "p1", `${variant}: then the pins`);
    assert.equal(view.drag(LEFT), "r2", `${variant}: right -> left goes back`);
    assert.equal(view.binding.clickBlocked(), true, `${variant}: the drag is no tap on send`);
    assert.deepEqual(view.state.errors, [], `${variant}: nothing thrown`);
  }

  // 2) Without unread replies, pinned + unpinned, read at a reading pace (> 1 min per chat):
  //    every chat once, then a NEW ROUND instead of a dead end (the 1.6.5b4 regression).
  {
    const chats = [
      { id: "p1", pinned: true, updated_at: "2026-12-01T00:00:00Z" },
      { id: "p2", pinned: true, updated_at: "2026-12-02T00:00:00Z" },
    ];
    for (let i = 1; i <= 6; i += 1) chats.push({ id: `c${i}`, updated_at: `2026-12-1${i}T00:00:00Z` });
    const view = mountView({ haUi, open: "p1", chats });
    const seen = ["p1"];
    for (let i = 0; i < 7; i += 1) {
      view.state.clock += SWIPE_SNAPSHOT_TTL_MS + 5_000;
      const id = view.drag(RIGHT);
      assert.ok(id, `${variant}: swipe ${i + 1} switched`);
      seen.push(id);
    }
    assert.deepEqual([...seen].sort(), chats.map((chat) => chat.id).sort(), `${variant}: every chat reached, pinned and unpinned`);
    assert.equal(new Set(seen).size, seen.length, `${variant}: no ping-pong between pins`);
    // At the end of the round, after a pause: on again (1.6.5b4..b9: "" forever, the swipe was dead).
    view.state.clock += SWIPE_SNAPSHOT_TTL_MS + 5_000;
    const again = view.drag(RIGHT);
    assert.ok(again && again !== view.state.commits.at(-2), `${variant}: a new round, never a dead end`);
    // A chat visited earlier gets a new reply: it comes next.
    const back = seen[2];
    view.state.list = view.state.list.map((chat) => (chat.id === back ? { ...chat, unread: true, updated_at: "2026-12-31T00:00:00Z" } : chat));
    view.state.clock += SWIPE_SNAPSHOT_TTL_MS + 5_000;
    assert.equal(view.drag(RIGHT), back, `${variant}: a new reply in an already visited chat comes next`);
    // Also within the minute (fast swiping), a fresh reply is not out of reach.
    const other = seen[4];
    view.state.list = view.state.list.map((chat) => (chat.id === other ? { ...chat, unread: true, updated_at: "2027-01-01T00:00:00Z" } : chat));
    const walked = [];
    for (let i = 0; i < 12; i += 1) {
      view.state.clock += 1_000;
      const id = view.drag(RIGHT);
      if (!id) break;
      walked.push(id);
      if (id === other) break;
    }
    assert.ok(walked.includes(other), `${variant}: the fresh reply is reached while swiping fast`);
    assert.deepEqual(view.state.errors, [], `${variant}: nothing thrown`);
  }

  // 3) A page-wide carousel left standing at the end (remount, app back from background): still works.
  {
    const shared = createSwipeCarousel();
    const chats = [{ id: "a", pinned: true }, { id: "b" }, { id: "c" }];
    const first = mountView({ haUi, open: "a", chats, carousel: shared });
    assert.equal(first.drag(RIGHT), "b");
    assert.equal(first.drag(RIGHT), "c");
    const remount = mountView({ haUi, open: "c", chats, carousel: shared });
    remount.state.clock = first.state.clock + SWIPE_SNAPSHOT_TTL_MS + 1;
    assert.equal(remount.drag(RIGHT), "a", `${variant}: after a remount at the end: a new round`);
  }

  // 4) A single chat: the drag starts and springs back (bounce), no switch.
  {
    const view = mountView({ haUi, open: "solo", chats: [{ id: "solo" }] });
    assert.equal(view.drag(RIGHT), "", `${variant}: single chat: no switch`);
    assert.equal(view.state.begun, 1, `${variant}: single chat: the view still follows (rubber band)`);
    assert.equal(view.state.cancels.length, 1, `${variant}: single chat: springs back`);
    assert.equal(view.drag(LEFT), "", `${variant}: single chat, other way: bounce`);
  }

  // 5) What must not start a swipe.
  {
    const chats = [{ id: "a" }, { id: "b" }];
    const view = mountView({ haUi, open: "a", chats });
    assert.equal(view.drag(RIGHT, { pointerType: "mouse" }), "", `${variant}: a mouse drag selects text`);
    assert.equal(view.drag(RIGHT, { x0: SWIPE_EDGE_PX - 4 }), "", `${variant}: the system back-gesture edge`);
    assert.equal(view.drag(30, { dy: -200 }), "", `${variant}: a vertical move scrolls`);
    assert.equal(view.drag(RIGHT, { on: view.form.byClass("attach-row") }), "", `${variant}: attachment chips`);
    view.message.value = "draft";
    assert.equal(view.drag(RIGHT), "", `${variant}: text in the input`);
    view.message.value = "";
    view.state.option = false;
    assert.equal(view.drag(RIGHT), "", `${variant}: option "swipe between chats" off`);
    view.state.option = true;
    assert.equal(view.state.begun, 0, `${variant}: none of them moved the view`);
    assert.equal(view.drag(RIGHT), "b", `${variant}: and then a real swipe works`);
  }

  // 6) A throwing step is logged, the drag cancelled, the next swipe works.
  {
    const view = mountView({ haUi, open: "a", chats: [{ id: "a" }, { id: "b" }, { id: "c" }] });
    const begin = view.hooks.begin;
    view.hooks.begin = () => {
      throw new Error("preview broke");
    };
    assert.equal(view.drag(RIGHT), "", `${variant}: broken drag: no switch`);
    assert.equal(view.state.errors.length, 1, `${variant}: logged to the console`);
    assert.match(String(view.state.errors[0][0]), /composer swipe \(pointermove\) failed/);
    view.hooks.begin = begin;
    assert.equal(view.drag(RIGHT), "b", `${variant}: the next swipe works again`);
  }
}

// --- chat.js uses exactly this binding on its composer form ---
assert.match(chatSrc, /const composerSwipe = bindComposerSwipe\(form, \{/);
assert.match(chatSrc, /allowed: swipeAllowed,/);
assert.match(chatSrc, /teardown\.push\(\(\) => composerSwipe\.unbind\(\)\);/);
assert.match(chatSrc, /function swipeCarouselArgs\(\) \{[\s\S]*?unread: swipeUnread,/);
assert.doesNotMatch(chatSrc, /form\.addEventListener\("pointerdown"/, "one place for the gesture listeners");

console.log("swipe_composer_dom: ok");
