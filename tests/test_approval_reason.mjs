/**
 * "Why approval:" on approval cards (agent-worker 0.7.9+ readonly_reason).
 * Run: node tests/test_approval_reason.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { REASON_PREVIEW, reasonView } from "../custom_components/ai_workspace/www/approval_review.js";
import { I18N } from "../custom_components/ai_workspace/www/i18n.js";

const REASON = "iptables -t nat -A … is not a listing option … [in: iptables -t nat -A PREROUTING -j DNAT]";

// Older workers: no field, nothing shown.
assert.equal(reasonView({}), null);
assert.equal(reasonView(null), null);
assert.equal(reasonView({ readonly_reason: "  " }), null);
assert.equal(reasonView({ readonly_reason: 42 }), null);

// The command it names goes apart (monospace on the card).
const view = reasonView({ readonly_reason: REASON });
assert.equal(view.text, "iptables -t nat -A … is not a listing option …");
assert.equal(view.command, "iptables -t nat -A PREROUTING -j DNAT");
assert.equal(view.cut, false);
assert.equal(view.preview, REASON);

const inside = reasonView({ readonly_reason: "qm stop 105 … (inside pct exec 105 --)" });
assert.equal(inside.command, "");
assert.equal(inside.text, "qm stop 105 … (inside pct exec 105 --)");

// Long reasons are cut, the full text stays for the expand button.
const long = reasonView({ readonly_reason: `${"x ".repeat(200)}[in: rm -rf /tmp/x]` });
assert.equal(long.cut, true);
assert.ok(long.preview.length <= REASON_PREVIEW);
assert.ok(long.preview.endsWith("…"));
assert.equal(long.command, "rm -rf /tmp/x");

// Label in every language.
for (const [lang, strings] of Object.entries(I18N)) {
  assert.ok(strings.approval_why, `approval_why in ${lang}`);
  assert.ok(strings.approval_reason_more, `approval_reason_more in ${lang}`);
}
assert.equal(I18N.de.approval_why, "Warum Freigabe:");

// The card draws it under the command/script in every card kind, only when present.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
const builder = chat.slice(chat.indexOf("function approvalCard(data)"), chat.indexOf("function syncApprovalsShown"));
assert.equal((builder.match(/const why = approvalReason\(data\);\s*if \(why\) body\.append\(why\);/g) || []).length, 3);
const reason = chat.slice(chat.indexOf("function approvalReason(data)"), chat.indexOf("function approvalCard(data)"));
assert.match(reason, /if \(!view\) return null;/);
assert.match(reason, /t\("approval_why"\)/);
assert.match(reason, /createElement\("code"\)/);
assert.match(reason, /textContent/);
assert.doesNotMatch(reason, /innerHTML/);

console.log("approval reason ok");
