/**
 * Presence for push notifications (presence.js, 1.6.5b3): which chat this page shows, reported on
 * every change and as a heartbeat while visible; hidden once, then quiet.
 * Run: node tests/test_presence.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  PRESENCE_BEAT_MS,
  newClientId,
  presenceState,
  presenceBody,
  createPresence,
} from "../custom_components/ai_workspace/www/presence.js";

// A chat counts only while it is on screen: visible page, chat view (not Usage/Tasks), a chat open.
assert.deepEqual(presenceState({ sessionId: "abc", chatVisible: true }), { session_id: "abc", visible: true });
assert.deepEqual(presenceState({ sessionId: "abc", chatVisible: false }), { session_id: "abc", visible: false });
assert.deepEqual(presenceState({ sessionId: "abc", chatVisible: true, otherPage: true }), { session_id: "abc", visible: false });
assert.deepEqual(presenceState({ sessionId: "", chatVisible: true }), { session_id: "", visible: false });

const id = newClientId();
assert.match(id, /^p[0-9a-z]{16}$/);
assert.notEqual(newClientId(), id);
assert.deepEqual(presenceBody("p1", { session_id: "abc", visible: true }), { client: "p1", session_id: "abc", visible: true });

// Change -> report; same state -> quiet until the heartbeat is due; hidden -> once.
const p = createPresence("p1");
const shown = { session_id: "abc", visible: true };
assert.deepEqual(p.next(shown, 0), { client: "p1", session_id: "abc", visible: true });
assert.equal(p.next(shown, 1000), null);
assert.deepEqual(p.next(shown, PRESENCE_BEAT_MS), { client: "p1", session_id: "abc", visible: true });
assert.deepEqual(p.next({ session_id: "def", visible: true }, PRESENCE_BEAT_MS + 10), { client: "p1", session_id: "def", visible: true });
const hidden = { session_id: "def", visible: false };
assert.deepEqual(p.next(hidden, PRESENCE_BEAT_MS + 20), { client: "p1", session_id: "def", visible: false });
assert.equal(p.next(hidden, PRESENCE_BEAT_MS * 5), null);
// A failed request is tried again on the next check.
p.failed();
assert.deepEqual(p.next(hidden, PRESENCE_BEAT_MS * 5 + 1), { client: "p1", session_id: "def", visible: false });
// Leaving the page reports it hidden.
p.next(shown, PRESENCE_BEAT_MS * 6);
assert.deepEqual(p.leave(PRESENCE_BEAT_MS * 6 + 1), { client: "p1", session_id: "abc", visible: false });
// The heartbeat is well inside the server's 40 s presence TTL.
assert.ok(PRESENCE_BEAT_MS * 2 < 40000);

// chat.js reports to /presence and uses the same chat path for the deep link the push opens.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.ok(chat.includes("`${API}/presence`"));
assert.ok(chat.includes('listen(window, "pagehide", () => sendPresence(presence.leave()));'));
const push = readFileSync(new URL("../custom_components/ai_workspace/push_notify.py", import.meta.url), "utf8");
assert.ok(push.includes('PANEL_PATH = "/ai-workspace"'));

console.log("presence ok");
