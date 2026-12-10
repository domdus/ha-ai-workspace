/**
 * A reply whose stream dropped (reply_recovery.js): only the server decides whether it is complete,
 * was cut off or never got stored. A hidden page decides nothing; failed fetches retry with backoff.
 * Run: node tests/test_reply_recovery.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  RETRY_LIMIT,
  cutNoteKey,
  pollSession,
  recoveryStep,
  recoveryVerdict,
  retryDelay,
} from "../custom_components/ai_workspace/www/reply_recovery.js";

const ok = (body) => ({ ok: true, status: 200, json: async () => body });
const user = { id: 1, role: "user", content: "How is the house?", events: [] };
const full = { id: 2, role: "assistant", content: "All lights are off and the doors are locked.", events: [] };
const cut = { ...full, content: "All lights", events: [{ type: "interrupted", reason: "restart" }] };

/** A page that starts hidden, a server that answers from a script, and a clock that only counts. */
function harness({ hidden = false, answers = [] } = {}) {
  const page = { hidden, slept: [], fetches: 0 };
  const queue = answers.slice();
  page.run = (extra = {}) =>
    pollSession({
      fetchSession: async () => {
        page.fetches += 1;
        const next = queue.length > 1 ? queue.shift() : queue[0];
        if (next instanceof Error) throw next;
        return next;
      },
      isVisible: () => !page.hidden,
      sleep: async (ms) => {
        page.slept.push(ms);
      },
      ...extra,
    });
  return page;
}

// Backoff: 1 s, 2 s, 4 s … capped at 15 s.
assert.deepEqual([1, 2, 3, 4, 5, 6].map(retryDelay), [1000, 2000, 4000, 8000, 15000, 15000]);

// The stream drops while the page is hidden (Android app in the background): nothing is decided,
// not even a fetch is made. Back on screen, the server has the full reply: no note at all.
{
  const page = harness({ hidden: true, answers: [ok({ pending: false, messages: [user, full] })] });
  const away = await page.run();
  assert.equal(away.kind, "hidden");
  assert.equal(recoveryStep(away), "wait", "hidden page: the bubble keeps waiting, no reply_cut/reply_lost");
  assert.equal(page.fetches, 0);
  page.hidden = false;
  const back = await page.run();
  assert.equal(back.kind, "session");
  assert.equal(recoveryStep(back), "complete");
  assert.equal(cutNoteKey(back.session.messages.at(-1).events), "", "a complete reply gets no red note");
}

// Back on screen while the reply still runs: it is followed until it is done, then complete.
{
  const page = harness({
    answers: [ok({ pending: true, messages: [user] }), ok({ pending: true, messages: [user] }), ok({ pending: false, messages: [user, full] })],
  });
  let follows = 0;
  let pendings = 0;
  const result = await page.run({ follow: async () => (follows += 1) > 0, onPending: () => (pendings += 1) });
  assert.equal(recoveryStep(result), "complete");
  assert.equal(follows, 2);
  assert.equal(pendings, 2);
}

// The server stored the reply with its interrupted marker: the note shows, with the stored cause.
{
  const page = harness({ answers: [ok({ pending: false, messages: [user, cut] })] });
  const result = await page.run();
  assert.equal(recoveryStep(result), "interrupted");
  assert.equal(cutNoteKey(result.session.messages.at(-1).events), "reply_cut");
}
assert.equal(cutNoteKey([{ type: "interrupted", reason: "restart" }]), "reply_cut", "only a real restart names it");
assert.equal(cutNoteKey([{ type: "interrupted", reason: "stopped" }]), "reply_cut_stopped");
assert.equal(cutNoteKey([{ type: "interrupted" }]), "reply_cut_unknown", "older rows stay neutral");
assert.equal(cutNoteKey([{ type: "tool", text: "Done" }]), "");
assert.equal(recoveryVerdict({ pending: false, messages: [user, { ...full, events: JSON.stringify(cut.events) }] }), "interrupted");

// Nothing stored after the message: lost, but only because the server says so.
assert.equal(recoveryVerdict({ pending: false, messages: [user] }), "lost");
assert.equal(recoveryVerdict({ pending: true, messages: [user] }), "pending");
assert.equal(recoveryStep({ kind: "stale" }), "wait");
assert.equal(recoveryStep({ kind: "gone" }), "drop");

// Right after a resume the network is not up yet: failed fetches and 5xx retry with backoff.
{
  const page = harness({
    answers: [new TypeError("Failed to fetch"), { ok: false, status: 502 }, null, ok({ pending: false, messages: [user, full] })],
  });
  const result = await page.run();
  assert.equal(recoveryStep(result), "complete", "transient failures do not end in reply_lost");
  assert.deepEqual(page.slept, [1000, 2000, 4000]);
}

// Home Assistant stays unreachable: a neutral "unconfirmed" state, never reply_lost.
{
  const page = harness({ answers: [new TypeError("Failed to fetch")] });
  const result = await page.run();
  assert.equal(result.kind, "gave_up");
  assert.equal(recoveryStep(result), "unconfirmed");
  assert.equal(page.fetches, RETRY_LIMIT + 1);
}

// The page goes away again during the backoff: stop and wait for it, decide nothing.
{
  const page = harness({ answers: [new TypeError("Failed to fetch")] });
  const result = await page.run({
    sleep: async () => {
      page.hidden = true;
    },
  });
  assert.equal(recoveryStep(result), "wait");
  assert.equal(page.fetches, 1);
}

// The chat wires it up: a dropped stream waits for the server instead of writing reply_cut/reply_lost
// itself, the page coming back asks again, and a note the chat added gives way to the stored reply.
{
  const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  const finallyAt = chat.indexOf("if (recover && sessionId === chatId) {");
  assert.ok(finallyAt > 0);
  const recoverBlock = chat.slice(finallyAt, chat.indexOf("} else {", finallyAt));
  assert.match(recoverBlock, /awaitRecovery\(chatId, assistant\)/);
  assert.doesNotMatch(recoverBlock, /reply_lost|reply_cut|markReplyCut/, "the dropped stream alone decides nothing");
  assert.match(chat, /listen\(window, "online", retryRecovery\)/);
  assert.match(chat, /retryRecovery\(\);\n  \}\);/, "focus (Android resume) asks again");
  assert.match(chat, /if \(sessionId && chatVisible\(\)\) watchPending\(sessionId\);/, "visibilitychange/pageshow ask again");
  assert.match(chat, /lastBubble\.classList\.contains\("reply-unconfirmed"\)\) return true/);
  assert.match(chat, /const cutKey = cutNoteKey\(events\);/);
}

console.log("reply recovery: ok");
