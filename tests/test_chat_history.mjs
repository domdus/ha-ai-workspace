/**
 * Paged transcript helpers and scroll anchor.
 * Run: node tests/test_chat_history.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  HISTORY_PAGE_SIZE,
  adoptHistoryPage,
  anchorPrepend,
  createHistoryState,
  mergeHistoryTail,
  prependHistoryPage,
  sessionMessagesUrl,
} from "../custom_components/ai_workspace/www/chat_history.js";

const chatSrc = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");

assert.equal(HISTORY_PAGE_SIZE, 80);
assert.equal(
  sessionMessagesUrl("/api/ai_workspace", "abc", { before: 12 }),
  "/api/ai_workspace/sessions/abc?limit=80&before=12",
);

const state = createHistoryState();
adoptHistoryPage(state, {
  messages: [{ id: 3 }, { id: 4 }],
  messages_has_more: true,
  messages_before: 3,
});
assert.equal(state.messages.length, 2);
assert.equal(state.hasMore, true);
assert.equal(state.before, 3);

const added = prependHistoryPage(state, {
  messages: [{ id: 1 }, { id: 2 }],
  messages_has_more: true,
  messages_before: 1,
});
assert.deepEqual(added.map((m) => m.id), [1, 2]);
assert.equal(state.messages.length, 4);
assert.equal(state.before, 1);

mergeHistoryTail(state, {
  messages: [{ id: 4 }, { id: 5 }],
  messages_has_more: false,
});
assert.deepEqual(
  state.messages.map((m) => m.id),
  [1, 2, 3, 4, 5],
);
assert.equal(state.hasMore, false);

class El {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.className = "";
    this.parent = null;
    this._top = 0;
  }
  appendChild(c) {
    c.parent = this;
    this.children.push(c);
  }
  insertBefore(c, ref) {
    c.parent = this;
    const i = this.children.indexOf(ref);
    if (i < 0) this.children.unshift(c);
    else this.children.splice(i, 0, c);
  }
  querySelector(sel) {
    if (String(sel).includes("bubble")) return this.children.find((c) => c.className.includes("bubble")) || null;
    return null;
  }
  get offsetTop() {
    return this._top;
  }
}

const log = new El("motion");
const chat = { scrollTop: 100 };
const anchor = new El("motion");
anchor.className = "bubble";
anchor._top = 400;
log.appendChild(anchor);

await anchorPrepend(log, chat, () => {
  const older = new El("motion");
  older.className = "bubble";
  older._top = 0;
  log.insertBefore(older, anchor);
  anchor._top = 800;
});
assert.equal(chat.scrollTop, 500, "scroll adjusts when content is prepended above");

assert.match(chatSrc, /sessionMessagesUrl\(API, id\)/);
assert.match(chatSrc, /loadOlderHistory/);
assert.match(chatSrc, /syncContentVisibility/);

console.log("test_chat_history.mjs ok");