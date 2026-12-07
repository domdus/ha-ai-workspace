/**
 * Back navigation between chats and the header usage line (1.6.4b19 regression).
 * Bug: long chat -> other chat via the sidebar -> history.back() showed "New chat", the empty
 * text and the long chat's usage (216 turns) on an empty screen.
 * Run: node tests/test_chat_route.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createUsageBinding, routeAction } from "../custom_components/ai_workspace/www/chat_route.js";

// --- routeAction --------------------------------------------------------------------------------
assert.equal(routeAction({ view: "usage", sessionId: "" }, "a"), "usage");
assert.equal(routeAction({ view: "tasks", sessionId: "" }, "a"), "tasks");
assert.equal(routeAction({ view: "tasks", sessionId: "" }, "a", { tasksAllowed: false }), "new");
assert.equal(routeAction({ view: "chat", sessionId: "a" }, "a"), "none");
assert.equal(routeAction({ view: "chat", sessionId: "a" }, "a", { leavingPage: true }), "open");
assert.equal(routeAction({ view: "chat", sessionId: "a" }, "b"), "open");
assert.equal(routeAction({ view: "chat", sessionId: "" }, "b"), "new");
assert.equal(routeAction({ view: "chat", sessionId: "" }, ""), "none");
assert.equal(routeAction({ view: "chat", sessionId: "" }, "", { leavingPage: true }), "new");

// --- usage binding ------------------------------------------------------------------------------
{
  const usage = createUsageBinding();
  assert.equal(usage.ticket(""), null, "a new chat never asks for usage");
  assert.equal(usage.bind("a"), true);
  assert.equal(usage.bind("a"), false, "same chat: nothing to clear");
  const first = usage.ticket("a");
  const second = usage.ticket("a");
  assert.equal(usage.accepts(first, "a"), false, "an older answer for the same chat is dropped");
  assert.equal(usage.accepts(second, "a"), true);
  assert.equal(usage.ticket("b"), null, "only the chat the line is bound to");
  usage.bind("b");
  assert.equal(usage.accepts(second, "b"), false, "answer for chat a after switching to b");
  usage.bind("");
  assert.equal(usage.accepts(second, ""), false, "answer for chat a on a new chat");
  assert.equal(usage.owns("a", ""), false);
  usage.bind("a");
  assert.equal(usage.owns("a", "a"), true);
  assert.equal(usage.owns("b", "a"), false, "a background chat's turn does not paint the header");
}

// --- simulation: open long chat -> other chat via sidebar -> history.back() -----------------------
// A small model of chat.js: URL <-> session id, header (title, empty text, usage line), slow
// usage answers that arrive after the user moved on.
function makeView(server) {
  const history = { stack: ["/ai-workspace"], index: 0 };
  const pendingUsage = [];
  const usage = createUsageBinding();
  const view = { sessionId: "", title: "New chat", empty: true, messages: [], usageLine: null };
  const routeOf = (path) => {
    const match = /^\/ai-workspace\/([0-9a-f-]{8,})$/.exec(path);
    return { view: "chat", sessionId: match ? match[1] : "" };
  };
  const clearLine = () => {
    view.usageLine = null;
  };
  const bindUsage = (id) => {
    if (usage.bind(id)) clearLine();
  };
  const refreshUsage = () => {
    bindUsage(view.sessionId);
    const ticket = usage.ticket(view.sessionId);
    if (!ticket) return clearLine();
    pendingUsage.push(() => {
      if (!usage.accepts(ticket, view.sessionId)) return;
      const row = server[ticket.id];
      view.usageLine = row.turns ? `${row.turns} Turns` : null;
    });
  };
  const loadSession = (id, fromUrl = false) => {
    if (!id) {
      view.sessionId = "";
      bindUsage("");
      view.title = "New chat";
      view.empty = true;
      view.messages = [];
      if (!fromUrl) push("/ai-workspace");
      refreshUsage();
      return;
    }
    view.sessionId = id;
    bindUsage(id);
    if (!fromUrl) push(`/ai-workspace/${id}`);
    const row = server[id];
    view.title = row.title;
    view.messages = row.messages;
    view.empty = !row.messages.length;
    refreshUsage();
  };
  const applyRoute = () => {
    const action = routeAction(routeOf(history.stack[history.index]), view.sessionId);
    if (action === "none") return;
    loadSession(action === "open" ? routeOf(history.stack[history.index]).sessionId : "", true);
  };
  function push(path) {
    history.stack = history.stack.slice(0, history.index + 1);
    history.stack.push(path);
    history.index += 1;
  }
  return {
    view,
    open: (id) => loadSession(id),
    newChat: () => loadSession(""),
    back() {
      history.index = Math.max(0, history.index - 1);
      applyRoute(); // popstate
      applyRoute(); // HA's location-changed / panel route setter fire too
    },
    deliverUsage(order = "fifo") {
      const jobs = pendingUsage.splice(0);
      for (const job of order === "lifo" ? jobs.reverse() : jobs) job();
    },
    path: () => history.stack[history.index],
  };
}

const LONG = "aaaaaaaa-0000-0000-0000-000000000001";
const OTHER = "bbbbbbbb-0000-0000-0000-000000000002";
const server = {
  [LONG]: { title: "Long chat", messages: Array.from({ length: 432 }, (_, i) => i), turns: 216 },
  [OTHER]: { title: "Other chat", messages: [1, 2], turns: 1 },
};

{
  // Answers arrive in order.
  const ui = makeView(server);
  ui.open(LONG);
  ui.deliverUsage();
  assert.equal(ui.view.usageLine, "216 Turns");
  ui.open(OTHER);
  assert.equal(ui.view.usageLine, null, "switching clears the last chat's numbers at once");
  ui.deliverUsage();
  assert.equal(ui.view.usageLine, "1 Turns");
  ui.back();
  assert.equal(ui.path(), `/ai-workspace/${LONG}`);
  assert.equal(ui.view.sessionId, LONG, "back shows the previous chat");
  assert.equal(ui.view.title, "Long chat");
  assert.equal(ui.view.empty, false);
  assert.equal(ui.view.messages.length, 432);
  ui.deliverUsage();
  assert.equal(ui.view.usageLine, "216 Turns");
  // One more back: the real new chat has no usage line.
  ui.back();
  assert.equal(ui.view.sessionId, "");
  assert.equal(ui.view.title, "New chat");
  assert.equal(ui.view.usageLine, null, "a new chat never shows stale usage");
  ui.deliverUsage();
  assert.equal(ui.view.usageLine, null);
}

{
  // The long chat's usage answer is slow and lands after the user went on (the reported screen).
  const ui = makeView(server);
  ui.open(LONG);
  ui.open(OTHER);
  ui.newChat();
  ui.deliverUsage("lifo");
  assert.equal(ui.view.title, "New chat");
  assert.equal(ui.view.empty, true);
  assert.equal(ui.view.usageLine, null, "late answers for other chats are dropped");
  ui.back();
  assert.equal(ui.view.sessionId, OTHER);
  ui.back();
  assert.equal(ui.view.sessionId, LONG);
  assert.equal(ui.view.usageLine, null, "nothing shown until this chat's own answer");
  ui.deliverUsage("lifo");
  assert.equal(ui.view.usageLine, "216 Turns");
}

// --- chat.js uses it ------------------------------------------------------------------------------
const chatSrc = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.match(chatSrc, /await import\(`\.\/chat_route\.js\$\{CACHE\}`\)/);
const applyRoute = chatSrc.slice(chatSrc.indexOf("function applyRoute()"), chatSrc.indexOf("let streaming = false;"));
assert.match(applyRoute, /routeAction\(route, sessionId/);
// The "new chat" route goes through loadSession (resets title, agent, usage, routeGen) instead of a
// hand-made empty screen that kept the last chat's header.
assert.match(applyRoute, /openSession\(action === "open" \? route\.sessionId : "", true\)/);
assert.doesNotMatch(applyRoute, /showEmpty\(\)/);
const refresh = chatSrc.slice(chatSrc.indexOf("async function refreshChatUsage()"), chatSrc.indexOf("function metricCard("));
assert.match(refresh, /bindChatUsage\(sessionId\)/);
assert.match(refresh, /usageBinding\.ticket\(sessionId\)/);
assert.ok((refresh.match(/usageBinding\.accepts\(ticket, sessionId\)/g) || []).length >= 2, "checked before and after the body");
const load = chatSrc.slice(chatSrc.indexOf("async function loadSession("), chatSrc.indexOf("function prependOlder("));
assert.match(load, /sessionId = "";\n\s+bindChatUsage\(""\);/);
assert.match(load, /sessionId = id;\n\s+bindChatUsage\(id\);/);
const newChat = chatSrc.slice(chatSrc.indexOf("function startNewChat()"), chatSrc.indexOf("const historyEl"));
assert.match(newChat, /bindChatUsage\(""\)/);
assert.match(chatSrc, /applyTurnUsage\(data, chatId\)/);
assert.match(chatSrc, /if \(!usageBinding\.owns\(chatId, sessionId\)\) return;/);

console.log("test_chat_route: ok");
