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
  createSteerState,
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
  assert.deepEqual(done, { kind: "injected", id: "a", text: "Also the hall" });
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

// Stored steered messages are marked; others are not.
assert.equal(steeredId([{ type: "steer", id: "a1" }]), "a1");
assert.equal(steeredId([{ type: "image", src: "x" }]), "");
assert.equal(steeredId(undefined), "");

// The chat wires it in: steer while streaming, ids with queued sends, events on both streams.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.match(chat, /shouldSteer\(\{ mode: busyMode, streaming, chatId: sessionId, text, attachments \}\)\) steerTurn\(text\);\s*else queueTurn\(text, attachments\);/);
assert.match(chat, /steer_id: queuedTurn\?\.steerId \|\| undefined/);
assert.match(chat, /response\?\.status === 410/);
assert.equal((chat.match(/name === "steer"\) \{\s*onSteer\(data, (chatId|id)\);/g) || []).length, 2);
// Stop cancels waiting steer messages like the queue (and takes them back on the server).
assert.match(chat, /const steered = steerState\.pending\.splice\(0\);/);
console.log("steer state ok");
