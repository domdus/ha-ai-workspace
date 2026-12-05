/**
 * Strict FIFO queue, drain after a missed done event, version check, queue persistence (queue_order.js).
 * Run: node tests/test_queue_order.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  routeSend,
  nextToDrain,
  shouldDrain,
  markFailed,
  clearFailed,
  frontendVersion,
  versionMismatch,
  reloadBlocked,
  bustedUrl,
  memoryBackend,
  createQueueStore,
  mergeRestored,
} from "../custom_components/ai_workspace/www/queue_order.js";
import { createChatQueues, drainQueue } from "../custom_components/ai_workspace/www/chat_drafts.js";

let passed = 0;
async function test(name, fn) {
  await fn();
  passed += 1;
  console.log(`ok - ${name}`);
}

/** A tiny model of the open chat: submit() routes like chat.js, flush() drains the head. */
function chatModel() {
  const queue = [];
  const sent = [];
  const state = { streaming: false, sending: false, serverPending: false };
  const flush = () => {
    if (!shouldDrain({ streaming: state.streaming, sending: state.sending, queue, serverPending: state.serverPending })) return;
    const turn = queue.shift();
    sent.push(turn.text);
    state.streaming = true;
    state.serverPending = true;
  };
  const submit = (text, { steer = false } = {}) => {
    const route = routeSend({ busy: state.streaming, queueLength: queue.length, steer: steer && state.streaming });
    if (route === "steer") return "steer";
    if (route === "queue") {
      queue.push({ text, attachments: [{ kind: "image", name: `${text}.png`, data: "AA==" }] });
      if (!state.streaming) flush();
      return "queue";
    }
    sent.push(text);
    state.streaming = true;
    state.serverPending = true;
    return "send";
  };
  const finish = ({ sawDone = true } = {}) => {
    state.serverPending = false;
    if (sawDone) {
      state.streaming = false;
      flush();
    }
  };
  return { queue, sent, state, flush, submit, finish };
}

await test("routeSend: idle and empty queue sends, a waiting queue is never overtaken", () => {
  assert.equal(routeSend({ busy: false, queueLength: 0 }), "send");
  assert.equal(routeSend({ busy: false, queueLength: 2 }), "queue");
  assert.equal(routeSend({ busy: true, queueLength: 0 }), "queue");
  assert.equal(routeSend({ busy: false, queueLength: 0, sending: true }), "queue");
  // Steering only while a turn runs; after the turn the queue drains first.
  assert.equal(routeSend({ busy: true, queueLength: 2, steer: true }), "steer");
  assert.equal(routeSend({ busy: false, queueLength: 2, steer: true }), "queue");
});

await test("FIFO: a new message while the queue is non-empty goes last, items drain #1, #2, #3", () => {
  const chat = chatModel();
  chat.submit("reply");
  chat.submit("one");
  chat.submit("two");
  // The turn ended but nothing drained yet (the stalled case): the new prompt must not overtake.
  chat.state.streaming = true;
  chat.state.serverPending = true;
  assert.equal(chat.submit("three"), "queue");
  assert.deepEqual(chat.queue.map((item) => item.text), ["one", "two", "three"]);
  chat.finish();
  chat.finish();
  chat.finish();
  assert.deepEqual(chat.sent, ["reply", "one", "two", "three"]);
});

await test("FIFO: idle chat with waiting items sends the head, the new message queues behind", () => {
  const chat = chatModel();
  chat.queue.push({ text: "one", attachments: [] }, { text: "two", attachments: [] });
  assert.equal(chat.submit("three"), "queue");
  assert.deepEqual(chat.sent, ["one"]);
  assert.deepEqual(chat.queue.map((item) => item.text), ["two", "three"]);
});

await test("a failed item keeps its place and stops the queue until retried", () => {
  const queue = [{ text: "two" }, { text: "three" }];
  const one = { text: "one" };
  markFailed(queue, one, "Runtime not reachable");
  assert.deepEqual(queue.map((item) => item.text), ["one", "two", "three"]);
  assert.equal(queue[0].failed, true);
  assert.equal(queue[0].error, "Runtime not reachable");
  assert.equal(nextToDrain(queue), null);
  assert.equal(shouldDrain({ queue }), false);
  // A new message while #1 failed still goes to the end.
  assert.equal(routeSend({ busy: false, queueLength: queue.length }), "queue");
  clearFailed(queue[0]);
  assert.equal(nextToDrain(queue).text, "one");
});

await test("background drain: a failed send is marked and later items do not jump ahead", async () => {
  const queues = createChatQueues();
  queues.of("c").push({ text: "one" }, { text: "two" });
  const sent = [];
  let fail = true;
  const deps = {
    isActive: () => false,
    status: async () => "idle",
    send: async (_id, turn) => {
      if (fail) return "error";
      sent.push(turn.text);
      return "ok";
    },
    wait: async () => {},
  };
  assert.equal(await drainQueue("c", queues, deps), "error");
  assert.deepEqual(queues.of("c").map((item) => item.text), ["one", "two"]);
  assert.equal(queues.of("c")[0].failed, true);
  fail = false;
  // Still failed: nothing goes, in particular not #2.
  assert.equal(await drainQueue("c", queues, deps), "error");
  assert.deepEqual(sent, []);
  clearFailed(queues.of("c")[0]);
  assert.equal(await drainQueue("c", queues, deps), "empty");
  assert.deepEqual(sent, ["one", "two"]);
});

await test("drain after a missed done event: the server's idle state drains once, no duplicate", () => {
  const chat = chatModel();
  chat.submit("reply");
  chat.submit("one");
  chat.submit("two");
  // The stream ended on the server, but the page never saw done: still "streaming" locally.
  chat.finish({ sawDone: false });
  assert.deepEqual(chat.sent, ["reply"]);
  // Reconcile (timer / visibilitychange / reconnect) asks the server: idle -> drain.
  chat.flush();
  chat.flush();
  chat.flush();
  assert.deepEqual(chat.sent, ["reply", "one"], "repeated reconcile triggers send only once");
  assert.deepEqual(chat.queue.map((item) => item.text), ["two"]);
  // Server busy (or unknown) while streaming: no drain.
  assert.equal(shouldDrain({ streaming: true, queue: chat.queue, serverPending: true }), false);
  assert.equal(shouldDrain({ streaming: true, queue: chat.queue, serverPending: null }), false);
  assert.equal(shouldDrain({ sending: true, queue: chat.queue, serverPending: false }), false);
});

await test("version check: mismatch banner only when both versions are known and differ", () => {
  assert.equal(frontendVersion("?v=1.6.3b7"), "1.6.3b7");
  assert.equal(frontendVersion(""), "");
  assert.equal(versionMismatch("1.6.3b7", "1.6.3b9"), true);
  assert.equal(versionMismatch("1.6.3b9", "1.6.3b9"), false);
  assert.equal(versionMismatch("", "1.6.3b9"), false);
  assert.equal(versionMismatch("1.6.3b9", undefined), false);
  assert.equal(reloadBlocked({ streaming: true }), true);
  assert.equal(reloadBlocked({ typing: true }), true);
  assert.equal(reloadBlocked({}), false);
  const url = new URL(bustedUrl("https://ha.local/ai-workspace/chat/abc?x=1", "1.6.3b9", 42));
  assert.equal(url.searchParams.get("x"), "1");
  assert.equal(url.searchParams.get("aiw_v"), "1.6.3b9-42");
});

await test("version banner is wired: /ui reports the version, chat.js shows a reload bar in 15 languages", () => {
  const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  assert.match(chat, /checkVersion\(body\.version\)/);
  assert.match(chat, /version-banner/);
  assert.doesNotMatch(chat, /location\.reload\(\)/);
  const http = readFileSync(new URL("../custom_components/ai_workspace/http.py", import.meta.url), "utf8");
  assert.match(http, /"version": VERSION/);
  const i18n = readFileSync(new URL("../custom_components/ai_workspace/www/i18n.js", import.meta.url), "utf8");
  for (const key of ["new_version", "new_version_reload", "queued_failed", "queued_retry"]) {
    assert.equal(i18n.match(new RegExp(`\\b${key}:`, "g"))?.length, 15, key);
  }
  assert.match(i18n, /new_version: "Neue Version von AI Workspace"/);
});

await test("queued items with attachments persist across a reload, in order, without duplicates", async () => {
  const backend = memoryBackend();
  const before = createQueueStore({ ...backend, memory: false }, "q:user");
  const items = [
    { text: "one", attachments: [{ kind: "image", name: "a.png", mime: "image/png", data: "AAAA" }] },
    { text: "two", attachments: [{ kind: "image", name: "b.png", mime: "image/png", data: "BBBB" }], failed: true, error: "x" },
  ];
  assert.equal(await before.save("chat1", items), true);
  assert.equal(before.unsaved(), false);
  // Page reloaded: a new store on the same backend.
  const after = createQueueStore({ ...backend, memory: false }, "q:user");
  const stored = await after.load("chat1");
  assert.deepEqual(stored.map((item) => item.text), ["one", "two"]);
  assert.equal(stored[0].attachments[0].data, "AAAA");
  assert.equal(stored[1].failed, true);
  const queue = [{ text: "two", attachments: items[1].attachments, failed: true, error: "x" }, { text: "new", attachments: [] }];
  assert.equal(mergeRestored(queue, stored), 1);
  assert.deepEqual(queue.map((item) => item.text), ["one", "two", "new"]);
  assert.deepEqual(await after.load("other"), []);
  await after.clear("chat1");
  assert.deepEqual(await after.load("chat1"), []);
});

await test("an attachment that cannot be stored makes the page warn before reload/close", async () => {
  const broken = { get: async () => undefined, set: async () => { throw new Error("QuotaExceededError"); }, delete: async () => {} };
  const store = createQueueStore(broken, "q");
  assert.equal(await store.save("c", [{ text: "big", attachments: [{ kind: "image", data: "X" }] }]), false);
  assert.equal(store.unsaved(), true);
  // No durable backend at all (no IndexedDB): items waiting are unsaved too.
  const memory = createQueueStore(null, "q");
  await memory.save("c", [{ text: "a", attachments: [] }]);
  assert.equal(memory.unsaved(), true);
  await memory.save("c", []);
  assert.equal(memory.unsaved(), false);
  const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  assert.match(chat, /listen\(window, "beforeunload", warnUnsaved\)/);
});

console.log(`${passed} passed`);
