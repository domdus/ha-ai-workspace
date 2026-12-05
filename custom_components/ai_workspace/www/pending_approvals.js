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

// --- settled cards and the X (1.6.4b3) ---------------------------------------------------------
// An approval that was answered, expired or went away is settled: it is never built as a card
// again (chat switch, replay of a running reply, a poll that still lists the job as waiting).

export function isSettled(card) {
  return !!card?.status && card.status !== "pending";
}

// Remember a settled approval by id; one the user answered (allow/deny) also by its keys, so a
// twin (same digest, e.g. the polled card of a job that still lists it a moment) is not shown.
// An elicitation that closed with its tool call ("cancel"/"ended") hands over to the polled card.
export const ANSWERED = new Set(["accept", "decline"]);

export function rememberSettled(settled, card) {
  if (!settled || !card) return;
  if (card.id) settled.add(`i:${card.id}`);
  if (ANSWERED.has(card.status)) approvalKeys(card).forEach((key) => settled.add(key));
}

// Whether a card from any path (elicitation event, live replay, session list, pending poll) may
// be built: not settled, not dismissed by the user, not a twin of an answered approval.
export function mayShow(card, settled, dismissed) {
  if (!card?.id || isSettled(card)) return false;
  if (dismissed?.has(card.id)) return false;
  if (settled?.has(`i:${card.id}`)) return false;
  return !approvalKeys(card).some((key) => settled?.has(key));
}

// What the X does: an open card is only hidden here (it stays behind the badge, nothing is
// answered); an answered or stale card goes for good (and is remembered on the server).
export function closeAction(entry) {
  return entry?.closed || isSettled(entry?.data) ? "remove" : "hide";
}

// The badge counts open cards of other chats and the open cards hidden with the X.
export function badgeCount(entries) {
  let count = 0;
  for (const entry of entries || []) {
    if (!entry || entry.closed) continue;
    if (entry.where === "elsewhere" || entry.parked) count += 1;
  }
  return count;
}

export function dismissUrl(api, id) {
  return `${api}/approvals/${encodeURIComponent(id)}/dismiss`;
}
