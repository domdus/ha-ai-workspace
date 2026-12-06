/**
 * Approval panel on phones (1.6.4b5): the cards and the "pending approvals" heading keep the
 * chat column's inset, the panel never grows taller than the room above the composer, and each
 * card keeps its header and buttons in view while its body (script, command) scrolls inside.
 * Run: node tests/test_approval_layout.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const www = new URL("../custom_components/ai_workspace/www/", import.meta.url);
const read = (name) => readFileSync(new URL(name, www), "utf8");
const chat = read("chat.js");
const css = read("chat.css");
const haCss = read("chat-ha-composer.css");

function rule(source, selector) {
  const at = source.indexOf(`${selector} {`);
  assert.ok(at >= 0, `rule ${selector}`);
  return source.slice(at, source.indexOf("}", at) + 1);
}

// --- Markup: one scroll container for both lists, inside the composer -------------------------
const stack = chat.match(/<div class="approval-stack">([\s\S]*?)<\/div>\s*\$\{haUi/);
assert.ok(stack, "approval-stack wraps the lists, before the composer box");
assert.match(stack[1], /class="pending-elsewhere"/);
assert.match(stack[1], /class="approvals"/);

// --- Card: fixed top, scrolling body, fixed footer --------------------------------------------
const builder = chat.slice(chat.indexOf("function approvalCard(data)"), chat.indexOf("function syncApprovalsShown"));
assert.match(builder, /top\.className = "approval-top";/);
assert.match(builder, /body\.className = "approval-body";/);
assert.match(builder, /top\.append\(head, from\);/);
assert.match(builder, /top\.append\(what\);/, "the target host stays in the header");
assert.match(builder, /card\.append\(top, body\);/);
assert.match(builder, /card\.append\(status, actions\);/, "status and buttons come after the body");
assert.ok(builder.indexOf("card.append(top, body)") < builder.indexOf("card.append(status, actions)"));
// Nothing but top/body/status/actions is added to the card itself.
const cardAppends = builder.match(/\bcard\.append\(/g) || [];
assert.equal(cardAppends.length, 2, "card only gets top+body and status+actions");

// --- Height: stack capped to the room above the composer, scrolls by itself --------------------
const stackRule = rule(css, "\n.approval-stack");
assert.match(stackRule, /--ai-approvals-max: min\(60vh, calc\(100vh - [^)]*var\(--ai-keyboard-inset, 0px\)\)\);/);
assert.match(stackRule, /max-height: max\(12rem, var\(--ai-approvals-max\)\);/);
assert.match(stackRule, /overflow-y: auto;/);
assert.match(stackRule, /overscroll-behavior: contain;/);
assert.match(stackRule, /min-height: 0;/);
assert.match(stackRule, /width: min\(calc\(var\(--ai-chat-width\) \+ 2 \* var\(--ai-inline-pad\)\), 100%\);/);
assert.match(css, /@supports \(height: 100dvh\) \{\s*\.approval-stack \{\s*--ai-approvals-max: min\(60dvh, calc\(100dvh /);

// The lists themselves no longer have their own height or scroll (no nested 55vh + 55vh).
const lists = rule(css, "\n.approvals,\n.pending-elsewhere");
assert.doesNotMatch(lists, /max-height|overflow/);
assert.match(lists, /width: 100%;/);
assert.doesNotMatch(css, /max-height: 55vh/);

// A card is never taller than the stack: header and buttons of one card fit on screen together.
const card = rule(css, "\n.approval-card");
assert.match(card, /display: flex;/);
assert.match(card, /flex-direction: column;/);
assert.match(card, /max-height: max\(11rem, calc\(var\(--ai-approvals-max, 60vh\) - [^)]*\)\);/);
assert.match(rule(css, ".approval-top,\n.approval-card > .approval-status,\n.approval-card > .approval-actions"), /flex: none;/);
const body = rule(css, "\n.approval-body");
assert.match(body, /flex: 0 1 auto;/);
assert.match(body, /overflow-y: auto;/);
assert.match(body, /min-height: 3rem;/);

// The command / script blocks scroll inside with a moderate cap, also when expanded.
assert.match(rule(css, "\n.approval-command"), /max-height: min\(30vh, 16rem\);/);
assert.match(rule(css, "\n.approval-code.expanded"), /max-height: min\(45vh, 28rem\);/);

// --- Inset: HA theme (full-bleed composer) pads the stack like the message field --------------
assert.match(rule(haCss, ".composer-ha .approval-stack"), /padding-inline: var\(--ha-space-3, 12px\);/);
const mobile = haCss.slice(haCss.indexOf("@media (max-width: 870px)"));
const mobileStack = rule(mobile, ".composer-ha .approval-stack");
assert.match(mobileStack, /width: 100%;/);
assert.match(mobileStack, /padding-inline: max\(var\(--ha-space-3, 12px\), env\(safe-area-inset-left, 0px\), env\(safe-area-inset-right, 0px\)\);/);
// Same inset as the composer box below it.
assert.match(rule(mobile, ".composer-ha .composer-box"), /padding-inline: max\(var\(--ha-space-3, 12px\), env\(safe-area-inset-left, 0px\), env\(safe-area-inset-right, 0px\)\);/);
// Standard theme: the stack lives inside .composer, which carries the chat column's padding.
assert.match(rule(css, "\n.composer"), /padding: var\(--ha-space-4\) var\(--ai-inline-pad\) var\(--ha-space-2\);/);

// No hard-coded colours on the new containers: dark and light theme come from HA variables.
for (const sel of ["\n.approval-stack", "\n.approval-body"]) assert.doesNotMatch(rule(css, sel), /#[0-9a-f]{3,6}\b|rgb\(/i);

console.log("approval layout ok");
