/**
 * A worker job that asks for several approvals in a row: every one shows (pending_approvals.js, 1.6.4b6).
 * Job 115cc5e5... asked for ssh root@router twice (digest 0bfd20d4..., then 550851fc...); the
 * second one must show within one poll, and what was answered or dismissed applies to that one only.
 * Run: node tests/test_approval_rounds.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  ANSWER_GRACE_MS,
  PENDING_POLL_MS,
  answeredBefore,
  badgeCount,
  isSettled,
  mayShow,
  placeApprovals,
  rememberSettled,
  requestedOf,
} from "../custom_components/ai_workspace/www/pending_approvals.js";

const JOB = "115cc5e5b7f14cba";
const FIRST = "0bfd20d4".repeat(8);
const SECOND = "550851fc".repeat(8);
const card = (id, digest, requested, extra = {}) => ({
  id,
  kind: "pending",
  session_id: "s1",
  worker: { job_id: JOB, host: "router", user: "root", digest, requested_at: requested },
  ...extra,
});
const first = card("p1", FIRST, "2026-12-06T04:48:02.000+00:00");
const second = card("p2", SECOND, "2026-12-06T04:55:49.000+00:00");

// The page as chat.js runs it: a poll shows cards; answers and the X are remembered.
function page() {
  const cards = new Map();
  const settled = new Map();
  const dismissed = new Set();
  const poll = (list, sessionId = "s1", now = Date.now()) => {
    const { here, elsewhere } = placeApprovals(list, sessionId);
    const open = new Set([...here, ...elsewhere].map((item) => item.id));
    for (const [id, entry] of cards) {
      if (!entry.closed && !open.has(id)) {
        entry.closed = true;
        rememberSettled(settled, { ...entry.data, status: "resolved" }, now);
      }
    }
    for (const [list2, where] of [[here, "here"], [elsewhere, "elsewhere"]]) {
      for (const data of list2) {
        if (isSettled(data)) continue;
        if (!cards.has(data.id) && mayShow(data, settled, dismissed, now)) cards.set(data.id, { data, where, closed: false });
      }
    }
  };
  const answer = (id, status, now = Date.now()) => {
    const entry = cards.get(id);
    entry.closed = true;
    rememberSettled(settled, { ...entry.data, status }, now);
  };
  const open = () => [...cards.values()].filter((entry) => !entry.closed).map((entry) => entry.data.id);
  return { cards, settled, dismissed, poll, answer, open };
}

// 1. The reported case: first approval allowed, the same job asks again -> second card at once.
{
  const p = page();
  p.poll([first]);
  assert.deepEqual(p.open(), ["p1"]);
  p.answer("p1", "accept");
  p.poll([]); // the job works
  p.poll([second]);
  assert.deepEqual(p.open(), ["p2"], "second approval of the same job is shown");
  // In another chat it goes behind the header badge.
  const q = page();
  q.poll([first], "other");
  q.answer("p1", "accept");
  q.poll([second], "other");
  assert.equal(badgeCount([...q.cards.values()]), 1);
}

// 2. Same command asked again later (same digest, new request): a new approval, shown.
{
  const p = page();
  p.poll([first]);
  p.answer("p1", "accept");
  // Polled twin of the answered request (still listed a moment): hidden.
  assert.equal(mayShow(card("p1b", FIRST, first.worker.requested_at), p.settled, p.dismissed), false);
  const again = card("p3", FIRST, "2026-12-06T05:10:00.000+00:00");
  p.poll([again]);
  assert.deepEqual(p.open(), ["p3"]);
}

// 3. Job-only keys (no digest): an answer hides the twin briefly, never later approvals of the job.
{
  const settled = new Map();
  const noDigest = { id: "e1", kind: "worker", session_id: "s1", worker: { job_id: JOB }, status: "accept" };
  rememberSettled(settled, noDigest, 1000);
  const later = { id: "p9", kind: "pending", session_id: "s1", worker: { job_id: JOB } };
  assert.equal(mayShow(later, settled, new Set(), 1000 + 5000), false);
  assert.equal(mayShow(later, settled, new Set(), 1000 + ANSWER_GRACE_MS + 1), true);
}

// 4. An answered elicitation (no requested_at) and the polled card of a later request, same digest.
{
  const meta = { at: 0, requested: "" };
  assert.equal(answeredBefore(meta, first, 5000), true);
  assert.equal(answeredBefore(meta, first, ANSWER_GRACE_MS + 1), false);
  assert.equal(answeredBefore({ at: 0, requested: "a" }, card("x", FIRST, "b"), 0), false);
  assert.equal(answeredBefore({ at: 0, requested: "a" }, card("x", FIRST, "a"), 10 ** 12), true);
  assert.equal(requestedOf(second), "2026-12-06T04:55:49.000+00:00");
}

// 5. The X on the first (answered/stale) card applies to that card only.
{
  const p = page();
  p.poll([first]);
  p.answer("p1", "timeout");
  p.dismissed.add("p1");
  p.poll([second]);
  assert.deepEqual(p.open(), ["p2"]);
}

// 6. A card resolved by a poll in between comes back under its new id (server: <id>-1).
{
  const p = page();
  p.poll([second]);
  p.poll([]);
  assert.deepEqual(p.open(), []);
  p.poll([{ ...second, id: "p2-1" }]);
  assert.deepEqual(p.open(), ["p2-1"]);
}

// chat.js: one poll for every chat, never stopped by an answer or the end of a turn; resumes on
// focus/pageshow (Android app); the newest answer wins; settled state is a Map with times.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.ok(PENDING_POLL_MS <= 15000);
assert.ok(chat.includes("const settledApprovals = new Map();"));
assert.ok(chat.includes("seq !== pendingSeq"));
const start = chat.slice(chat.indexOf("function startPendingPoll()"), chat.indexOf("function startPendingPoll()") + 300);
assert.ok(start.includes("window.setInterval") && !start.includes("approvalCards"), "pending poll does not depend on open cards");
assert.ok(!/clearInterval\(pendingPoll\)/.test(chat.replace("if (pendingPoll) window.clearInterval(pendingPoll);", "")), "only teardown stops the pending poll");
assert.ok(/listen\(window, "focus", \(\) => \{\s*if \(!document\.hidden\) refreshPending\(\);/.test(chat));

console.log("approval rounds ok");
