/**
 * keyboard_inset.js: the composer lift above a keyboard that only shrinks the visual viewport.
 * Run: node tests/test_keyboard_inset.mjs
 */
import assert from "node:assert/strict";
import { KEYBOARD_OPEN_PX, keyboardInset } from "../custom_components/ai_workspace/www/keyboard_inset.js";

const step = (state, chatBottom, viewportHeight, focused = true) =>
  keyboardInset({ chatBottom, viewportHeight, focused, open: state.open });

// Not focused, no visualViewport, nothing covered: no lift.
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: 500, focused: false, open: true }), { inset: 0, open: false });
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: null, focused: true, open: false }), { inset: 0, open: false });
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: NaN, focused: true, open: false }), { inset: 0, open: false });
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: 800, focused: true, open: false }), { inset: 0, open: false });
// Small gaps (rounding, a browser toolbar) do not open it.
assert.deepEqual(keyboardInset({ chatBottom: 800, viewportHeight: 800 - KEYBOARD_OPEN_PX, focused: true, open: false }), { inset: 0, open: false });
assert.deepEqual(keyboardInset({ chatBottom: 800.4, viewportHeight: 500, focused: true, open: false }), { inset: 300, open: true });

// Visual-viewport keyboard (WebView 139+ without host resize, Chrome, iOS), animated frame by frame:
// every event moves the composer by exactly the covered part, in that event (no step, no throttle).
{
  const chatBottom = 760; // the panel's bottom safe-area padding lies below the chat and is not counted
  const opening = [800, 790, 760, 700, 620, 540, 480, 452, 450];
  let state = { inset: 0, open: false };
  const lifts = [];
  for (const vh of opening) {
    state = step(state, chatBottom, vh);
    lifts.push(state.inset);
  }
  assert.deepEqual(lifts, [0, 0, 0, 0, 140, 220, 280, 308, 310]);
  // A 1 px change is written too (1.6.6 skipped < 8 px and < 48 px within 120 ms).
  state = step(state, chatBottom, 449);
  assert.equal(state.inset, 311);

  // Closing: follows every value down to 0, also below the opening threshold (no last jump).
  const closing = [480, 600, 700, 740, 755, 760, 800];
  const down = [];
  for (const vh of closing) {
    state = step(state, chatBottom, vh);
    down.push(state.inset);
  }
  assert.deepEqual(down, [280, 160, 60, 20, 5, 0, 0]);
  assert.equal(state.open, false);
}

// Page-resizing keyboard (Companion app 2026.11/12 resizes the WebView each frame): the chat bottom
// moves with the viewport, so the lift stays 0 and the sticky composer follows the layout alone.
{
  let state = { inset: 0, open: false };
  for (const h of [800, 760, 700, 600, 500, 450]) {
    state = step(state, h - 48, h);
    assert.deepEqual(state, { inset: 0, open: false });
  }
}

// Focus leaves the field while the keyboard is still up: the lift is dropped at once.
{
  let state = step({ open: false }, 760, 450);
  assert.equal(state.open, true);
  state = step(state, 760, 450, false);
  assert.deepEqual(state, { inset: 0, open: false });
}

console.log("keyboard inset ok");
