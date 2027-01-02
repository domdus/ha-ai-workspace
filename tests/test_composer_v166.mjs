/**
 * Composer and phone keyboard (1.6.8b6, 1.6.8b9): deliberate changes on top of v1.6.6, everything else as in v1.6.6.
 *
 * Kept byte-equal to v1.6.6 (snapshot from the v1.6.6 tag): the composer CSS (sticky at the bottom of
 * the height: 100% chat column, lifted only by --ai-keyboard-inset), the panel's viewport cap, host /
 * toolbar / content rules, the container size and the panel registration (Home Assistant pads the panel).
 *
 * Changed on purpose (asserted below and in test_keyboard_transition.mjs, not by snapshot):
 * - 1.6.8b9: a keyboard movement is one transition (keyboard_transition.js, replaces keyboard_inset.js):
 *   the chat's layout is held while the keyboard moves and the composer jumps once; no timers.
 *   The panel's .content clips with overflow: clip; .wrap.kb-moving turns transitions and anchoring off.
 * - The safe area is applied once at the top and once at the bottom: when Home Assistant pads the
 *   container, the toolbar's --safe-area-inset-top and --safe-area-inset-bottom are 0.
 * - window "resize" measures the prompt field again only for a new width (the Companion app resizes
 *   the WebView on every keyboard frame).
 *
 * Run:     node tests/test_composer_v166.mjs
 * Refresh: node tests/test_composer_v166.mjs --update   (reads the files from git tag v1.6.6;
 *          only for a deliberate change of the kept regions)
 */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { containerPads, containerPadsTop } from "../custom_components/ai_workspace/www/panel_safe_area.js";

const ROOT = new URL("../", import.meta.url);
const SNAPSHOT = new URL("./snapshots/composer_v1.6.6.json", import.meta.url);
const TAG = "v1.6.6";
const FILES = {
  chat: "custom_components/ai_workspace/www/chat.js",
  css: "custom_components/ai_workspace/www/chat.css",
  panel: "custom_components/ai_workspace/www/panel.js",
  init: "custom_components/ai_workspace/__init__.py",
};

function span(text, start, end, name) {
  const a = text.indexOf(start);
  assert.ok(a >= 0, `${name}: start not found: ${start}`);
  const b = text.indexOf(end, a + start.length);
  assert.ok(b > a, `${name}: end not found: ${end}`);
  return text.slice(a, b);
}

/** The selector right before "{": its last line, plus earlier lines of a comma list. */
function selectorOf(before) {
  const lines = before.replace(/\/\*[\s\S]*?\*\//g, "").split("\n").map((l) => l.trim());
  while (lines.length && !lines.at(-1)) lines.pop();
  const out = [lines.pop() || ""];
  while (lines.length && lines.at(-1).endsWith(",")) out.unshift(lines.pop());
  return out.join(" ");
}

/** Innermost CSS rules (also inside @media) whose selector matches or whose text mentions a word. */
function cssRules(text, { selectors = [], words = [] }) {
  const out = [];
  // Template constants inside a JS style block (${VIEWPORT_CAP}) are kept as a marker.
  const flat = text.replace(/\$\{([A-Z_]+)\}/g, "@$1@");
  for (const m of flat.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
    const selector = selectorOf(m[1]);
    const rule = `${selector} {${m[2]}}`;
    if (selectors.includes(selector) || words.some((w) => rule.includes(w))) out.push(rule);
  }
  return out;
}

function extract(read) {
  const css = read(FILES.css);
  const panel = read(FILES.panel);
  const init = read(FILES.init);
  return {
    "chat.css composer and keyboard rules": cssRules(css, { selectors: [".composer"], words: ["keyboard"] }),
    "panel.js viewport cap": span(panel, "const VIEWPORT_CAP", "\n\n", "cap"),
    "panel.js host, toolbar and content": cssRules(panel, { selectors: [":host", "ha-top-app-bar-fixed", ".content"] }),
    "panel.js container size": span(panel, '    const panel = this.closest("ha-panel-custom");', "    }\n", "container"),
    "__init__.py panel registration": span(init, "await panel_custom.async_register_panel(", "\n    )", "register"),
  };
}

const readNow = (path) => readFileSync(new URL(path, ROOT), "utf8");

if (process.argv.includes("--update")) {
  const readTag = (path) => execFileSync("git", ["show", `${TAG}:${path}`], { cwd: ROOT, encoding: "utf8" });
  writeFileSync(SNAPSHOT, `${JSON.stringify({ tag: TAG, regions: extract(readTag) }, null, 2)}\n`);
  console.log(`snapshot written from ${TAG}`);
  process.exit(0);
}

/**
 * Deliberate changes in 1.6.8b9 (keyboard_transition.js), undone before the byte comparison and asserted
 * on their own in test_keyboard_transition.mjs: the panel's .content clips without being a scroll
 * container (overflow: clip after the overflow: hidden fallback), and the .wrap.kb-moving rules.
 */
function withoutB9(regions) {
  const out = structuredClone(regions);
  const css = "chat.css composer and keyboard rules";
  out[css] = out[css].filter((rule) => !rule.startsWith(".wrap.kb-moving"));
  const panel = "panel.js host, toolbar and content";
  out[panel] = out[panel].map((rule) =>
    rule.replace(/\n\s+\/\* Clips without being a scroll container:[\s\S]*?\*\/\n\s+overflow: clip;/, ""),
  );
  return out;
}

// 1. Composer CSS and panel layout byte-equal to v1.6.6 (apart from the 1.6.8b9 changes above).
{
  const snap = JSON.parse(readFileSync(SNAPSHOT, "utf8"));
  assert.equal(snap.tag, TAG);
  const full = extract(readNow);
  assert.ok(full["panel.js host, toolbar and content"].some((rule) => rule.includes("overflow: clip;")));
  const now = withoutB9(full);
  assert.deepEqual(Object.keys(now), Object.keys(snap.regions));
  for (const [name, want] of Object.entries(snap.regions)) {
    assert.deepEqual(now[name], want, `${name} differs from ${TAG}`);
  }
}

// 2. Nothing of 1.6.7b2 / 1.6.8b4 left: HA pads the panel, the panel never switches the bottom inset itself.
{
  const www = new URL("custom_components/ai_workspace/www/", ROOT);
  assert.ok(!existsSync(new URL("keyboard_chrome.js", www)), "keyboard_chrome.js is gone");
  assert.ok(!existsSync(new URL("custom_components/ai_workspace/panel_options.py", ROOT)));
  assert.doesNotMatch(readNow(FILES.init), /handle_safe_area|safe_area_kwargs/);
  const chat = readNow(FILES.chat);
  assert.doesNotMatch(chat, /keyboard_chrome|onKeyboard|KeyboardChrome/);
  assert.doesNotMatch(chat, /--safe-area-inset-bottom/, "the chat never touches the bottom inset");
  const panel = readNow(FILES.panel);
  assert.doesNotMatch(panel, /onKeyboard|:host\(\[keyboard\]\)/);
  // No VirtualKeyboard API / interactive-widget: the Android WebView ignores overlaysContent and both
  // would change Home Assistant's whole document.
  assert.doesNotMatch(chat + panel, /virtualKeyboard|overlaysContent|interactive-widget/);
}

// 3. Safe area once: the toolbar drops top and bottom, each only when the container pads that side.
{
  const panel = readNow(FILES.panel);
  const overrides = [...panel.matchAll(/([^{}]*)\{([^{}]*--safe-area-inset-[a-z]+\s*:[^{}]*)\}/g)].map(
    ([, selector, body]) => [selectorOf(selector), body.trim()],
  );
  assert.deepEqual(overrides, [
    [":host([ha-pads-top]) ha-top-app-bar-fixed", "--safe-area-inset-top: 0px;"],
    [":host([ha-pads-bottom]) ha-top-app-bar-fixed", "--safe-area-inset-bottom: 0px;"],
  ]);
  assert.match(panel, /this\.toggleAttribute\("ha-pads-top", pads\(container, "top",/);
  assert.match(panel, /this\.toggleAttribute\("ha-pads-bottom", pads\(container, "bottom",/);
  assert.match(panel, /import\(`\.\/panel_safe_area\.js\$\{CACHE\}`\)/);
}

// 4. 1.6.8b9: the keyboard is one transition (keyboard_transition.js, see test_keyboard_transition.mjs).
//    The lift above a visual-viewport keyboard is measured once when the keyboard settled (or taken from
//    the remembered keyboard on its first frame); no timers. 1.6.8b10: an opening keyboard with nothing
//    remembered lifts the composer per resize event (riding), and blur keeps the lift until the end.
{
  const chat = readNow(FILES.chat);
  const block = span(chat, "  function hideKeyboard() {", "  function clearMotion() {", "keyboard");
  assert.match(block, /function syncKeyboardLift\(riding = false\) \{/);
  assert.match(block, /keyboardInset\(\{/, "the lift rule of 1.6.6");
  assert.match(block, /createKeyboardTransition\(\{/);
  assert.doesNotMatch(block, /setTimeout|setInterval|keyboardWroteAt|keyboardRaf/);
  assert.match(chat, /await import\(`\.\/keyboard_transition\.js\$\{CACHE\}`\)/);

  const listeners = span(chat, '  if (messageEl) {\n    // Focus and blur start a keyboard transition', "  function fromComposerField(", "listeners");
  assert.doesNotMatch(listeners, /setTimeout/, "no 280 ms after focus, no 60 ms after blur");
  assert.match(listeners, /addEventListener\("blur", \(\) => \{\n\s+if \(keyboardTransitions\(\)\) keyboardMove\.start\("blur"\);\n\s+else if \(keyboardOpen\) clearKeyboardLock\(\);/);
  assert.match(listeners, /listen\(window\.visualViewport, "resize", \(\) => \{\n\s+if \(keyboardResize\(\)\) return;\n\s+settleLayout\(\);\n\s+syncKeyboardLift\(\);/);

  // Height-only resizes (keyboard frames in the Companion app) do not measure the prompt field.
  const resize = span(chat, "  let composerWidth = window.innerWidth;", "  listen(document,", "resize");
  assert.match(resize, /if \(window\.innerWidth === composerWidth\) return;[\s\S]*resizeComposer\(\)/);

  // The composer has no transition on its position; the keyboard states turn the grid transition off.
  const css = readNow(FILES.css);
  for (const rule of cssRules(css, { selectors: [".composer", ".wrap.keyboard-open .composer", ".chat.welcome .stage"] })) {
    assert.doesNotMatch(rule, /transition/, rule);
  }
}

// containerPadsTop: HA 2026.8+ (inline var), computed padding, older HA / desktop without padding.
{
  const el = (inline, computed) => ({ style: { paddingTop: inline }, computed });
  const style = (node) => ({ paddingTop: node.computed });
  assert.equal(containerPadsTop(el("var(--safe-area-inset-top)", "0px"), style), true, "HA pads, inset still 0");
  assert.equal(containerPadsTop(el("var(--safe-area-inset-top)", "24px"), style), true);
  assert.equal(containerPadsTop(el("", "24px"), style), true, "padding from a stylesheet");
  assert.equal(containerPadsTop(el("", "0px"), style), false, "older Home Assistant: no padding");
  assert.equal(containerPadsTop(el(undefined, ""), style), false);
  assert.equal(containerPadsTop(el("", "24px"), () => { throw new Error("x"); }), false);
  assert.equal(containerPadsTop(null, style), false);

  // Top band = container padding + toolbar padding; must equal the inset exactly once.
  const INSET = 24;
  for (const haPads of [true, false]) {
    const container = haPads ? el("var(--safe-area-inset-top)", `${INSET}px`) : el("", "0px");
    const containerTop = haPads ? INSET : 0;
    const toolbarTop = containerPadsTop(container, style) ? 0 : INSET;
    assert.equal(containerTop + toolbarTop, INSET, `top inset once (HA pads: ${haPads})`);
  }
}

// containerPads bottom: same rules as the top; the inset counts even while it is 0 (keyboard open).
{
  const el = (inline, computed) => ({ style: { paddingBottom: inline }, computed });
  const style = (node) => ({ paddingBottom: node.computed });
  assert.equal(containerPads(el("var(--safe-area-inset-bottom)", "0px"), "bottom", style), true, "keyboard open: inset 0");
  assert.equal(containerPads(el("var(--safe-area-inset-bottom)", "48px"), "bottom", style), true);
  assert.equal(containerPads(el("", "48px"), "bottom", style), true);
  assert.equal(containerPads(el("", "0px"), "bottom", style), false, "older Home Assistant");
  assert.equal(containerPads(el("var(--safe-area-inset-top)", "0px"), "bottom", style), false, "the top var does not count");
  assert.equal(containerPads(el("var(--safe-area-inset-bottom)", "0px"), "left", style), false);
  assert.equal(containerPads(null, "bottom", style), false);

  // Composer distance from the screen bottom = container padding + toolbar padding = the inset once,
  // also while the Companion app animates the inset from 48 to 0 with the keyboard.
  for (const inset of [48, 24, 0]) {
    for (const haPads of [true, false]) {
      const container = haPads ? el("var(--safe-area-inset-bottom)", `${inset}px`) : el("", "0px");
      const containerBottom = haPads ? inset : 0;
      const toolbarBottom = containerPads(container, "bottom", style) ? 0 : inset;
      assert.equal(containerBottom + toolbarBottom, inset, `bottom inset once (inset ${inset}, HA pads: ${haPads})`);
    }
  }
}

console.log("composer 1.6.8b9 ok");
