/**
 * keyboard_transition.js: one keyboard movement = one transition; the composer jumps once.
 * Replaces test_keyboard_inset.mjs (keyboard_inset.js, 1.6.8b4-b8, followed the keyboard per frame).
 * Run: node tests/test_keyboard_transition.mjs
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import {
  IDLE_MS,
  KEYBOARD_OPEN_PX,
  MAX_MS,
  STABLE_MS,
  createKeyboardMemory,
  createKeyboardTransition,
  keyboardInset,
  sampleViewport,
  visibleHeight,
} from "../custom_components/ai_workspace/www/keyboard_transition.js";

const ROOT = new URL("../", import.meta.url);
const read = (path) => readFileSync(new URL(path, ROOT), "utf8");

// --- keyboardInset: the lift above a visual-viewport keyboard (unchanged rules since 1.6.6) ---------------
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: 500, focused: false, open: true }), { inset: 0, open: false });
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: null, focused: true, open: false }), { inset: 0, open: false });
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: NaN, focused: true, open: false }), { inset: 0, open: false });
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: 800 - KEYBOARD_OPEN_PX, focused: true, open: false }), { inset: 0, open: false });
assert.deepEqual(keyboardInset({ chatBottom: 800.4, viewportHeight: 500, focused: true, open: false }), { inset: 300, open: true });
// Page-resizing keyboard: the chat bottom moves with the viewport, no lift.
assert.deepEqual(keyboardInset({ chatBottom: 552, viewportHeight: 600, focused: true, open: false }), { inset: 0, open: false });

// --- sampleViewport reads only viewport numbers ----------------------------------------------------------
{
  const reads = [];
  const win = new Proxy(
    { innerWidth: 412, innerHeight: 915, visualViewport: { height: 600.4, offsetTop: 0 } },
    {
      get(target, key) {
        reads.push(key);
        return target[key];
      },
    },
  );
  assert.deepEqual(sampleViewport(win), { w: 412, h: 915, vh: 600, top: 0 });
  assert.deepEqual([...new Set(reads)].sort(), ["innerHeight", "innerWidth", "visualViewport"]);
  assert.deepEqual(sampleViewport({ innerWidth: 400, innerHeight: 700 }), { w: 400, h: 700, vh: 700, top: 0 });
  assert.equal(visibleHeight({ h: 915, vh: 600 }), 600);
  assert.equal(visibleHeight({ h: 600, vh: 600 }), 600);
}

// --- A fake frame clock: raf callbacks run on step(); events (resizes) happen between frames ------------
function harness() {
  let t = 0;
  let queue = [];
  let viewport = { w: 412, h: 915, vh: 915, top: 0 };
  const log = [];
  const tr = createKeyboardTransition({
    read: () => ({ ...viewport }),
    raf: (fn) => {
      queue.push(fn);
      return queue.length;
    },
    caf: () => {},
    now: () => t,
    onStart: (base, why) => log.push(["start", why, base.h]),
    onMove: (base, s, opening) => log.push(["move", opening, base.h, s.h]),
    onEnd: (base, s, info) => log.push(["end", s.h, info.moved, info.reason]),
  });
  const frame = () => {
    t += 16;
    const run = queue;
    queue = [];
    for (const fn of run) fn();
  };
  return {
    tr,
    log,
    frame,
    frames(n) {
      for (let i = 0; i < n; i++) frame();
    },
    set(h, vh = h) {
      viewport = { ...viewport, h, vh };
    },
    pending: () => queue.length,
  };
}

// Companion app: focus, then the WebView is resized on every frame (915 -> 600 in 20 frames).
{
  const k = harness();
  k.tr.start("focus");
  assert.deepEqual(k.log, [["start", "focus", 915]]);
  k.frames(3); // the keyboard takes a moment to start
  for (let i = 1; i <= 20; i++) {
    k.set(Math.round(915 - (315 * i) / 20));
    k.tr.poke("resize"); // the resize event, before the frame
    k.frame();
  }
  // One move (on the first keyboard frame), nothing per frame, no end while it still moves.
  assert.deepEqual(k.log, [
    ["start", "focus", 915],
    ["move", true, 915, 899],
  ]);
  assert.equal(k.tr.active(), true);
  k.frames(Math.ceil(STABLE_MS / 16) + 1);
  assert.deepEqual(k.log.at(-1), ["end", 600, true, "focus"]);
  assert.equal(k.tr.active(), false);
  assert.equal(k.pending(), 0, "the rAF loop stops");
  assert.equal(k.log.length, 3);
}

// Back button: the keyboard closes without blur; the first resize starts the transition (base = the size
// before, given by the caller) and is the first move in the same call.
{
  const k = harness();
  k.set(616);
  k.tr.poke("resize", { w: 412, h: 600, vh: 600, top: 0 });
  assert.deepEqual(k.log, [
    ["start", "resize", 600],
    ["move", false, 600, 616],
  ]);
  for (let h = 632; h <= 915; h += 16) {
    k.set(Math.min(915, h));
    k.tr.poke("resize");
    k.frame();
  }
  k.set(915);
  k.frames(10);
  assert.deepEqual(k.log.at(-1), ["end", 915, true, "resize"]);
  assert.equal(k.log.filter((e) => e[0] === "move").length, 1);
}

// Visual-viewport keyboard (iOS, Chrome): only visualViewport.height changes; one resize with the final size.
{
  const k = harness();
  k.tr.start("focus");
  k.frame();
  k.set(915, 560);
  k.tr.poke("resize");
  k.frames(2);
  assert.equal(k.tr.active(), true, "not ended before STABLE_MS");
  k.frames(Math.ceil(STABLE_MS / 16));
  assert.deepEqual(k.log.map((e) => e[0]), ["start", "move", "end"]);
  assert.equal(k.log[1][1], true, "opening");
}

// Focus without any keyboard movement (keyboard already up, hardware keyboard): ends after IDLE_MS, unmoved.
{
  const k = harness();
  k.tr.start("focus");
  k.frames(Math.floor(IDLE_MS / 16) - 1);
  assert.equal(k.tr.active(), true);
  k.frames(2);
  assert.deepEqual(k.log.at(-1), ["end", 915, false, "focus"]);
}

// Blur right after focus (or focus after blur): one transition, not two.
{
  const k = harness();
  k.tr.start("focus");
  k.frame();
  k.tr.start("blur");
  assert.equal(k.log.filter((e) => e[0] === "start").length, 1);
}

// A keyboard that never settles is released after MAX_MS.
{
  const k = harness();
  k.tr.start("focus");
  let h = 915;
  for (let i = 0; i < MAX_MS / 16 + 2 && k.tr.active(); i++) {
    h = h === 915 ? 900 : 915;
    k.set(h);
    k.tr.poke("resize");
    k.frame();
  }
  assert.equal(k.tr.active(), false);
  assert.equal(k.log.at(-1)[0], "end");
}

// cancel (width changed): no end callback, loop stops.
{
  const k = harness();
  k.tr.start("focus");
  k.tr.cancel();
  k.frames(40);
  assert.deepEqual(k.log, [["start", "focus", 915]]);
}

// --- Memory: the next transition jumps to the remembered target on its first frame ------------------------
{
  const store = new Map();
  const storage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) };
  const mem = createKeyboardMemory(storage);
  const closed = { w: 412, h: 915, vh: 915, top: 0, wrapH: 859, lift: 0 };
  const open = { w: 412, h: 600, vh: 600, top: 0, wrapH: 544, lift: 0 };
  assert.equal(mem.predict(closed, true), null, "nothing remembered yet");
  mem.remember(412, closed, open);
  assert.deepEqual(mem.predict(closed, true), { wrapH: 544, lift: 0 });
  assert.deepEqual(mem.predict(open, false), { wrapH: 859, lift: 0 });
  // Only from the remembered state: another height (toolbar, other keyboard) or width predicts nothing.
  assert.equal(mem.predict({ ...closed, h: 880, vh: 880 }, true), null);
  assert.equal(mem.predict({ ...closed, w: 915 }, true), null);
  // Survives a reload (localStorage), and a broken entry is ignored.
  assert.deepEqual(createKeyboardMemory(storage).predict(closed, true), { wrapH: 544, lift: 0 });
  store.set("ai_workspace_keyboard", "{oops");
  assert.equal(createKeyboardMemory(storage).predict(closed, true), null);
  // Visual-viewport keyboard: the layout stays, the lift is remembered.
  const vmem = createKeyboardMemory(null);
  vmem.remember(390, { w: 390, h: 844, vh: 844, wrapH: 788, lift: 0 }, { w: 390, h: 844, vh: 508, wrapH: 788, lift: 300 });
  assert.deepEqual(vmem.predict({ w: 390, h: 844, vh: 844, top: 0 }, true), { wrapH: 788, lift: 300 });
  // No storage, or one that throws (private mode): memory only.
  const bad = { getItem: () => { throw new Error("x"); }, setItem: () => { throw new Error("x"); } };
  const bmem = createKeyboardMemory(bad);
  bmem.remember(412, closed, open);
  assert.deepEqual(bmem.predict(closed, true), { wrapH: 544, lift: 0 });
}

// --- Simulated chat: the composer's screen position changes once per transition ---------------------------
// Models chat.js: onStart freezes .wrap at its height, onMove jumps to the remembered target, onEnd lets
// the layout follow the viewport. The old code (1.6.8b8) let the layout follow every frame.
{
  const TOP = 56; // toolbar
  const INSET = 48; // bottom safe area, 0 while the keyboard is up
  function run({ remembered }) {
    let viewportH = 915;
    let frozen = null;
    const natural = () => viewportH - TOP - (viewportH < 900 ? 0 : INSET);
    const composerY = () => TOP + (frozen ?? natural());
    const mem = createKeyboardMemory(null);
    if (remembered) mem.remember(412, { w: 412, h: 915, vh: 915, wrapH: 811, lift: 0 }, { w: 412, h: 600, vh: 600, wrapH: 544, lift: 0 });
    let t = 0;
    let queue = [];
    const tr = createKeyboardTransition({
      read: () => ({ w: 412, h: viewportH, vh: viewportH, top: 0 }),
      raf: (fn) => queue.push(fn),
      caf: () => {},
      now: () => t,
      onStart: () => {
        frozen = natural();
      },
      onMove: (base, _s, opening) => {
        const target = mem.predict(base, opening);
        if (target) frozen = target.wrapH;
      },
      onEnd: () => {
        frozen = null;
      },
    });
    const ys = [composerY()];
    const paint = () => {
      t += 16;
      const run = queue;
      queue = [];
      for (const fn of run) fn();
      ys.push(composerY());
    };
    const animate = (from, to) => {
      for (let i = 1; i <= 20; i++) {
        viewportH = Math.round(from + ((to - from) * i) / 20);
        tr.poke("resize");
        paint();
      }
      for (let i = 0; i < 12; i++) paint();
    };
    tr.start("focus");
    paint();
    animate(915, 600);
    const open = ys.splice(0);
    tr.start("blur");
    paint();
    animate(600, 915);
    const moves = (list) => list.filter((y, i) => i > 0 && y !== list[i - 1]).length;
    return { open: moves(open), close: moves(ys), openY: open.at(-1), closeY: ys.at(-1) };
  }
  for (const remembered of [false, true]) {
    const r = run({ remembered });
    assert.equal(r.open, 1, `composer moves once while opening (remembered: ${remembered})`);
    assert.equal(r.close, 1, `composer moves once while closing (remembered: ${remembered})`);
    assert.equal(r.openY, 600, "right above the keyboard");
    assert.equal(r.closeY, 915 - INSET, "above the safe area again");
  }
}

// --- Wiring in chat.js / chat.css / panel.js ---------------------------------------------------------------
{
  const www = new URL("custom_components/ai_workspace/www/", ROOT);
  assert.ok(!existsSync(new URL("keyboard_inset.js", www)), "keyboard_inset.js replaced, not stacked");
  const chat = read("custom_components/ai_workspace/www/chat.js");
  assert.match(chat, /await import\(`\.\/keyboard_transition\.js\$\{CACHE\}`\)/);
  assert.doesNotMatch(chat, /keyboard_inset|syncKeyboardInset/);
  // Resize events go to the transition first (window and visual viewport), the layout keeper only after.
  assert.match(chat, /listen\(window\.visualViewport, "resize", \(\) => \{\n\s+if \(keyboardResize\(\)\) return;/);
  assert.match(chat, /listen\(window, "resize", \(\) => \{\n(\s+\/\/[^\n]*\n)*\s+if \(keyboardResize\(\)\) return;/);
  // Nothing per frame while it runs: no layout keeper, no follow animation, no ResizeObserver work.
  assert.match(chat, /function settleLayout\(opts = layoutWatch\(\)\) \{\n(\s+\/\/[^\n]*\n)*\s+if \(kbMoving\) return false;/);
  assert.match(chat, /function followBottom\(\) \{\n\s+if \([^)]*kbMoving\) return;/);
  assert.match(chat, /if \(holdFollow \|\| !pinBottom \|\| keyboardOpen \|\| kbMoving\) return false;/, "easeToBottom");
  assert.match(chat, /const scrollBtnWatch = new ResizeObserver\(\(\) => \{\n(\s+\/\/[^\n]*\n)*\s+if \(kbMoving\) return;/);
  // Focus and blur start it; no timers in the keyboard code.
  const block = chat.slice(chat.indexOf("  // Phone keyboard (keyboard_transition.js)"), chat.indexOf("  function clearMotion() {"));
  assert.ok(block.length > 1000);
  assert.doesNotMatch(block, /setTimeout|setInterval/);
  assert.match(chat, /keyboardMove\.start\("focus"\)/);
  assert.match(chat, /keyboardMove\.start\("blur"\)/);
  const css = read("custom_components/ai_workspace/www/chat.css");
  assert.match(css, /\.wrap\.kb-moving \.chat \{\s*overflow-anchor: none;/);
  // No CSS transition on anything the keyboard moves.
  for (const sel of [".composer", ".wrap.keyboard-open .composer", ".wrap.kb-moving .chat"]) {
    const at = css.indexOf(`\n${sel} {`);
    assert.ok(at >= 0, sel);
    assert.doesNotMatch(css.slice(at, css.indexOf("}", at)), /transition:\s*(?!none)/, sel);
  }
  assert.match(css, /\.wrap\.kb-moving \{\s*transition: none;/);
  // The mount containers clip without being scroll containers (a frozen, taller chat cannot be scrolled in).
  assert.match(read("custom_components/ai_workspace/www/panel.js"), /overflow: hidden;\n(\s+\/\*[\s\S]*?\*\/\n)?\s+overflow: clip;/);
  assert.match(read("custom_components/ai_workspace/www/overlay.js"), /overflow: hidden;\n(\s+\/\*[\s\S]*?\*\/\n)?\s+overflow: clip;/);
}

console.log("keyboard transition ok");
