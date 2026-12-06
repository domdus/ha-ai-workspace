/**
 * "Continue in a new chat" (1.6.4b8): the hint under a reply, the dialog's state and request body,
 * the ⋯ menu of the user's own message, and the links between the two chats.
 * Run: node tests/test_new_chat.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  NEW_CHAT,
  SOURCE_CHAT,
  isNewChatEvent,
  suggestionOf,
  continuedOf,
  sourceOf,
  hintView,
  titleFromText,
  dialogState,
  canStart,
  continueBody,
  withStatus,
  hintSignature,
  menuOnTap,
  BRIEF_MAX,
} from "../custom_components/ai_workspace/www/new_chat.js";
import { chatSignature } from "../custom_components/ai_workspace/www/chat_cache.js";
import { I18N } from "../custom_components/ai_workspace/www/i18n.js";

const open = { type: NEW_CHAT, id: "s1", title: "Netzwerk-Audit", brief: "Alle Geräte prüfen.", status: "open" };
const tool = { type: "tool", name: "read_chat", text: "read_chat" };

// Events: never tool chips; found in a stored reply.
assert.ok(isNewChatEvent(open) && isNewChatEvent({ type: SOURCE_CHAT, id: "a" }) && !isNewChatEvent(tool));
assert.equal(suggestionOf([tool, open]), open);
assert.equal(suggestionOf([tool]), null);
assert.equal(suggestionOf(null), null);

// The hint: open → suggest; used → "Continued in"; dismissed → nothing.
assert.deepEqual(hintView(open), { kind: "suggest", id: "s1", title: "Netzwerk-Audit", brief: "Alle Geräte prüfen." });
assert.deepEqual(hintView({ ...open, status: "used", target: "c2", target_title: "Audit" }), {
  kind: "continued",
  target: "c2",
  title: "Audit",
});
assert.equal(hintView({ ...open, status: "dismissed" }), null);
assert.equal(hintView({ ...open, title: " " }), null);
assert.equal(hintView(tool), null);

// The user's message: manual link and source of a continued chat.
const manual = { type: NEW_CHAT, manual: true, status: "used", target: "c3", target_title: "Backup" };
assert.equal(continuedOf([manual]), manual);
assert.equal(suggestionOf([manual]), null, "a manual link is no suggestion");
assert.deepEqual(hintView(manual), { kind: "continued", target: "c3", title: "Backup" });
const source = { type: SOURCE_CHAT, id: "c1", title: "Tailscale" };
assert.equal(sourceOf([source]), source);
assert.deepEqual(hintView(source), { kind: "source", target: "c1", title: "Tailscale" });

// Dialog state: from a suggestion, or prefilled with the user's message.
assert.deepEqual(dialogState({ suggestion: hintView(open) }), {
  title: "Netzwerk-Audit",
  brief: "Alle Geräte prüfen.",
  suggestionId: "s1",
  messageText: "",
});
const text = "Kannst du einen kompletten Netzwerk-Audit machen, mit allen offenen Ports?\nDanke";
const fromMessage = dialogState({ messageText: text });
assert.equal(fromMessage.brief, text);
assert.equal(fromMessage.title, "Kannst du einen kompletten Netzwerk-Audit machen");
assert.equal(fromMessage.suggestionId, "");
assert.equal(dialogState({ messageText: "x".repeat(BRIEF_MAX + 50) }).brief.length, BRIEF_MAX);
assert.equal(titleFromText("  \n Hallo, Welt!  "), "Hallo, Welt");
assert.equal(titleFromText(""), "");

// Both fields are needed.
assert.ok(canStart("Audit", "Mach es"));
assert.ok(!canStart(" ", "Mach es"));
assert.ok(!canStart("Audit", "  "));

// Request body: the edited fields, the suggestion id, or the message text for the manual path.
assert.deepEqual(
  continueBody(dialogState({ suggestion: hintView(open) }), {
    title: " Audit ",
    brief: " Neu ",
    background: true,
    language: "de",
    origin: "https://ha.local",
  }),
  { title: "Audit", brief: "Neu", start: true, background: true, suggestion_id: "s1", language: "de", origin: "https://ha.local" },
);
assert.deepEqual(continueBody(fromMessage, { title: "T", brief: "B" }), {
  title: "T",
  brief: "B",
  start: true,
  background: false,
  message_text: text,
});

// Local state change and the cache fingerprint: a used or dismissed hint repaints a cached chat.
const used = withStatus([tool, open], "s1", "used", "c2", "Audit");
assert.equal(used[1].status, "used");
assert.equal(used[1].target, "c2");
assert.equal(used[0], tool);
assert.notEqual(hintSignature([{ events: [open] }]), hintSignature([{ events: used }]));
const cached = { id: "c", title: "T", messages: [{ id: 1, role: "assistant", content: "x", events: [open] }] };
const fresh = { ...cached, messages: [{ ...cached.messages[0], events: used }] };
assert.notEqual(chatSignature(cached), chatSignature(fresh));

// Touch screens open the message menu with a tap; desktop on hover.
assert.equal(menuOnTap((query) => ({ matches: query === "(hover: none)" })), true);
assert.equal(menuOnTap(() => ({ matches: false })), false);
assert.equal(menuOnTap(undefined), false);

// chat.js: the hint goes above the reply row, the dialog has both actions, the ⋯ menu its one item,
// and no new always-visible button in the reply row.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
const fn = (name) => {
  const start = chat.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `${name} exists`);
  return chat.slice(start, chat.indexOf("\n  }\n", start));
};
assert.ok(fn("showNewChatHint").includes("bubble.insertBefore(hint, replyRowOf(bubble))"));
assert.ok(fn("showNewChatHint").includes('t("new_chat_hint_action")'));
assert.ok(fn("showNewChatHint").includes("dismissNewChat(view.id, hint)"));
const dialog = fn("openNewChatDialog");
for (const needle of [
  't("new_chat_switch")',
  't("new_chat_background")',
  'document.createElement("textarea")',
  "`${API}/sessions/${owner}/continue`",
  "openSession(created.id)",
  'dialog.setAttribute("width", "small")',
]) {
  assert.ok(dialog.includes(needle), `dialog: ${needle}`);
}
assert.ok(!dialog.includes('"type", "alert"'), "the dialog keeps its close X");
const menu = fn("addMessageMenu");
assert.ok(menu.includes('t("continue_in_new_chat")') && menu.includes("dialogState({ messageText: text })"));
assert.ok(chat.includes('name === "new_chat"'), "live event handled");
assert.ok(chat.includes('logEl.addEventListener("click", onMessageTap)'));
const replyRow = fn("syncReplyRows");
assert.ok(!replyRow.includes("new_chat") && !replyRow.includes("continue"), "reply row unchanged");

const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
assert.ok(css.includes(".bubble.user:hover .msg-menu"), "menu on hover");
assert.ok(css.includes(".bubble.user.menu-shown .msg-menu"), "menu after a tap");
assert.ok(/\.bubble\.user \.msg-menu \{[^}]*opacity: 0;/.test(css), "hidden by default");

// Every language has the strings.
for (const [lang, strings] of Object.entries(I18N)) {
  for (const key of ["continue_in_new_chat", "new_chat_hint_action", "new_chat_switch", "new_chat_background", "new_chat_continued"]) {
    assert.ok(strings[key], `${lang}.${key}`);
  }
  assert.ok(strings.new_chat_continued.includes("{title}"), `${lang}.new_chat_continued`);
}
assert.equal(I18N.de.new_chat_switch, "Wechseln");
assert.equal(I18N.de.new_chat_background, "Im Hintergrund starten");
assert.equal(I18N.de.new_chat_hint_action, "eigenen Chat starten");
assert.equal(I18N.de.continue_in_new_chat, "In neuem Chat fortsetzen");

console.log("new chat: hint, dialog, message menu and links ok");
