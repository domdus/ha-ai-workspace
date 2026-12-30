/**
 * Composer, keyboard and viewport code stay exactly as in v1.6.6 (1.6.8b5).
 *
 * 1.6.7b2 registered the panel with handle_safe_area and 1.6.8b4 added keyboard_chrome.js on top;
 * on the Android Companion app the prompt field then moved in steps when the keyboard opened or
 * closed. 1.6.8b5 went back to v1.6.6 (Home Assistant pads the panel, top and bottom) and only drops
 * the toolbar's second top inset. This test compares the composer/keyboard/viewport code with a
 * snapshot taken from the v1.6.6 tag and checks that the top inset is applied only once.
 *
 * Run:     node tests/test_composer_v166.mjs
 * Refresh: node tests/test_composer_v166.mjs --update   (reads the files from git tag v1.6.6;
 *          only for a deliberate change of the keyboard behavior)
 */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { containerPadsTop } from "../custom_components/ai_workspace/www/panel_safe_area.js";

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
  const chat = read(FILES.chat);
  const css = read(FILES.css);
  const panel = read(FILES.panel);
  const init = read(FILES.init);
  return {
    // hideKeyboard, composerFocused, keyboard state, clear/sync/gap/applyKeyboardInset
    "chat.js keyboard inset": span(chat, "  function keepComposerFocus() {", "  function clearMotion() {", "keyboard"),
    "chat.js layout watch": span(chat, "  // The on-screen keyboard changes only the height", "  function settleLayout(", "watch"),
    "chat.js focus and viewport listeners": span(
      chat,
      '  if (messageEl) {\n    messageEl.addEventListener("focus"',
      "  function fromComposerField(",
      "listeners",
    ),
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

// 1. Composer / keyboard / viewport code byte-equal to v1.6.6.
{
  const snap = JSON.parse(readFileSync(SNAPSHOT, "utf8"));
  assert.equal(snap.tag, TAG);
  const now = extract(readNow);
  assert.deepEqual(Object.keys(now), Object.keys(snap.regions));
  for (const [name, want] of Object.entries(snap.regions)) {
    assert.deepEqual(now[name], want, `${name} differs from ${TAG}`);
  }
}

// 2. Nothing of 1.6.7b2 / 1.6.8b4 left: HA pads the panel, no keyboard switch of the bottom inset.
{
  const www = new URL("custom_components/ai_workspace/www/", ROOT);
  assert.ok(!existsSync(new URL("keyboard_chrome.js", www)), "keyboard_chrome.js is gone");
  assert.ok(!existsSync(new URL("custom_components/ai_workspace/panel_options.py", ROOT)));
  assert.doesNotMatch(readNow(FILES.init), /handle_safe_area|safe_area_kwargs/);
  const chat = readNow(FILES.chat);
  assert.doesNotMatch(chat, /keyboard_chrome|onKeyboard|KeyboardChrome/);
  const panel = readNow(FILES.panel);
  assert.doesNotMatch(panel, /onKeyboard|:host\(\[keyboard\]\)/);
  assert.doesNotMatch(panel, /--safe-area-inset-bottom\s*:/, "the panel never sets the bottom inset");
}

// 3. Top inset once: only the toolbar drops it, and only when the container pads the top.
{
  const panel = readNow(FILES.panel);
  const overrides = [...panel.matchAll(/([^{}]*)\{([^{}]*--safe-area-inset-[a-z]+\s*:[^{}]*)\}/g)];
  assert.equal(overrides.length, 1, "exactly one inset override in panel.js");
  const [, selector, body] = overrides[0];
  assert.equal(selectorOf(selector), ":host([ha-pads-top]) ha-top-app-bar-fixed");
  assert.equal(body.trim(), "--safe-area-inset-top: 0px;");
  assert.match(panel, /this\.toggleAttribute\("ha-pads-top", padsTop\(container,/);
  assert.match(panel, /import\(`\.\/panel_safe_area\.js\$\{CACHE\}`\)/);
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

console.log("composer v1.6.6 ok");
