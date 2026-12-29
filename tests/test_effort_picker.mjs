/**
 * The chat's Effort picker: which levels it offers per agent and model, what the trigger says,
 * when it hides, and that chat.js keeps the choice per chat (create, PATCH, send, cache, swipe preview).
 * Run: node tests/test_effort_picker.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  EFFORT_LEVELS,
  EFFORT_STANDARD,
  clampEffort,
  effortFromPick,
  effortLevelText,
  effortLevels,
  effortShown,
  effortView,
  normalizeEffort,
} from "../custom_components/ai_workspace/www/effort.js";
import { I18N } from "../custom_components/ai_workspace/www/i18n.js";

const de = (key, params = {}) => String(I18N.de[key] ?? key).replace(/\{(\w+)\}/g, (_m, name) => params[name] ?? "");

// scale
assert.deepEqual(EFFORT_LEVELS, ["minimal", "low", "medium", "high", "xhigh", "max"]);
assert.equal(normalizeEffort("High"), "high");
assert.equal(normalizeEffort("fast"), "low", "old agent token");
assert.equal(normalizeEffort("high_fast"), "medium");
assert.equal(normalizeEffort("default"), "");
assert.equal(normalizeEffort("ultra"), "");
assert.equal(clampEffort("xhigh", ["low", "medium", "high", "max"]), "high", "tie: lower");
assert.equal(clampEffort("max", ["low", "medium", "high"]), "high");
assert.equal(clampEffort("minimal", ["low", "high"]), "low");
assert.equal(clampEffort("high", []), "");
assert.equal(effortFromPick(EFFORT_STANDARD), "");
assert.equal(effortFromPick("max"), "max");

// levels per model from the /models answer
const body = {
  default: "claude-opus-5-5",
  models: ["claude-opus-5-5", "claude-haiku-4-5", "claude-opus-4-6"],
  efforts: {
    "": ["low", "medium", "high", "xhigh", "max"],
    "claude-opus-5-5": ["low", "medium", "high", "xhigh", "max"],
    "claude-haiku-4-5": [],
    "claude-opus-4-6": ["low", "medium", "high", "max"],
  },
  effort_default: "medium",
};
assert.deepEqual(effortLevels(body, ""), ["low", "medium", "high", "xhigh", "max"], "agent's own model");
assert.deepEqual(effortLevels(body, "claude-opus-4-6"), ["low", "medium", "high", "max"]);
assert.deepEqual(effortLevels(body, "claude-haiku-4-5"), [], "model without effort");
assert.deepEqual(effortLevels(body, "unknown-model"), [], "unknown model: nothing");
assert.deepEqual(effortLevels(body, "claude-opus-5-5"), ["low", "medium", "high", "xhigh", "max"]);
assert.deepEqual(effortLevels({ default: "x", efforts: { "": ["high", "bogus", "low"] } }, "x"), ["low", "high"], "default model by name; known levels in order");
assert.deepEqual(effortLevels(null, ""), [], "older integration answer: hidden");
assert.deepEqual(effortLevels({ models: ["a"] }, ""), [], "no efforts field (older integration)");

// when it shows
assert.equal(effortShown({ enabled: true, levels: ["low"] }), true);
assert.equal(effortShown({ enabled: false, levels: ["low"] }), false, "option off");
assert.equal(effortShown({ enabled: true, assist: true, levels: ["low"] }), false, "Home Assistant's own agents");
assert.equal(effortShown({ enabled: true, levels: [] }), false, "engine or model without effort");

// trigger text and menu
assert.equal(effortLevelText("", de, "", ["low"]), "Standard");
assert.equal(effortLevelText("", de, "medium", ["low", "medium"]), "Standard (Mittel)", "Standard names the agent's own level");
assert.equal(effortLevelText("", de, "xhigh", ["low", "high", "max"]), "Standard (Hoch)", "agent level clamped for the model");
assert.equal(effortLevelText("max", de), "Maximal");

let view = effortView({ body, model: "", chat: "", t: de });
assert.equal(view.hidden, false);
assert.equal(view.text, "Standard (Mittel)");
assert.deepEqual(view.options.map((item) => item.value), [EFFORT_STANDARD, "low", "medium", "high", "xhigh", "max"]);
assert.equal(view.options[0].selected, true, "Standard picked");
assert.deepEqual(view.options.map((item) => item.text), ["Standard (Mittel)", "Niedrig", "Mittel", "Hoch", "Sehr hoch", "Maximal"]);

view = effortView({ body, model: "claude-opus-4-6", chat: "xhigh", t: de });
assert.equal(view.text, "Hoch", "a level the model lacks shows as the one the turn uses");
assert.equal(view.options.find((item) => item.selected).value, "high");

view = effortView({ body, model: "claude-haiku-4-5", chat: "max", t: de });
assert.equal(view.hidden, true, "hidden for a model without effort");
assert.deepEqual(view.options, []);
assert.equal(effortView({ body, enabled: false, t: de }).hidden, true);
assert.equal(effortView({ body, assist: true, t: de }).hidden, true);

// chat.js: the third picker next to agent and model, per-chat value everywhere a chat goes
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.equal((chat.match(/<ha-dropdown class="effort-menu" placement="top-start" hidden>/g) || []).length, 2, "both composers");
assert.match(chat, /class="model-menu"[\s\S]*?<\/ha-dropdown>\s*<ha-dropdown class="effort-menu"/, "right after the model picker");
assert.match(chat, /effort: effortSwitcher \? chatEffort : "",/, "new chat is created with the effort");
assert.match(chat, /effort: effortSwitcher \? chatEffort : undefined,/, "each turn sends it");
assert.match(chat, /saveChatChoice\(\{ effort: chatEffort \}\)/, "a pick is saved on the chat");
assert.match(chat, /setChatChoice\(session\.provider, session\.model, session\.effort\)/, "loaded from the server");
assert.match(chat, /setChatChoice\(cached\.provider, cached\.model, cached\.effort\)/, "and from the cache");
assert.match(chat, /setChatChoice\("", ""\);[\s\S]*titleEl\.textContent = t\("new_chat"\)/, "new chat: Standard");
assert.match(chat, /body\.effort_switcher !== false/, "option on unless switched off");
assert.match(chat, /setChatChoice\(id, "", chatEffort\)/, "agent switch keeps the chat's effort");
assert.match(chat, /effortHidden: effortNow\.hidden/, "swipe preview shows it too");
const cache = readFileSync(new URL("../custom_components/ai_workspace/www/chat_cache.js", import.meta.url), "utf8");
assert.match(cache, /effort: session\.effort \|\| ""/, "cached with the chat");

// every language names every level
for (const [lang, strings] of Object.entries(I18N)) {
  for (const key of ["effort", "effort_standard", "effort_standard_with", ...EFFORT_LEVELS.map((level) => `effort_${level}`)]) {
    assert.ok(String(strings[key] || "").trim(), `${lang}.${key}`);
  }
  assert.match(strings.effort_standard_with, /\{level\}/, `${lang}: Standard names the level`);
}

console.log("effort picker ok");
