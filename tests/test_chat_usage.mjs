/**
 * Chat header usage line and the fallback status line.
 * Run: node tests/test_chat_usage.mjs
 */
import assert from "node:assert/strict";
import { formatMoney, formatTokens, headerCost } from "../custom_components/ai_workspace/www/chat_usage.js";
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
