/**
 * The chat header's usage line: what a chat cost, and for plan agents the plan limits instead.
 *
 * - Money always with 2 decimals, in the browser's locale.
 * - Tokens with units (k, M, B).
 * - A chat on a plan agent (Claude plan, ChatGPT plan, Cursor plan) shows "5h 34% · W 24%";
 *   the API-price estimate of plan turns stays on the Usage page, never in the header.
 * - A chat that mixed plan and API turns shows the plan limits plus only the API-billed amount
 *   (no label; the explanation lives in the amount's title / aria-label).
 * - The token figure is NEW tokens only (see newTokens): cache reads are left out, they are ~99% of
 *   a Claude agent's tokens (every tool step re-reads the context from cache, billed at ~10%).
 *   The line's title carries the breakdown (total, cache reads/writes, input, output, turns).
 * - The line never wraps: when it is too narrow, items drop by priority (turns, then tokens); plan
 *   limits and the cost stay, the CSS ellipsis is the last resort.
 */

// Drop priority: higher drops first; 0 never drops.
export const USAGE_DROP = Object.freeze({ turns: 2, tokens: 1, plan: 0, cost: 0 });

// Total tokens as the Usage page counts them (cache read/write included), same rule as the backend:
// a row whose prompt is at least its cache read + write already holds the cache in prompt (OpenAI).
export function countedTokens(u) {
  const prompt = Number(u?.prompt_tokens || 0);
  const completion = Number(u?.completion_tokens || 0);
  const read = Number(u?.cache_read_tokens || 0);
  const write = Number(u?.cache_write_tokens || 0);
  const stored = Number(u?.total_tokens || 0);
  if (prompt >= read + write) return stored || prompt + completion;
  return prompt + read + write + completion;
}

/**
 * New (non-cached) tokens = input not read from cache + cache writes + output, i.e. the total
 * minus cache reads. Uses the backend's new_tokens (summed per turn) when present.
 */
export function newTokens(u) {
  if (u?.new_tokens != null && Number.isFinite(Number(u.new_tokens))) return Math.max(0, Number(u.new_tokens));
  return Math.max(0, countedTokens(u) - Number(u?.cache_read_tokens || 0));
}

/**
 * The breakdown behind the header's token figure, one "label: value" per line.
 * labels: { new, total, cacheRead, cacheWrite, input, output, turns }.
 */
export function usageBreakdown(u, labels, locale) {
  const total = countedTokens(u);
  const read = Number(u?.cache_read_tokens || 0);
  const write = Number(u?.cache_write_tokens || 0);
  const output = Number(u?.completion_tokens || 0);
  const fresh = newTokens(u);
  const input = Math.max(0, fresh - write - output);
  const fmt = (n) => formatTokens(n, locale);
  const lines = [
    `${labels.new}: ${fmt(fresh)}`,
    `${labels.total}: ${fmt(total)}`,
    `${labels.cacheRead}: ${fmt(read)}`,
    `${labels.cacheWrite}: ${fmt(write)}`,
    `${labels.input}: ${fmt(input)}`,
    `${labels.output}: ${fmt(output)}`,
  ];
  if (u?.turns) lines.push(`${labels.turns}: ${Number(u.turns)}`);
  return lines;
}

/**
 * Hides the line's items (children with data-drop) until it fits on one line.
 * el: the line (white-space: nowrap; overflow: hidden). Visible items get the class "sep" except
 * the first one (CSS draws the " · " in front of them).
 */
export function fitUsageLine(el) {
  if (!el) return;
  const items = [...(el.children || [])].filter((node) => node?.dataset?.drop != null);
  const mark = () => {
    let first = true;
    for (const item of items) {
      if (item.hidden) continue;
      item.classList.toggle("sep", !first);
      first = false;
    }
  };
  for (const item of items) item.hidden = false;
  mark();
  const levels = [...new Set(items.map((item) => Number(item.dataset.drop) || 0))]
    .filter((level) => level > 0)
    .sort((a, b) => b - a);
  for (const level of levels) {
    if (!(el.scrollWidth > el.clientWidth + 0.5)) break;
    for (const item of items) if ((Number(item.dataset.drop) || 0) === level) item.hidden = true;
    mark();
  }
}

export function formatMoney(usd, locale) {
  const n = Number(usd);
  if (usd == null || !Number.isFinite(n)) return "";
  return new Intl.NumberFormat(locale || undefined, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(n);
}

export function formatTokens(count, locale) {
  const n = Math.max(0, Number(count) || 0);
  const fmt = (value, digits) =>
    new Intl.NumberFormat(locale || undefined, { maximumFractionDigits: digits }).format(value);
  if (n >= 1e9) return `${fmt(n / 1e9, 1)}B`;
  if (n >= 1e6) return `${fmt(n / 1e6, n >= 1e8 ? 0 : 1)}M`;
  if (n >= 1e3) return `${fmt(n / 1e3, n >= 1e4 ? 0 : 1)}k`;
  return String(Math.round(n));
}

export function isPlanItem(item) {
  return Boolean(item) && String(item.billing || "") === "plan";
}

/**
 * What the header's cost slot holds for a chat.
 * summary: the chat's usage summary (with by_agent rows), agents: the agent list (billing per id),
 * current: the chat's current agent item.
 * Returns { plan: bool, cost: number|null, missing: bool }: plan -> show plan limits; cost -> the
 * API-billed $ to show (null: none).
 */
export function headerCost(summary, agents, current) {
  const byId = new Map((agents || []).map((item) => [String(item?.id || ""), item]));
  const rows = Array.isArray(summary?.by_agent) ? summary.by_agent : null;
  const plan = isPlanItem(current);
  if (!rows) {
    // No breakdown: a plan chat shows no $, an API chat its whole cost.
    if (plan) return { plan: true, cost: null, missing: false };
    return { plan: false, cost: summary?.cost_usd ?? null, missing: Boolean(summary?.missing_cost) };
  }
  let cost = 0;
  let apiTurns = 0;
  let missing = false;
  let planTurns = 0;
  for (const row of rows) {
    const turns = Number(row?.turns || 0);
    if (isPlanItem(byId.get(String(row?.agent_id || "")))) {
      planTurns += turns;
      continue;
    }
    apiTurns += turns;
    cost += Number(row?.cost_usd || 0);
    if (row?.missing_cost) missing = true;
  }
  const showPlan = plan || planTurns > 0;
  if (!apiTurns) return { plan: showPlan, cost: showPlan ? null : 0, missing: false };
  return { plan: showPlan, cost, missing };
}

/**
 * The header line's items in display order, each { kind, text, title, drop }.
 * parts: { prefix, tokens, turns, cost, plan, planText, costHint }. With plan, the cost is
 * only the API-billed amount: no label, the explanation (costHint) goes into its title.
 */
export function usageLineItems(parts) {
  const out = [];
  const add = (kind, text, title = "") => {
    if (text) out.push({ kind, text, title, drop: USAGE_DROP[kind] ?? 0 });
  };
  const prefix = parts.prefix ? `${parts.prefix}:` : "";
  add("tokens", parts.tokens ? (prefix ? `${prefix} ${parts.tokens}` : parts.tokens) : prefix);
  if (parts.plan) {
    add("plan", parts.planText || " ");
    if (parts.cost) add("cost", parts.cost, parts.costHint ? `${parts.cost}: ${parts.costHint}` : "");
  } else {
    add("cost", parts.cost);
  }
  add("turns", parts.turns);
  return out;
}
