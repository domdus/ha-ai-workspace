/**
 * Reading position across rotation / resize (scroll_anchor.js) and its wiring in chat.js.
 * Run: node tests/test_scroll_anchor.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  PIN_SLACK,
  captureScrollAnchor,
  createLayoutKeeper,
  instantScroll,
  restoreScrollAnchor,
  topVisibleItem,
} from "../custom_components/ai_workspace/www/scroll_anchor.js";

const www = new URL("../custom_components/ai_workspace/www/", import.meta.url);
const chatSrc = readFileSync(new URL("chat.js", www), "utf8");
const cssSrc = readFileSync(new URL("chat.css", www), "utf8");
const workflow = readFileSync(new URL("../.github/workflows/validate.yml", import.meta.url), "utf8");

// --- A tiny layout model: rows reflow with the width like wrapped text. ---------------------
function makeChat({ width = 400, height = 800, rows = 190, chars = (i) => 120 + ((i * 37) % 900) } = {}) {
  const writes = [];
  const items = [];
  const chat = {
    width,
    height,
    _top: 0,
    style: { scrollBehavior: "" },
    get offsetWidth() {
      return this.width;
    },
    get offsetHeight() {
      return this.height;
    },
    get clientHeight() {
      return this.height;
    },
    get scrollHeight() {
      return items.reduce((sum, item) => sum + item.h(), 0);
    },
    get scrollTop() {
      return this._top;
    },
    set scrollTop(value) {
      writes.push({ value, behavior: this.style.scrollBehavior });
      this._top = Math.max(0, Math.min(this.scrollHeight - this.clientHeight, value));
    },
    getBoundingClientRect() {
      return { top: 0, bottom: this.height };
    },
  };
  const offsetOf = (index) => items.slice(0, index).reduce((sum, item) => sum + item.h(), 0);
  for (let i = 0; i < rows; i += 1) {
    const item = {
      index: i,
      isConnected: true,
      extra: 0,
      classList: { contains: () => false },
      h() {
        const lines = Math.ceil((chars(i) * 8) / Math.max(1, chat.width - 40));
        return lines * 20 + 24 + this.extra;
      },
      getBoundingClientRect() {
        const top = offsetOf(i) - chat.scrollTop;
        return { top, bottom: top + this.h() };
      },
    };
    items.push(item);
  }
  const log = { children: items };
  const toBottom = () => {
    chat.scrollTop = chat.scrollHeight;
  };
  const dist = () => chat.scrollHeight - chat.scrollTop - chat.clientHeight;
  return { chat, log, items, writes, toBottom, dist };
}

function fakeFrames() {
  let queue = [];
  let t = 0;
  return {
    raf: (fn) => queue.push(fn),
    now: () => t,
    // One frame, 16 ms later.
    step() {
      t += 16;
      const run = queue;
      queue = [];
      run.forEach((fn) => fn(t));
      return run.length;
    },
    flush(max = 200) {
      let n = 0;
      while (queue.length && n < max) {
        this.step();
        n += 1;
      }
      return n;
    },
    pending: () => queue.length,
  };
}

// --- capture / restore -------------------------------------------------------------------
{
  const { chat, log, toBottom } = makeChat();
  toBottom();
  assert.deepEqual(captureScrollAnchor(chat, log), { bottom: true }, "at the end: pinned");
  chat.scrollTop = chat.scrollTop - (PIN_SLACK - 10);
  assert.equal(captureScrollAnchor(chat, log).bottom, true, "within the slack still counts as bottom");
  chat.scrollTop = 5000;
  const anchor = captureScrollAnchor(chat, log);
  assert.equal(anchor.bottom, false);
  assert.ok(anchor.el, "reading: topmost visible row");
  const rect = anchor.el.getBoundingClientRect();
  assert.ok(rect.top <= 0 && rect.bottom > 0, "anchor row straddles the chat's top edge");
  assert.equal(topVisibleItem(chat, log), anchor.el);
  assert.equal(captureScrollAnchor(chat, log, { pinned: true }).bottom, true, "follow mode wins");
}

// --- instantScroll overrides a smooth CSS scroll-behavior --------------------------------
{
  const { chat, writes } = makeChat();
  chat.style.scrollBehavior = "smooth";
  instantScroll(chat, 1234);
  assert.equal(writes.at(-1).behavior, "auto", "written with scroll-behavior: auto");
  assert.equal(chat.style.scrollBehavior, "smooth", "inline style restored afterwards");
}

// --- the bug: at the bottom, rotate to landscape and back --------------------------------
{
  const { chat, log, items, writes, toBottom, dist } = makeChat({ width: 400, height: 780 });
  const f = fakeFrames();
  const keeper = createLayoutKeeper({ chatEl: chat, log, logEl: log, isPinned: () => true, raf: f.raf, now: f.now });
  toBottom();
  keeper.capture();
  assert.equal(dist(), 0);

  // Landscape: wider (text shorter) and lower. Old px scrollTop alone would land elsewhere.
  chat.width = 860;
  chat.height = 330;
  assert.ok(dist() !== 0, "px scrollTop no longer at the end after the reflow");
  assert.equal(keeper.checkLayout(), true, "width change starts settling");
  assert.equal(dist(), 0, "pinned to the bottom immediately, no animation");
  assert.ok(writes.every((w) => w.behavior !== "smooth"));
  // Skipped bubbles render late at another height: still pinned on the next frames.
  f.step();
  items[150].extra = 300;
  items[189].extra = 40;
  assert.ok(dist() > 0);
  f.step();
  assert.equal(dist(), 0, "late reflow corrected on the next frame");
  f.flush();
  assert.equal(keeper.settling(), false, "settles");

  // Back to portrait: the reported "extremely far up" case.
  chat.width = 400;
  chat.height = 780;
  assert.ok(dist() > 1000, "px scrollTop would be far up in the history");
  keeper.checkLayout();
  assert.equal(dist(), 0, "back at the bottom instantly");
  f.flush();
  assert.equal(dist(), 0);
  assert.equal(keeper.settling(), false);
}

// --- reading in the middle: the topmost visible bubble stays where it was -----------------
{
  const { chat, log } = makeChat({ width: 400, height: 780 });
  const f = fakeFrames();
  const keeper = createLayoutKeeper({ chatEl: chat, logEl: log, isPinned: () => false, raf: f.raf, now: f.now });
  chat.scrollTop = 20000;
  const before = keeper.capture();
  const el = before.el;
  const offset = before.offset;
  chat.width = 860;
  chat.height = 330;
  keeper.checkLayout();
  f.flush();
  assert.equal(topVisibleItem(chat, log), el, "same bubble on top in landscape");
  assert.ok(Math.abs(el.getBoundingClientRect().top - offset) < 0.5, "same offset in landscape");
  chat.width = 400;
  chat.height = 780;
  keeper.checkLayout();
  f.flush();
  assert.equal(topVisibleItem(chat, log), el, "same bubble on top back in portrait");
  assert.ok(Math.abs(el.getBoundingClientRect().top - offset) < 0.5);
}

// --- capture is frozen while settling (layout-driven scroll events must not overwrite it) ---
{
  const { chat, log, toBottom } = makeChat();
  const f = fakeFrames();
  const keeper = createLayoutKeeper({ chatEl: chat, logEl: log, isPinned: () => false, raf: f.raf, now: f.now });
  chat.scrollTop = 9000;
  const first = keeper.capture();
  chat.width = 700;
  keeper.checkLayout();
  toBottom();
  assert.equal(keeper.capture(), first, "anchor kept while settling");
  f.flush();
  assert.notEqual(keeper.anchor(), first, "fresh anchor once settled");
}

// --- orientationchange before the resize: force, then the late resize -------------------
{
  const { chat, log, toBottom, dist } = makeChat();
  const f = fakeFrames();
  const keeper = createLayoutKeeper({ chatEl: chat, logEl: log, isPinned: () => true, raf: f.raf, now: f.now });
  toBottom();
  keeper.capture();
  assert.equal(keeper.checkLayout({ force: true }), true);
  f.step();
  chat.width = 900;
  chat.height = 300;
  f.step();
  assert.equal(dist(), 0, "the next frame after the late resize is pinned again");
  f.flush();
}

// --- keyboard (height only, watchHeight false) is left to the keyboard logic --------------
{
  const { chat, log } = makeChat();
  const f = fakeFrames();
  const keeper = createLayoutKeeper({ chatEl: chat, logEl: log, isPinned: () => true, raf: f.raf, now: f.now });
  chat.scrollTop = 3000;
  keeper.capture();
  chat.height = 420;
  assert.equal(keeper.checkLayout({ watchHeight: false }), false, "height-only change ignored");
  assert.equal(chat.scrollTop, 3000);
  assert.equal(f.pending(), 0);
  // Keyboard closed and composer blurred: a real height change again, pinned goes to the end.
  chat.height = 780;
  assert.equal(keeper.checkLayout({ watchHeight: true }), true, "baseline followed the keyboard height");
  assert.equal(chat.scrollHeight - chat.scrollTop - chat.clientHeight, 0);
  f.flush();
}

// --- hidden chat (another page open) and user takeover ------------------------------------
{
  const { chat, log } = makeChat();
  const f = fakeFrames();
  const keeper = createLayoutKeeper({ chatEl: chat, logEl: log, isPinned: () => false, raf: f.raf, now: f.now });
  chat.scrollTop = 7000;
  keeper.capture();
  const saved = { w: chat.width, h: chat.height };
  chat.width = 0;
  chat.height = 0;
  assert.equal(keeper.checkLayout(), false, "zero size is ignored");
  chat.width = saved.w;
  chat.height = saved.h;
  assert.equal(keeper.checkLayout(), false, "same size again: nothing to do");

  chat.width = 650;
  keeper.checkLayout();
  assert.equal(keeper.settling(), true);
  keeper.cancel();
  assert.equal(keeper.settling(), false, "touch / wheel stops restoring");
  const top = chat.scrollTop;
  f.flush();
  assert.equal(chat.scrollTop, top, "no writes after cancel");
}

// --- never settles: give up after SETTLE_MAX_MS ------------------------------------------
{
  const { chat, log, items } = makeChat();
  const f = fakeFrames();
  const keeper = createLayoutKeeper({ chatEl: chat, logEl: log, isPinned: () => true, raf: f.raf, now: f.now });
  keeper.capture();
  chat.width = 820;
  keeper.checkLayout();
  let n = 0;
  while (f.pending() && n < 500) {
    items[n % items.length].extra += 5;
    f.step();
    n += 1;
  }
  assert.equal(keeper.settling(), false, "stops after the max settle time");
  assert.ok(n < 100, `bounded (${n} frames)`);
}

// --- restoreScrollAnchor ignores a detached anchor ---------------------------------------
{
  const { chat, log } = makeChat();
  chat.scrollTop = 4000;
  const anchor = captureScrollAnchor(chat, log);
  anchor.el.isConnected = false;
  assert.equal(restoreScrollAnchor(chat, anchor), false);
}

// --- wiring in chat.js / chat.css ----------------------------------------------------------
assert.match(chatSrc, /await import\(`\.\/scroll_anchor\.js\$\{CACHE\}`\)/, "chat.js loads scroll_anchor.js");
assert.match(chatSrc, /scrollBtnWatch\.observe\(chatEl\)/, "ResizeObserver watches the chat box");
assert.match(
  chatSrc,
  /listen\(window, "resize", \(\) => \{\s*(\/\/[^\n]*\n\s*if \(keyboardResize\(\)\) return;\s*)?\/\/[^\n]*\n\s*settleLayout\(\);[^}]*if \(messageEl\) resizeComposer\(\);/,
  "window resize settles the layout before resizeComposer",
);
assert.match(chatSrc, /if \(!layoutKeeper\?\.settling\(\)\) chatEl\.scrollTop = holdTop;/, "no stale px write-back");
assert.match(chatSrc, /listen\(window, "orientationchange", \(\) => settleLayout\(\{ force: true \}\)\)/);
assert.match(chatSrc, /listen\(window\.visualViewport, "resize", \(\) => \{\s*if \(keyboardResize\(\)\) return;\s*settleLayout\(\);/);
assert.match(chatSrc, /if \(dist > farFollowPx\(\)\) \{\s*writeScrollTop\(max\);/, "far follow snaps instead of crawling");
assert.match(chatSrc, /function followBottom\(\) \{[\s\S]{0,300}layoutKeeper\?\.settling\(\)/, "no follow animation while settling");
assert.match(chatSrc, /watchHeight: !keyboardOpen && !composerFocused\(\)/, "keyboard height left to its own logic");
assert.match(chatSrc, /layoutKeeper\.cancel\(\);/, "user input cancels restoring");
assert.match(cssSrc, /\.chat\.reading \{\s*overflow-anchor: auto;/, "native anchoring while reading history");
assert.match(cssSrc, /contain-intrinsic-size: auto /, "content-visibility remembers real sizes");
assert.match(workflow, /node tests\/test_scroll_anchor\.mjs/, "CI runs this test");

console.log("test_scroll_anchor: ok");
