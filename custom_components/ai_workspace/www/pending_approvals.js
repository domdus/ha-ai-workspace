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

// "Allow for this job" (scope job_host): its tooltip names the host when the card knows it.
export function grantHost(card) {
  return String(card?.worker?.host || card?.grant_host || "").trim();
}

export function grantHint(card, t) {
  const host = grantHost(card);
  return host ? t("approval_allow_job_host_hint", { host }) : t("approval_allow_job_host_hint_any");
}

// The answer content of an allow click: an elicitation card with a grant field (agent-worker
// 0.7.7) carries "allow for this job" as that field set to true.
export function grantContent(card, content, scope) {
  const out = { ...(content || {}) };
  if (scope === "job_host" && card?.grant_field) out[card.grant_field] = true;
  return out;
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
// The keys only stand for that one request (1.6.4b6): a job asks several times, and every new
// approval of it (new digest, or the same command asked again later) is shown. settled is a Map
// (key -> {at, requested}); a plain Set still works (then the keys count without a time).
export const ANSWERED = new Set(["accept", "decline"]);
// An answer whose request time is unknown on one side only hides its twin this long (ms).
export const ANSWER_GRACE_MS = 120000;

// When the worker asked for this approval (agent_jobs approval.requested_at), or "".
export function requestedOf(card) {
  return String(card?.worker?.requested_at || "").trim();
}

function remember(settled, key, meta) {
  if (typeof settled.set === "function") settled.set(key, meta);
  else settled.add(key);
}

export function rememberSettled(settled, card, now = Date.now()) {
  if (!settled || !card) return;
  if (card.id) remember(settled, `i:${card.id}`, { at: now, requested: "" });
  if (!ANSWERED.has(card.status)) return;
  const requested = requestedOf(card);
  approvalKeys(card).forEach((key) => remember(settled, key, { at: now, requested }));
}

// Whether an answer remembered under one of card's keys was the answer to this very request.
export function answeredBefore(meta, card, now = Date.now()) {
  if (!meta || typeof meta !== "object") return true;
  const asked = requestedOf(card);
  if (asked && meta.requested) return asked === meta.requested;
  return now - Number(meta.at || 0) < ANSWER_GRACE_MS;
}

// Whether a card from any path (elicitation event, live replay, session list, pending poll) may
// be built: not settled, not dismissed by the user, not a twin of an answered approval.
export function mayShow(card, settled, dismissed, now = Date.now()) {
  if (!card?.id || isSettled(card)) return false;
  if (dismissed?.has(card.id)) return false;
  if (settled?.has(`i:${card.id}`)) return false;
  return !approvalKeys(card).some((key) => {
    if (!settled?.has(key)) return false;
    return answeredBefore(typeof settled.get === "function" ? settled.get(key) : null, card, now);
  });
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

// --- a worker replaced its approval (1.6.5b2) ----------------------------------------------------
// The worker withdrew a job's approval and asked again with a changed command: the new card takes
// the old one's place, marked as changed, instead of one more card further down.

export function approvalJob(card) {
  return String(card?.worker?.job_id || card?.job_id || "").trim();
}

// Closed without an answer from the user, on the worker's or the call's side (an elicitation that
// was cancelled or ended with its tool call). Not "resolved": a polled card answered on another
// device closes that way too; Home Assistant names those replacements itself (card.replaces).
export const WITHDRAWN = new Set(["cancel", "ended"]);
export const REPLACE_WINDOW_MS = 120000;

// What an approval asked for: its digest, else its message (elicitation cards carry no digest).
export function approvalSig(card) {
  const digest = approvalKeys(card).find((key) => key.startsWith("d:"));
  if (digest) return digest;
  const message = String(card?.message || "").trim();
  return message ? `m:${message}` : "";
}

// Which shown card the new one replaces: an entry, or null.
// entries: [{ id, job, sig, closed, status, closedAt, busy }]. An open card is only replaced when
// Home Assistant says so (card.replaces). Otherwise: a card of the same job, closed as withdrawn a
// moment ago, that asked for something else (the same digest or message is the same approval
// handed over, not a change).
export function replacedEntry(card, entries, now = Date.now()) {
  if (!card?.id) return null;
  const list = [...(entries || [])].filter((entry) => entry && entry.id !== card.id && !entry.busy);
  if (card.replaces) {
    const named = list.find((entry) => entry.id === card.replaces);
    if (named) return named;
  }
  const job = approvalJob(card);
  const mine = approvalSig(card);
  if (!job || !mine) return null;
  return (
    list.find(
      (entry) =>
        entry.closed &&
        entry.job === job &&
        WITHDRAWN.has(String(entry.status || "")) &&
        now - Number(entry.closedAt || 0) < REPLACE_WINDOW_MS &&
        !!entry.sig &&
        entry.sig !== mine,
    ) || null
  );
}
