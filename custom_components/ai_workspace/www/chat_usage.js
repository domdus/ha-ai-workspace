/**
 * The chat header's usage line: what a chat cost, and for plan agents the plan limits instead.
 *
 * - Money always with 2 decimals, in the browser's locale.
 * - Tokens with units (k, M, B).
 * - A chat on a plan agent (Claude plan, ChatGPT plan, Cursor plan) shows "5h 34% · W 24%";
 *   the API-price estimate of plan turns stays on the Usage page, never in the header.
 * - A chat that mixed plan and API turns shows the plan limits plus only the API-billed cost.
 */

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
