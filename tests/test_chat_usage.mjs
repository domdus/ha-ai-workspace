/**
 * Chat header usage line and the fallback status line.
 * Run: node tests/test_chat_usage.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  countedTokens,
  fitUsageLine,
  formatMoney,
  formatTokens,
  headerCost,
  newTokens,
  usageBreakdown,
  usageLineItems,
} from "../custom_components/ai_workspace/www/chat_usage.js";
import { fallbackNote, storedFallback } from "../custom_components/ai_workspace/www/fallback_note.js";

// (a) money: always 2 decimals, locale formatting.
assert.equal(formatMoney(2124.6773, "de-DE").replace(/\s/g, " "), "2.124,68 $");
assert.equal(formatMoney(2124.6773, "en-US"), "$2,124.68");
assert.equal(formatMoney(0.0012, "en-US"), "$0.00");
assert.equal(formatMoney(3, "en-US"), "$3.00");
assert.equal(formatMoney(null, "en-US"), "");

// (d) tokens with sensible units.
assert.equal(formatTokens(449_700_000, "en-US"), "450M");
assert.equal(formatTokens(12_300_000, "en-US"), "12.3M");
assert.equal(formatTokens(2_500_000_000, "en-US"), "2.5B");
assert.equal(formatTokens(15_400, "en-US"), "15k");
assert.equal(formatTokens(1_500, "de-DE"), "1,5k");
assert.equal(formatTokens(950, "en-US"), "950");

const claudePlan = { id: "a-claude", billing: "plan", plan_credential: "c1", provider: "claude" };
const openai = { id: "a-openai", billing: "api" };
const agents = [claudePlan, openai];

// (b) plan agent: plan limits, no $ (the API-price estimate stays on the Usage page).
const planOnly = { cost_usd: 2124.6773, turns: 146, by_agent: [{ agent_id: "a-claude", turns: 146, cost_usd: 2124.6773 }] };
assert.deepEqual(headerCost(planOnly, agents, claudePlan), { plan: true, cost: null, missing: false });
// Without a per-agent breakdown a plan chat still shows no $.
assert.deepEqual(headerCost({ cost_usd: 5, turns: 2 }, agents, claudePlan), { plan: true, cost: null, missing: false });

// API agent: its cost.
const apiOnly = { cost_usd: 1.5, turns: 3, by_agent: [{ agent_id: "a-openai", turns: 3, cost_usd: 1.5 }] };
assert.deepEqual(headerCost(apiOnly, agents, openai), { plan: false, cost: 1.5, missing: false });
assert.equal(formatMoney(headerCost(apiOnly, agents, openai).cost, "en-US"), "$1.50");

// (c) mixed chat: plan limits plus only the API-billed part.
const mixed = {
  cost_usd: 102.5,
  turns: 12,
  by_agent: [
    { agent_id: "a-claude", turns: 10, cost_usd: 100 },
    { agent_id: "a-openai", turns: 2, cost_usd: 2.5 },
  ],
};
assert.deepEqual(headerCost(mixed, agents, claudePlan), { plan: true, cost: 2.5, missing: false });
// Even when the chat now runs on the API agent, the plan turns are not priced in the header.
assert.deepEqual(headerCost(mixed, agents, openai), { plan: true, cost: 2.5, missing: false });

// Mixed chat line: plan limits plus just the amount, no "API-billed" label; the explanation is the title.
const hint = "API-billed cost of this chat; plan turns not included";
const mixedItems = usageLineItems({
  tokens: "1.2M Tokens",
  cached: "110M cached",
  turns: "154 turns",
  cost: "$14.49",
  plan: true,
  planText: "5h 0% · W 7%",
  costHint: hint,
});
// The header has no "cached" item any more (a stray one is ignored).
assert.deepEqual(mixedItems.map((item) => item.kind), ["tokens", "plan", "cost", "turns"]);
const mixedText = mixedItems.map((item) => item.text).join(" · ");
assert.equal(mixedText, "1.2M Tokens · 5h 0% · W 7% · $14.49 · 154 turns");
assert.equal(mixedItems.find((item) => item.kind === "cost").title, `$14.49: ${hint}`);
const i18nSrc = readFileSync(new URL("../custom_components/ai_workspace/www/i18n.js", import.meta.url), "utf8");
assert.ok(!i18nSrc.includes("chat_plan_api_cost"), "no API-billed label key left");
assert.ok(!/API-abgerechnet \{cost\}|API-billed \{cost\}/.test(i18nSrc));
assert.equal((i18nSrc.match(/chat_cost_api_hint:/g) || []).length, (i18nSrc.match(/chat_plan_label:/g) || []).length);
// API chat: no hint title on the cost.
assert.equal(usageLineItems({ tokens: "5k Tokens", cost: "$1.50" })[1].title, "");
// "Last turn" prefix rides on the tokens item.
assert.equal(usageLineItems({ prefix: "Last turn", tokens: "5k" })[0].text, "Last turn: 5k");

// New tokens = uncached input + cache writes + output (total minus cache reads).
// Claude style: cache reported apart from input; stored total without cache.
const claudeTurn = { prompt_tokens: 300, completion_tokens: 900, cache_read_tokens: 120_000, cache_write_tokens: 2_000, total_tokens: 1_200 };
assert.equal(countedTokens(claudeTurn), 123_200);
assert.equal(newTokens(claudeTurn), 3_200);
// OpenAI style: cache inside prompt.
const openaiTurn = { prompt_tokens: 10_000, completion_tokens: 500, cache_read_tokens: 8_000, cache_write_tokens: 0, total_tokens: 10_500 };
assert.equal(countedTokens(openaiTurn), 10_500);
assert.equal(newTokens(openaiTurn), 2_500);
// The backend's per-turn sum wins.
const chatSummary = {
  turns: 154,
  prompt_tokens: 40_000,
  completion_tokens: 260_000,
  cache_read_tokens: 31_800_000,
  cache_write_tokens: 100_000,
  total_tokens: 32_200_000,
  new_tokens: 400_000,
};
assert.equal(newTokens(chatSummary), 400_000);
assert.equal(formatTokens(newTokens({ new_tokens: 420_000 }), "en-US"), "420k");
assert.equal(formatTokens(400_000, "en-US"), "400k");
assert.equal(newTokens({ ...chatSummary, new_tokens: undefined }), 400_000);
const labels = { new: "New", total: "Total incl. cache reads", cacheRead: "Cache reads", cacheWrite: "Cache writes", input: "Input", output: "Output", turns: "turns" };
assert.deepEqual(usageBreakdown(chatSummary, labels, "en-US"), [
  "New: 400k",
  "Total incl. cache reads: 32.2M",
  "Cache reads: 31.8M",
  "Cache writes: 100k",
  "Input: 40k",
  "Output: 260k",
  "turns: 154",
]);
assert.deepEqual(usageBreakdown(claudeTurn, labels, "en-US").slice(0, 2), ["New: 3.2k", "Total incl. cache reads: 123k"]);
// Breakdown labels exist in all 15 languages.
for (const key of ["usage_new", "usage_total_cached", "usage_tip_new", "usage_tip_total", "usage_tip_cache_read", "usage_tip_cache_write", "usage_tip_input", "usage_tip_output"]) {
  assert.equal((i18nSrc.match(new RegExp(`\\b${key}:`, "g")) || []).length, 15, key);
}
const chatSrc = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.ok(!chatSrc.includes('t("usage_cached")'), "no cached item in the header");

// One line: items drop by priority (turns, then tokens); plan and cost stay.
class Item {
  constructor(kind, text, drop) {
    this.kind = kind;
    this.text = text;
    this.dataset = { drop: String(drop) };
    this.hidden = false;
    this.classes = new Set();
  }
  get classList() {
    return { toggle: (name, on) => (on ? this.classes.add(name) : this.classes.delete(name)) };
  }
}
class Line {
  constructor(items, width) {
    this.children = items;
    this.clientWidth = width;
  }
  // 1 char = 1px; " · " separators count 3.
  get scrollWidth() {
    return this.children.filter((c) => !c.hidden).reduce((sum, c) => sum + c.text.length + (c.classes.has("sep") ? 3 : 0), 0);
  }
}
const lineFor = (width) =>
  new Line(mixedItems.map((item) => new Item(item.kind, item.text, item.drop)), width);
const shown = (line) => line.children.filter((c) => !c.hidden).map((c) => c.kind);
const full = lineFor(1000);
fitUsageLine(full);
assert.deepEqual(shown(full), ["tokens", "plan", "cost", "turns"]);
assert.equal(full.scrollWidth, mixedText.length);
assert.ok(!full.children[0].classes.has("sep") && full.children[1].classes.has("sep"));
const fitSteps = [
  [mixedText.length - 1, ["tokens", "plan", "cost"]],
  [35, ["tokens", "plan", "cost"]],
  [33, ["plan", "cost"]],
  [5, ["plan", "cost"]],
];
for (const [width, kinds] of fitSteps) {
  const line = lineFor(width);
  fitUsageLine(line);
  assert.deepEqual(shown(line), kinds, `width ${width}`);
  // The first visible item draws no separator.
  assert.ok(!line.children.find((c) => !c.hidden).classes.has("sep"));
}
// Wider again: everything comes back.
const regrow = lineFor(20);
fitUsageLine(regrow);
regrow.clientWidth = 1000;
fitUsageLine(regrow);
assert.deepEqual(shown(regrow), ["tokens", "plan", "cost", "turns"]);

// CSS: the line never wraps.
const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
const rule = css.slice(css.indexOf("\n.chat-usage {"), css.indexOf("}", css.indexOf("\n.chat-usage {")));
for (const decl of ["white-space: nowrap", "overflow: hidden", "text-overflow: ellipsis"]) assert.ok(rule.includes(decl), decl);

// Fallback status line: one per turn, updated in place.
class El {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.attrs = {};
    this.className = "";
    this.textContent = "";
  }
  get classList() {
    return { contains: (name) => this.className.split(/\s+/).includes(name) };
  }
  get firstChild() {
    return this.children[0] || null;
  }
  setAttribute(key, value) {
    this.attrs[key] = value;
  }
  insertBefore(node, ref) {
    const at = ref ? this.children.indexOf(ref) : this.children.length;
    this.children.splice(at < 0 ? this.children.length : at, 0, node);
  }
}
const doc = { createElement: (tag) => new El(tag) };
const bubble = new El("div");
bubble.insertBefore(new El("div"), null);
const steps = [
  { phase: "switching", message: "Cursor nicht erreichbar." },
  { phase: "failed", message: "OpenAI konnte nicht übernehmen (API-Schlüssel ungültig)." },
  { phase: "paused", message: "Gerade kann kein Agent weitermachen." },
  { phase: "resumed", message: "Claude ist wieder verfügbar und macht weiter." },
];
for (const step of steps) fallbackNote(bubble, step, doc);
const notes = bubble.children.filter((child) => child.classList.contains("fallback-notice"));
assert.equal(notes.length, 1);
assert.equal(bubble.children[0], notes[0]);
assert.equal(notes[0].textContent, "Claude ist wieder verfügbar und macht weiter.");
assert.equal(notes[0].dataset.phase, "resumed");
assert.equal(fallbackNote(bubble, { message: "  " }, doc), null);
// After a reload the stored reply shows the same single line (its latest state).
assert.deepEqual(
  storedFallback([{ type: "tool" }, { type: "fallback", phase: "paused", message: "a" }, { type: "fallback", phase: "switch", message: "b" }]),
  { type: "fallback", phase: "switch", message: "b" },
);
assert.equal(storedFallback([{ type: "tool" }]), null);

console.log("chat usage + fallback line: ok");
