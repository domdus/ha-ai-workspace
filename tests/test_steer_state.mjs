/**
 * Steering in the chat (steer_state.js): chips, delivered bubbles and the queue stay consistent
 * whatever order the server's answers and events arrive in, also after a reload.
 * Run: node tests/test_steer_state.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  applySteer,
  busyModeOf,
  canCancelSteer,
  cancelSteer,
  createSteerState,
  localSteer,
  markDelivered,
  settleLocalSteer,
  mergeQueuedSteers,
  restoreSteers,
  shouldSteer,
  steeredId,
} from "../custom_components/ai_workspace/www/steer_state.js";

// Steer only text, only while a reply runs, only in steer mode.
assert.equal(busyModeOf("steer"), "steer");
assert.equal(busyModeOf("interrupt"), "queue");
assert.equal(busyModeOf(undefined), "queue");
const base = { mode: "steer", streaming: true, chatId: "c1", text: "Also the hall", attachments: [] };
assert.equal(shouldSteer(base), true);
assert.equal(shouldSteer({ ...base, mode: "queue" }), false);
assert.equal(shouldSteer({ ...base, streaming: false }), false);
assert.equal(shouldSteer({ ...base, chatId: "" }), false);
assert.equal(shouldSteer({ ...base, text: "  " }), false);
assert.equal(shouldSteer({ ...base, attachments: [{ kind: "image" }] }), false, "attachments are queued");

// pending -> injected: one bubble, even when the event is replayed after a reload.
{
  const state = createSteerState();
  const queue = [];
  assert.equal(applySteer(state, queue, { id: "a", text: "Also the hall", state: "pending" }).kind, "pending");
  assert.equal(applySteer(state, queue, { id: "a", text: "Also the hall", state: "pending" }).kind, "none");
  assert.equal(state.pending.length, 1);
  const done = applySteer(state, queue, { id: "a", state: "injected" });
  assert.deepEqual(done, { kind: "injected", id: "a", text: "Also the hall", changed: true });
  assert.equal(state.pending.length, 0);
  assert.equal(applySteer(state, queue, { id: "a", text: "Also the hall", state: "injected" }).kind, "none");
  assert.equal(applySteer(state, queue, { id: "a", text: "Also the hall", state: "pending" }).kind, "none");
  assert.equal(queue.length, 0, "a delivered message never joins the queue");
}

// pending -> queued (the reply ended first): exactly one queued turn with its id.
{
  const state = createSteerState();
  const queue = [{ text: "older", attachments: [] }];
  applySteer(state, queue, { id: "b", text: "And the garage?", state: "pending" });
  const queued = applySteer(state, queue, { id: "b", state: "queued" });
  assert.equal(queued.kind, "queued");
  assert.deepEqual(queue[1], { text: "And the garage?", attachments: [], steerId: "b" });
  // The POST answer arriving after the event adds nothing.
  assert.equal(applySteer(state, queue, { id: "b", text: "And the garage?", state: "queued" }).kind, "none");
  assert.equal(queue.length, 2);
  assert.equal(state.pending.length, 0);
  // Removed on another device.
  applySteer(state, queue, { id: "b", state: "dropped" });
  assert.equal(queue.length, 1);
}

// Reload: GET /steer brings back waiting chips and queued messages once.
{
  const state = createSteerState();
  const queue = [];
  const items = [
    { id: "p", text: "waits", state: "pending" },
    { id: "f", text: "on its way", state: "forwarding" },
    { id: "q", text: "next", state: "queued" },
  ];
  assert.equal(restoreSteers(state, queue, items), 1);
  assert.deepEqual(state.pending.map((item) => item.id), ["p", "f"]);
  assert.deepEqual(queue.map((turn) => turn.steerId), ["q"]);
  assert.equal(restoreSteers(state, queue, items), 0, "a second load adds nothing");
  assert.equal(mergeQueuedSteers(queue, [{ id: "q", state: "queued", text: "next" }]), 0);
}

// Runtime (Claude SDK / Codex / Cursor): the stream's events come before this page's POST answer.
// The bug of 1.6.3b2: the local "sending" chip stayed with its X after the bubble was painted.
{
  const state = createSteerState();
  const queue = [];
  const local = localSteer(state, "local-1", "Use Celsius");
  assert.equal(canCancelSteer(local), false, "no X while on its way");
  // Handed over to the Runtime: the same chip, no second one, still no X.
  const fwd = applySteer(state, queue, { id: "r1", text: "Use Celsius", state: "forwarding" });
  assert.equal(fwd.changed, true);
  assert.equal(state.pending.length, 1);
  assert.equal(state.pending[0].id, "r1");
  assert.equal(canCancelSteer(state.pending[0]), false, "handed over: cannot be withdrawn");
  // Injected: chip gone at once, one bubble.
  const done = applySteer(state, queue, { id: "r1", state: "injected" });
  assert.equal(done.kind, "injected");
  assert.equal(done.changed, true);
  assert.equal(state.pending.length, 0, "pending -> injected removes the chip");
  // The POST answer afterwards: no bubble again, but the chips are rendered again.
  const late = settleLocalSteer(state, queue, local, { id: "r1", state: "injected" });
  assert.equal(late.kind, "none");
  assert.equal(late.changed, true);
  assert.equal(state.pending.length, 0);
  // A replayed "forwarding"/"pending" event never brings it back.
  assert.equal(applySteer(state, queue, { id: "r1", text: "Use Celsius", state: "forwarding" }).kind, "none");
  assert.equal(state.pending.length, 0);
}

// The POST answer first (stream slower): local chip -> injected, no chip left.
{
  const state = createSteerState();
  const queue = [];
  const local = localSteer(state, "local-2", "Use Celsius");
  const answer = settleLocalSteer(state, queue, local, { id: "r2", state: "injected" });
  assert.equal(answer.kind, "injected");
  assert.equal(state.pending.length, 0);
  assert.equal(applySteer(state, queue, { id: "r2", text: "Use Celsius", state: "forwarding" }).kind, "none");
  assert.equal(applySteer(state, queue, { id: "r2", state: "injected" }).kind, "none");
  assert.equal(state.pending.length, 0);
}

// Cloud: pending (X allowed) -> the turn ends first -> the chip becomes the normal queue item.
{
  const state = createSteerState();
  const queue = [];
  const local = localSteer(state, "local-3", "And the garage?");
  applySteer(state, queue, { id: "c1", text: "And the garage?", state: "pending" });
  assert.equal(state.pending.length, 1, "adopted, not doubled");
  assert.equal(canCancelSteer(state.pending[0]), true, "pending: X withdraws it");
  settleLocalSteer(state, queue, local, { id: "c1", state: "pending" });
  assert.equal(state.pending.length, 1);
  const queued = applySteer(state, queue, { id: "c1", state: "queued" });
  assert.equal(queued.kind, "queued");
  assert.equal(state.pending.length, 0, "pending -> queued: no steer chip");
  assert.deepEqual(queue, [{ text: "And the garage?", attachments: [], steerId: "c1" }]);
}

// Cancel only while pending.
{
  const state = createSteerState();
  const queue = [];
  applySteer(state, queue, { id: "p1", text: "a", state: "pending" });
  applySteer(state, queue, { id: "f1", text: "b", state: "forwarding" });
  const pending = state.pending.find((item) => item.id === "p1");
  const handed = state.pending.find((item) => item.id === "f1");
  assert.deepEqual(cancelSteer(state, pending), { forget: "p1" });
  // Race: the X of a handed-over message: nothing taken back, the chip just goes away.
  assert.deepEqual(cancelSteer(state, handed), { forget: "" });
  assert.equal(state.pending.length, 0);
  // Its delivery still paints the bubble; the withdrawn one never comes back.
  assert.equal(applySteer(state, queue, { id: "f1", state: "injected" }).kind, "injected");
  assert.equal(applySteer(state, queue, { id: "p1", text: "a", state: "pending" }).kind, "none");
  assert.equal(state.pending.length, 0);
  // A chip still on its way (sending) is not withdrawn on the server by the X.
  const local = localSteer(state, "local-9", "c");
  assert.deepEqual(cancelSteer(state, local), { forget: "" });
  assert.equal(local.dropped, true);
}

// Reload / chat switch: the server's list decides; a delivered message shows no chip.
{
  const state = createSteerState();
  const queue = [];
  // A stale replayed event, then the history with its stored bubble, then GET /steer.
  applySteer(state, queue, { id: "d1", text: "done already", state: "pending" });
  markDelivered(state, "d1");
  assert.equal(state.pending.length, 0);
  restoreSteers(state, queue, [{ id: "d1", text: "done already", state: "forwarding" }]);
  assert.equal(state.pending.length, 0, "a delivered item is never resurrected");
  // Not listed any more (delivered meanwhile): its chip goes away.
  const fresh = createSteerState();
  applySteer(fresh, queue, { id: "d2", text: "x", state: "pending" });
  restoreSteers(fresh, queue, []);
  assert.equal(fresh.pending.length, 0);
  // This page's own chip still on its way stays.
  localSteer(fresh, "local-5", "mine");
  restoreSteers(fresh, queue, [{ id: "w", text: "waits", state: "pending" }]);
  assert.deepEqual(fresh.pending.map((item) => item.id), ["w", "local-5"]);
}

// Stored steered messages are marked; others are not.
assert.equal(steeredId([{ type: "steer", id: "a1" }]), "a1");
assert.equal(steeredId([{ type: "image", src: "x" }]), "");
assert.equal(steeredId(undefined), "");

// The chat wires it in: steer while streaming, ids with queued sends, events on both streams.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.match(chat, /steer: shouldSteer\(\{ mode: busyMode, streaming, chatId: sessionId, text, attachments \}\)/);
assert.match(chat, /if \(route === "steer"\) steerTurn\(text\);\s*else queueTurn\(text, attachments\);/);
assert.match(chat, /steer_id: queuedTurn\?\.steerId \|\| undefined/);
assert.match(chat, /response\?\.status === 410/);
assert.equal((chat.match(/name === "steer"\) \{\s*onSteer\(data, (chatId|id)\);/g) || []).length, 2);
// Stop cancels waiting steer messages like the queue (and takes them back on the server).
assert.match(chat, /const steered = steerState\.pending\.splice\(0\)/);
// The chips are rendered again after every POST answer, and the X only for pending ones.
assert.match(chat, /settleLocalSteer\(steerState, nextTurns, local, answer\)/);
assert.match(chat, /remove: canCancelSteer\(item\) \? \(\) => dropSteer\(item\) : null/);
console.log("steer state ok");
