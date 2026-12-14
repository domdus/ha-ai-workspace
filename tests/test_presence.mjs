/**
 * Presence for push notifications (presence.js): whether this page is visible (any chat, any HA
 * panel) plus the chat on screen; reported on every change and as a heartbeat while visible.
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

// visible = the document is visible, whatever it shows; the chat id only while it is on screen.
assert.deepEqual(presenceState({ pageVisible: true, sessionId: "abc", chatVisible: true }), { session_id: "abc", visible: true });
assert.deepEqual(presenceState({ pageVisible: true, sessionId: "abc", chatVisible: false }), { session_id: "", visible: true });
assert.deepEqual(presenceState({ pageVisible: true, sessionId: "abc", chatVisible: true, otherPage: true }), { session_id: "", visible: true });
// Another HA panel (no chat UI mounted): still visible.
assert.deepEqual(presenceState({ pageVisible: true }), { session_id: "", visible: true });
// Hidden document: not visible, no chat.
assert.deepEqual(presenceState({ pageVisible: false, sessionId: "abc", chatVisible: true }), { session_id: "", visible: false });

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
// A visible page without a chat keeps its heartbeat too.
const page = { session_id: "", visible: true };
assert.deepEqual(p.next(page, PRESENCE_BEAT_MS * 5 + 2), { client: "p1", session_id: "", visible: true });
assert.equal(p.next(page, PRESENCE_BEAT_MS * 5 + 3), null);
assert.deepEqual(p.next(page, PRESENCE_BEAT_MS * 6 + 2), { client: "p1", session_id: "", visible: true });
// Leaving the page reports it hidden.
p.next(shown, PRESENCE_BEAT_MS * 7);
assert.deepEqual(p.leave(PRESENCE_BEAT_MS * 7 + 1), { client: "p1", session_id: "", visible: false });
// The heartbeat is well inside the server's 40 s presence TTL.
assert.ok(PRESENCE_BEAT_MS * 2 < 40000);

// chat.js reports to /presence and uses the same chat path for the deep link the push opens.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.ok(chat.includes("`${API}/presence`"));
assert.ok(chat.includes('window.addEventListener("pagehide", () => sendPagePresence(pagePresence.leave()));'));
// Page visibility, not chat visibility; the reporter outlives the panel UI (not in teardown).
assert.ok(chat.includes('pageVisible: document.visibilityState === "visible"'));
assert.ok(chat.includes("presenceViews.delete(presenceView);"));
assert.ok(!/teardown\.push\(\(\) => \{\s*window\.clearInterval\(presenceTimer\)/.test(chat));
const push = readFileSync(new URL("../custom_components/ai_workspace/push_notify.py", import.meta.url), "utf8");
assert.ok(push.includes('PANEL_PATH = "/ai-workspace"'));

console.log("presence ok");
