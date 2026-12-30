/**
 * Chat header: plan % replaces $ only for an agent whose resolved billing is "plan" and only with a
 * snapshot of its own engine from exactly its own credential.
 * Run: node tests/test_plan_header.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const src = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
const grab = (name) => {
  const start = src.indexOf(`  function ${name}(`);
  assert.ok(start >= 0, `${name} in chat.js`);
  const end = src.indexOf("\n  }\n", start);
  return src.slice(start, end + 4);
};
const planSnapForAgent = new Function(
  `${grab("planWindow")}\n${grab("planWindows")}\n${grab("planWindowLevel")}\n${grab("planLevel")}\n${grab("planHasPercent")}\n${grab("planSnapForAgent")}\nreturn planSnapForAgent;`,
)();

const quota = {
  claude: { session_percent: 12, week_percent: 16, credential: "cRUNTIME" },
  codex: { session_percent: 40, week_percent: 5, credential: "cCODEX" },
};

// Runtime agent whose Runtime reports a Claude subscription: its snapshot.
const runtimePlan = { provider: "claude", billing: "plan", billing_source: "runtime", plan_credential: "cRUNTIME" };
assert.equal(planSnapForAgent(runtimePlan, quota), quota.claude);

// Runtime agent on an API key (env), or the Runtime unreachable: $ (no snapshot).
assert.equal(planSnapForAgent({ provider: "claude", billing: "api_key", plan_credential: "" }, quota), null);
assert.equal(planSnapForAgent({ provider: "claude", billing: "unknown", plan_credential: "" }, quota), null);
// Older backends sent "runtime" unresolved: never plan % on that.
assert.equal(planSnapForAgent({ provider: "claude", billing: "runtime" }, quota), null);

// An agent with its own Plan token never shows the Runtime sign-in's numbers, and the other way round.
assert.equal(planSnapForAgent({ provider: "claude", billing: "plan", plan_credential: "cOWN" }, quota), null);
// Another engine's plan data is never used.
assert.equal(planSnapForAgent({ provider: "claude", billing: "plan", plan_credential: "cCODEX" }, quota), null);
assert.equal(planSnapForAgent({ provider: "cursor", billing: "plan", plan_credential: "cRUNTIME" }, quota), null);
// Snapshots stored before 1.6.1b16 carry no credential: not attributed to anyone.
assert.equal(
  planSnapForAgent(runtimePlan, { claude: { session_percent: 3, week_percent: 4 } }),
  null,
);
// A matching snapshot without percentages: nothing to show.
assert.equal(planSnapForAgent(runtimePlan, { claude: { status: "allowed", credential: "cRUNTIME" } }), null);

// A snapshot whose only window is 0 % without a reset time (no limit): nothing to show either.
assert.equal(
  planSnapForAgent(runtimePlan, { claude: { session_percent: 0, credential: "cRUNTIME" } }),
  null,
);

// The chip: every window its own color; a window that is no limit is left out.
class El {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.dataset = {};
    this.attrs = {};
    this.className = "";
    this.title = "";
    this._text = "";
  }
  appendChild(child) {
    this.children.push(child);
    return child;
  }
  setAttribute(name, value) {
    this.attrs[name] = String(value);
  }
  set textContent(value) {
    this._text = String(value);
    this.children = [];
  }
  get textContent() {
    return this._text + this.children.map((c) => c.textContent).join("");
  }
}
const STRINGS = {
  usage_plan_unknown: "—",
  usage_plan_session: "Session",
  usage_plan_week: "Week",
  usage_plan_opus_week: "Week (Opus)",
  usage_plan_sonnet_week: "Week (Sonnet)",
  usage_plan_reset: "resets",
  usage_plan_rolled_over: "reset",
  usage_plan_overage: "overage",
  chat_plan_session_short: "5h {percent}",
  chat_plan_week_short: "W {percent}",
  chat_plan_opus_week_short: "W Opus {percent}",
  chat_plan_sonnet_week_short: "W Sonnet {percent}",
};
const t = (key, vars = {}) => String(STRINGS[key] ?? key).replace(/\{(\w+)\}/g, (_m, k) => vars[k]);
const planChip = new Function(
  "document",
  "t",
  "planResetSmartLabel",
  "planResetDayLabel",
  `${grab("planWindow")}\n${grab("planWindows")}\n${grab("planWindowLevel")}\n${grab("planLevel")}\n${grab("planChip")}\nreturn planChip;`,
)({ createElement: (tag) => new El(tag) }, t, () => "18:00", () => "Mon");
const windows = (chip) => chip.children.filter((c) => c.className === "chat-plan-window");
const future = Math.floor(Date.now() / 1000) + 3600;

// The reported case: 5h 0 % with no reset time next to W 67 %. Only W shows, and only W is yellow.
let chip = planChip({ session_percent: 0, week_percent: 67, week_reset_at: future });
assert.equal(chip.textContent, "W 67%");
assert.deepEqual(windows(chip).map((w) => [w.dataset.window, w.dataset.level]), [["week", "mid"]]);

// A real but empty 5h window (0 % with a reset time) stays, green, next to a yellow week.
chip = planChip({ session_percent: 0, session_reset_at: future, week_percent: 67, week_reset_at: future });
assert.equal(chip.textContent, "5h 0% · W 67%");
assert.deepEqual(
  windows(chip).map((w) => w.dataset.level),
  ["ok", "mid"],
);
assert.match(chip.title, /^Session: 0% \(resets 18:00\)\nWeek: 67% \(resets Mon\)$/);
assert.equal(chip.attrs["aria-label"], "Session: 0% (resets 18:00). Week: 67% (resets Mon)");

// The Runtime says the plan has no session window: hidden even with an old stored value.
chip = planChip({ session_absent: true, session_percent: 12, session_reset_at: future, week_percent: 90, week_reset_at: future });
assert.equal(chip.textContent, "W 90%");
assert.equal(windows(chip)[0].dataset.level, "high");

// Model weeks: their own segments and colors.
chip = planChip({
  session_percent: 90, session_reset_at: future,
  week_percent: 10, week_reset_at: future,
  opus_week_percent: 61, opus_week_reset_at: future,
});
assert.equal(chip.textContent, "5h 90% · W 10% · W Opus 61%");
assert.deepEqual(windows(chip).map((w) => w.dataset.level), ["high", "ok", "mid"]);

// Codex-style snapshot without a session window.
chip = planChip({ session_absent: true, week_percent: 40, week_reset_at: future });
assert.equal(chip.textContent, "W 40%");

// The reported case: W 98 % is red, by its own percent, whatever Claude Code's status says.
for (const status of [undefined, "", "allowed", "allowed_warning", "rejected"]) {
  chip = planChip({ status, session_absent: true, week_percent: 98, week_reset_at: future });
  assert.equal(chip.textContent, "W 98%");
  assert.equal(windows(chip)[0].dataset.level, "high", `W 98% with status ${status}`);
}
// Thresholds: 59 green, 60 yellow, 84 yellow, 85 red ("allowed" never softens anything).
for (const [pct, level] of [[59, "ok"], [60, "mid"], [84, "mid"], [85, "high"]]) {
  chip = planChip({ status: "allowed", session_absent: true, week_percent: pct, week_reset_at: future });
  assert.equal(windows(chip)[0].dataset.level, level, `W ${pct}%`);
}
// Claude Code's warning only sharpens, and only the fullest window: 5h 40 % yellow, W 10 % stays green.
chip = planChip({
  status: "allowed_warning",
  session_percent: 40, session_reset_at: future,
  week_percent: 10, week_reset_at: future,
});
assert.deepEqual(windows(chip).map((w) => w.dataset.level), ["mid", "ok"]);
chip = planChip({ status: "rejected", session_percent: 70, session_reset_at: future, week_percent: 20, week_reset_at: future });
assert.deepEqual(windows(chip).map((w) => w.dataset.level), ["high", "ok"]);

// Reset time passed: the last value is stale (grey, "reset since" in the title), not a current 0 %
// and not a current color, until the next rate_limit_event.
const past = Math.floor(Date.now() / 1000) - 60;
chip = planChip({ status: "rejected", session_absent: true, week_percent: 98, week_reset_at: past });
assert.equal(chip.textContent, "W 98%");
assert.equal(windows(chip)[0].dataset.level, "stale");
assert.equal(chip.title, "Week: 98% (reset)");
// A stale window next to a current one: the current one keeps its own color.
chip = planChip({ session_percent: 90, session_reset_at: past, week_percent: 67, week_reset_at: future });
assert.deepEqual(windows(chip).map((w) => w.dataset.level), ["stale", "mid"]);

console.log("test_plan_header: ok");
