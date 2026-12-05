// Pending approvals of worker jobs, independent of the chat turn (pending_approvals.py).
// The page polls /api/ai_workspace/pending_approvals; this module decides where each card goes
// (this chat, or the global list behind the header badge) and keeps one card per approval.
// No DOM here, so tests run it in Node.

export const PENDING_POLL_MS = 12000;

// What makes two cards the same approval: the digest, else the job id (same rule as the server).
export function approvalKeys(card) {
  const worker = card?.worker || {};
  const review = card?.review || {};
  const digest = String(worker.digest || review.digest || "").toLowerCase();
  if (digest) return [`d:${digest}`];
  if (worker.job_id) return [`j:${worker.job_id}`];
  return [];
}

export function sameApproval(a, b) {
  const keys = new Set(approvalKeys(a));
  return approvalKeys(b).some((key) => keys.has(key));
}

// One card per approval: an elicitation (open tool call) wins over a polled job card.
export function dedupeApprovals(list) {
  const out = [];
  for (const card of list || []) {
    if (!card?.id) continue;
    const twin = out.findIndex((item) => item.id !== card.id && sameApproval(item, card));
    if (twin < 0) {
      if (!out.some((item) => item.id === card.id)) out.push(card);
      continue;
    }
    if (out[twin].kind === "pending" && card.kind !== "pending") out[twin] = card;
  }
  return out;
}

// Cards of the open chat go into it; all others into the global list.
export function placeApprovals(list, sessionId) {
  const here = [];
  const elsewhere = [];
  for (const card of dedupeApprovals(list)) {
    if (card.status && card.status !== "pending") continue;
    if (sessionId && card.session_id === sessionId) here.push(card);
    else elsewhere.push(card);
  }
  return { here, elsewhere };
}

// The allow buttons a card offers: once, and "for this job on this host" when agent_approve has it.
export function allowOptions(card) {
  const options = [{ action: "accept", scope: "" }];
  if (Array.isArray(card?.scopes) && card.scopes.includes("job_host")) options.push({ action: "accept", scope: "job_host" });
  return options;
}

export function answerBody(action, content, scope = "") {
  const body = action === "accept" ? { action, content: content || {} } : { action };
  if (action === "accept" && scope) body.scope = scope;
  return body;
}

// Where a card of the global list comes from: its chat's title, or "no chat".
export function originLabel(card, t) {
  if (!card?.session_id) return t("approval_no_chat");
  return t("approval_in_chat", { title: card.session_title || card.session_id });
}

export function pendingUrl(api, visible) {
  return `${api}/pending_approvals${visible ? "?visible=1" : ""}`;
}
