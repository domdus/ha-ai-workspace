/**
 * Keyboard and bottom safe-area inset (1.6.8b4): while the on-screen keyboard is up the panel drops
 * --safe-area-inset-bottom, switched in the same animation frame as the composer offset, so the
 * composer follows the keyboard in one step (Android Companion app changes the inset in its own
 * frame). The top inset (1.6.7b2) stays untouched.
 * Run: node tests/test_keyboard_chrome.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createKeyboardChrome, KEYBOARD_MIN_PX } from "../custom_components/ai_workspace/www/keyboard_chrome.js";

const W = 400;

// Opening: focus first, then the viewport shrinks in steps (Android resize, inset change).
{
  const kb = createKeyboardChrome();
  assert.equal(kb.update({ height: 800, width: W, focused: false }), false);
  assert.equal(kb.update({ height: 800, width: W, focused: true }), false, "focus alone is no keyboard");
  assert.equal(kb.update({ height: 760, width: W, focused: true }), false, "address bar size is no keyboard");
  assert.equal(kb.update({ height: 500, width: W, focused: true }), true);
  assert.equal(kb.update({ height: 470, width: W, focused: true }), true, "further steps keep it up");
  // Blur while the keyboard still slides down: the inset is not restored yet (no extra step).
  assert.equal(kb.update({ height: 470, width: W, focused: false }), true);
  assert.equal(kb.update({ height: 600, width: W, focused: false }), true);
  // Back to full height: inset returns in this frame.
  assert.equal(kb.update({ height: 800, width: W, focused: false }), false);
  assert.equal(kb.shown, false);
}

// Without focus a smaller viewport (e.g. another app's split screen) does not count.
{
  const kb = createKeyboardChrome();
  kb.update({ height: 800, width: W, focused: false });
  assert.equal(kb.update({ height: 400, width: W, focused: false }), false);
}

// Threshold.
{
  const kb = createKeyboardChrome();
  kb.update({ height: 800, width: W, focused: true });
  assert.equal(kb.update({ height: 800 - KEYBOARD_MIN_PX + 1, width: W, focused: true }), false);
  assert.equal(kb.update({ height: 800 - KEYBOARD_MIN_PX, width: W, focused: true }), true);
}

// Rotation starts a new full height and never leaves the inset off.
{
  const kb = createKeyboardChrome();
  kb.update({ height: 800, width: W, focused: true });
  assert.equal(kb.update({ height: 450, width: W, focused: true }), true);
  assert.equal(kb.update({ height: 300, width: 800, focused: true }), false);
  assert.equal(kb.update({ height: 400, width: 800, focused: false }), false);
  // Missing data changes nothing.
  assert.equal(kb.update({ height: 0, width: 800, focused: true }), false);
  kb.reset();
  assert.equal(kb.shown, false);
}

// Wiring: panel drops only the bottom inset; chat switches it before measuring, in the rAF.
{
  const panel = readFileSync(new URL("../custom_components/ai_workspace/www/panel.js", import.meta.url), "utf8");
  assert.match(panel, /:host\(\[keyboard\]\)\s*\{\s*--safe-area-inset-bottom:\s*0px;\s*\}/);
  assert.doesNotMatch(panel, /:host\(\[keyboard\]\)\s*\{[^}]*inset-top/);
  assert.match(panel, /onKeyboard: \(shown\) => this\.toggleAttribute\("keyboard"/);
  const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  const apply = chat.slice(chat.indexOf("function applyKeyboardInset()"));
  assert.ok(apply.indexOf("syncKeyboardChrome();") > 0);
  assert.ok(apply.indexOf("syncKeyboardChrome();") < apply.indexOf("keyboardGap()"), "inset switched before the measure");
  assert.match(chat, /keyboardRaf = requestAnimationFrame\(applyKeyboardInset\)/);
  // No transition on the composer position.
  const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
  const composer = css.match(/\n\.composer \{[^}]*\}/)[0];
  assert.doesNotMatch(composer, /transition/);
}

console.log("keyboard chrome ok");
