/**
 * Pending approvals independent of the chat turn (pending_approvals.js): placement in this chat
 * or the global list, one card per approval, the "job on this host" option, the answer body.
 * Run: node tests/test_pending_approvals.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  allowOptions,
  answerBody,
  approvalKeys,
  dedupeApprovals,
  originLabel,
  pendingUrl,
  placeApprovals,
  sameApproval,
} from "../custom_components/ai_workspace/www/pending_approvals.js";
import { I18N } from "../custom_components/ai_workspace/www/i18n.js";

const t = (key, vars = {}) => String(I18N.en[key] ?? key).replace(/\{(\w+)\}/g, (_m, name) => String(vars[name] ?? ""));
const D = "a".repeat(64);
const polled = { id: "p1", kind: "pending", session_id: "s1", worker: { job_id: "j1", digest: D }, scopes: ["once", "job_host"] };
const elicited = { id: "e1", kind: "elicitation", session_id: "s1", review: { digest: D } };
const other = { id: "p2", kind: "pending", session_id: "s2", session_title: "Backup", worker: { job_id: "j2" } };
const global = { id: "p3", kind: "pending", session_id: "", worker: { job_id: "j3" } };

// keys: digest first, else job id
assert.deepEqual(approvalKeys(polled), [`d:${D}`]);
assert.deepEqual(approvalKeys(other), ["j:j2"]);
assert.equal(sameApproval(polled, elicited), true);
assert.equal(sameApproval(polled, other), false);

// dedupe with an elicitation card: one card, the elicitation wins whatever the order
assert.deepEqual(dedupeApprovals([polled, elicited]).map((c) => c.id), ["e1"]);
assert.deepEqual(dedupeApprovals([elicited, polled]).map((c) => c.id), ["e1"]);
assert.deepEqual(dedupeApprovals([polled, polled]).map((c) => c.id), ["p1"]);

// chat vs global placement
const placed = placeApprovals([polled, other, global, { ...other, id: "x", status: "accept" }], "s1");
assert.deepEqual(placed.here.map((c) => c.id), ["p1"]);
assert.deepEqual(placed.elsewhere.map((c) => c.id), ["p2", "p3"]);
assert.deepEqual(placeApprovals([polled], "").elsewhere.map((c) => c.id), ["p1"]);
assert.equal(originLabel(other, t), "Chat: Backup");
assert.equal(originLabel(global, t), t("approval_no_chat"));

// second allow option only when agent_approve offers job_host
assert.deepEqual(allowOptions(polled).map((o) => o.scope), ["", "job_host"]);
assert.deepEqual(allowOptions(other).map((o) => o.scope), [""]);
assert.deepEqual(answerBody("accept", {}, "job_host"), { action: "accept", content: {}, scope: "job_host" });
assert.deepEqual(answerBody("decline", {}, "job_host"), { action: "decline" });
assert.equal(pendingUrl("/api/ai_workspace", true), "/api/ai_workspace/pending_approvals?visible=1");
assert.ok(t("approval_allow_job_host").length > 5);

// chat.js wiring: badge, global list, poll, removal of answered cards
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
for (const needle of ["pending-open", "pending-elsewhere", "refreshPending", "startPendingPoll", 'status === "merged"', "answerBody("]) {
  assert.ok(chat.includes(needle), `chat.js has ${needle}`);
}

console.log("pending approvals ok");
