/**
 * Answered approval cards do not come back, and the X always works (pending_approvals.js, 1.6.4b3).
 * Run: node tests/test_approval_dismiss.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  badgeCount,
  closeAction,
  dismissUrl,
  isSettled,
  mayShow,
  placeApprovals,
  rememberSettled,
} from "../custom_components/ai_workspace/www/pending_approvals.js";

const D = "c4".repeat(32);
const elicited = { id: "e1", kind: "worker", session_id: "s1", worker: { job_id: "c41845d8da254f90", digest: D, host: "proxmox" } };
const polled = { id: "p1", kind: "pending", session_id: "s1", worker: { job_id: "c41845d8da254f90", digest: D } };
const other = { id: "p2", kind: "pending", session_id: "s2", worker: { job_id: "j2" } };

// A tiny model of the page: every path (elicitation event, live replay, session list, poll)
// goes through show(); the X goes through x(). Same rules as chat.js.
function page() {
  const cards = new Map();
  const settled = new Set();
  const dismissed = new Set();
  const posted = [];
  const show = (data, where = "here") => {
    if (isSettled(data)) {
      rememberSettled(settled, data);
      const known = cards.get(data.id);
      if (known) known.closed = true;
      return;
    }
    const known = cards.get(data.id);
    if (!known && !mayShow(data, settled, dismissed)) return;
    if (known) return;
    for (const entry of cards.values()) if (!entry.closed && entry.data.keys === data.keys && data.keys) return;
    cards.set(data.id, { data, where, closed: false });
  };
  const x = (id) => {
    const entry = cards.get(id);
    if (closeAction(entry) === "remove") {
      cards.delete(id);
      dismissed.add(id);
      rememberSettled(settled, entry.data);
      posted.push(dismissUrl("/api/ai_workspace", id));
      return;
    }
    entry.parked = true;
    entry.where = "elsewhere";
  };
  const switchChat = () => {
    for (const [id, entry] of cards) if (entry.where !== "elsewhere") cards.delete(id);
  };
  return { cards, show, x, switchChat, posted, settled, dismissed };
}

// 1. answered card is not restored on chat switch (replay of open+answered, poll still lists the job)
{
  const p = page();
  p.show(elicited);
  p.show({ ...elicited, status: "accept" });
  assert.equal(p.cards.get("e1").closed, true);
  p.switchChat();
  p.show(elicited); // live replay of the old "approval" event
  p.show(polled); // agent_jobs still lists the job as waiting for a moment
  for (const card of placeApprovals([polled, { ...elicited, status: "accept" }], "s1").here) p.show(card);
  assert.equal(p.cards.size, 0, "no card after a chat switch for an answered approval");
}

// 2. X on an answered card removes it for good and tells the server
{
  const p = page();
  p.show(elicited);
  p.show({ ...elicited, status: "accept" });
  assert.equal(closeAction(p.cards.get("e1")), "remove");
  p.x("e1");
  assert.equal(p.cards.size, 0);
  assert.deepEqual(p.posted, ["/api/ai_workspace/approvals/e1/dismiss"]);
  p.show(elicited);
  assert.equal(p.cards.size, 0, "dismissed stays dismissed");
}

// 3. X on an unanswered card hides it here; the badge keeps it; nothing is answered or posted
{
  const p = page();
  p.show(elicited);
  p.show(other, "elsewhere");
  assert.equal(badgeCount([...p.cards.values()]), 1);
  assert.equal(closeAction(p.cards.get("e1")), "hide");
  p.x("e1");
  assert.equal(p.cards.get("e1").parked, true);
  assert.equal(p.cards.get("e1").closed, false);
  assert.equal(badgeCount([...p.cards.values()]), 2);
  assert.deepEqual(p.posted, []);
  p.switchChat();
  p.show(elicited);
  assert.equal(p.cards.size, 2, "still there, behind the badge, once");
}

// 4. no duplicates: the same approval from every path is one card
{
  const p = page();
  const a = { ...elicited, keys: D };
  p.show(a);
  p.show(a);
  p.show({ ...polled, keys: D });
  assert.equal(p.cards.size, 1);
}

// An elicitation that ended with its tool call hands over to the polled card (not "answered").
{
  const settled = new Set();
  rememberSettled(settled, { ...elicited, status: "ended" });
  assert.equal(mayShow(polled, settled, new Set()), true);
  assert.equal(mayShow(elicited, settled, new Set()), false);
  rememberSettled(settled, { ...elicited, status: "decline" });
  assert.equal(mayShow(polled, settled, new Set()), false);
}

// chat.js: the X is bound in approvalCard (every path builds through it), never disabled,
// does not decline, has an aria-label; CSS gives it a >= 32px hit area.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
const cardFn = chat.slice(chat.indexOf("function approvalCard("), chat.indexOf("function syncApprovalsShown("));
assert.ok(cardFn.includes('close.setAttribute("aria-label"'));
assert.ok(cardFn.includes("dismissApproval(entry)"));
assert.ok(!cardFn.includes('click("cancel")'), "X does not decline/cancel");
assert.ok(!/buttons: \[[^\]]*close/.test(cardFn), "X is not disabled with the answer buttons");
assert.ok(chat.includes("mayShow(data, settledApprovals, dismissedApprovals)"));
assert.ok(chat.includes("dismissUrl(API, id)"));
const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
const rule = css.slice(css.indexOf(".approval-dismiss {"), css.indexOf("}", css.indexOf(".approval-dismiss {")));
const px = (name) => Number((rule.match(new RegExp(`${name}:\\s*(\\d+)px`)) || [])[1] || 0);
assert.ok(px("min-width") >= 32 && px("min-height") >= 32, "X hit area >= 32px");

console.log("approval dismiss ok");
