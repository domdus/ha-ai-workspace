/**
 * 1.6.5b2: "Allow for this job" on agent-worker approval cards (polled job cards with scopes,
 * elicitation cards with the worker's optional grant field), and a withdrawn approval of a job
 * whose new card takes the old one's place with a "changed" marker.
 * Run: node tests/test_approval_replace.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  allowOptions,
  approvalJob,
  approvalSig,
  grantContent,
  grantHint,
  replacedEntry,
  REPLACE_WINDOW_MS,
} from "../custom_components/ai_workspace/www/pending_approvals.js";
import { I18N } from "../custom_components/ai_workspace/www/i18n.js";

const tr = (lang) => (key, vars = {}) =>
  String(I18N[lang][key] ?? key).replace(/\{(\w+)\}/g, (_m, name) => String(vars[name] ?? ""));
const de = tr("de");

// Elicitation card of agent-worker 0.7.7: approve + grant + note.
const elicited = {
  id: "e1",
  kind: "elicitation",
  approval_field: "approve",
  grant_field: "grant",
  scopes: ["once", "job_host"],
  job_id: "418ce7a074a147d0",
  grant_host: "proxmox",
};
assert.deepEqual(allowOptions(elicited).map((o) => o.scope), ["", "job_host"]);
assert.deepEqual(grantContent(elicited, { approve: true }, "job_host"), { approve: true, grant: true });
assert.deepEqual(grantContent(elicited, { approve: true }, ""), { approve: true });
assert.equal(de("approval_allow_job_host"), "Für diesen Job erlauben");
assert.equal(grantHint(elicited, de), "Weitere Befehle dieses Jobs auf proxmox ohne Rückfrage");
assert.equal(grantHint({ worker: { host: "router" } }, de), "Weitere Befehle dieses Jobs auf router ohne Rückfrage");
assert.equal(grantHint({}, de), "Weitere Befehle dieses Jobs auf diesem Host ohne Rückfrage");
assert.equal(de("approval_changed"), "geändert");

// Job of a card: polled/worker cards carry worker.job_id, elicitation cards job_id.
assert.equal(approvalJob({ worker: { job_id: "j1" } }), "j1");
assert.equal(approvalJob(elicited), "418ce7a074a147d0");
assert.equal(approvalJob({}), "");

const now = 1_000_000;
const withdrawn = { id: "e1", job: "j1", sig: "m:Agent job j1 wants to run: rm -rf /tmp/a", closed: true, status: "cancel", closedAt: now - 5000 };
const next = { id: "e9", kind: "elicitation", job_id: "j1", message: "Agent job j1 wants to run: rm -rf /tmp/b" };

// An elicitation of the same job withdrawn a moment ago, now asking something else: replaced in place.
assert.equal(replacedEntry(next, [withdrawn], now)?.id, "e1");
// Same message (handed over, not changed), answered by the user, "resolved" (maybe answered on
// another device), too long ago, other job, or still open without Home Assistant saying so: no.
assert.equal(replacedEntry(next, [{ ...withdrawn, sig: "m:Agent job j1 wants to run: rm -rf /tmp/b" }], now), null);
assert.equal(replacedEntry(next, [{ ...withdrawn, status: "accept" }], now), null);
assert.equal(replacedEntry(next, [{ ...withdrawn, status: "resolved" }], now), null);
assert.equal(replacedEntry(next, [{ ...withdrawn, closedAt: now - REPLACE_WINDOW_MS - 1 }], now), null);
assert.equal(replacedEntry(next, [{ ...withdrawn, job: "j2" }], now), null);
const open = { id: "p3", job: "j1", sig: "d:aa", closed: false, status: "" };
assert.equal(replacedEntry(next, [open], now), null);
// Home Assistant named the card it replaces (polled job cards): also an open one.
const polled = { id: "p9", worker: { job_id: "j1", digest: "bb" } };
assert.equal(replacedEntry({ ...polled, replaces: "p3" }, [open], now)?.id, "p3");
// A card being answered right now is never swapped away.
assert.equal(replacedEntry({ ...polled, replaces: "p3" }, [{ ...open, busy: true }], now), null);
assert.equal(approvalSig(polled), "d:bb");
assert.equal(approvalSig(next), "m:Agent job j1 wants to run: rm -rf /tmp/b");

// chat.js wiring
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
for (const needle of ["replacedEntry(", "withdrawnSlots", "approval-changed", "grantContent(", "grantHint(", "grant_field"]) {
  assert.ok(chat.includes(needle), `chat.js has ${needle}`);
}
const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
assert.ok(css.includes(".approval-changed"));

// Every language has the new texts.
for (const [lang, table] of Object.entries(I18N)) {
  for (const key of ["approval_allow_job_host_hint", "approval_allow_job_host_hint_any", "approval_changed", "approval_changed_hint"]) {
    assert.ok(table[key], `${lang}.${key}`);
  }
  assert.ok(table.approval_allow_job_host_hint.includes("{host}"), `${lang} hint names the host`);
}

console.log("approval replace ok");
