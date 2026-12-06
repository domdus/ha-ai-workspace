/**
 * "Continue in a new chat" (1.6.4b8): the hint under a reply, the confirm dialog's state, text and
 * request body, the ⋯ menu of the user's own message, and the links between the two chats.
 * 1.6.4b14: a small confirm (rollback look), no title field, the brief goes in unchanged.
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
  confirmView,
  continueBody,
  withStatus,
  hintSignature,
  menuOnTap,
  existingOf,
  liveExisting,
  lastActive,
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

// Dialog state: from a suggestion, or the user's message. The topic only names it in the sentence.
assert.deepEqual(dialogState({ suggestion: hintView(open) }), {
  topic: "Netzwerk-Audit",
  brief: "Alle Geräte prüfen.",
  suggestionId: "s1",
  messageText: "",
});
const text = "Kannst du einen kompletten Netzwerk-Audit machen, mit allen offenen Ports?\nDanke";
const fromMessage = dialogState({ messageText: text });
assert.equal(fromMessage.brief, text);
assert.equal(fromMessage.topic, "Kannst du einen kompletten Netzwerk-Audit machen");
assert.equal(fromMessage.suggestionId, "");
assert.equal(dialogState({ messageText: "x".repeat(BRIEF_MAX + 50) }).brief.length, BRIEF_MAX);
assert.equal(titleFromText("  \n Hallo, Welt!  "), "Hallo, Welt");
assert.equal(titleFromText(""), "");

// Only the brief is needed.
assert.ok(canStart(fromMessage));
assert.ok(!canStart({ topic: "Audit", brief: "  " }));
assert.ok(!canStart(null));

// The sentence: names the topic; without one a plain question. Buttons: background, then switch.
assert.deepEqual(confirmView(dialogState({ suggestion: hintView(open) })), {
  heading: "continue_in_new_chat",
  text: { key: "new_chat_confirm", topic: "Netzwerk-Audit" },
  lastActive: "",
  actions: ["background", "switch"],
});
assert.deepEqual(confirmView({ topic: " ", brief: "x" }).text, { key: "new_chat_confirm_plain" });

// Request body: the brief unchanged, no title (the new chat is titled like every new chat).
assert.deepEqual(
  continueBody(dialogState({ suggestion: hintView(open) }), { background: true, language: "de", origin: "https://ha.local" }),
  { brief: "Alle Geräte prüfen.", start: true, background: true, suggestion_id: "s1", language: "de", origin: "https://ha.local" },
);
assert.deepEqual(continueBody(fromMessage), { brief: text, start: true, background: false, message_text: text });
assert.equal("title" in continueBody(fromMessage), false);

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
  "`${API}/sessions/${owner}/continue`",
  "openSession(created.id)",
  // The rollback confirm's look (askConfirm): small, centered on phones too, one sentence.
  'dialog.setAttribute("width", "small")',
  'dialog.setAttribute("type", "alert")',
  'copy.className = "dialog-copy"',
  'document.createElement("ha-dialog-footer")',
  'item.setAttribute("variant", "brand")',
  'item.setAttribute("appearance", "plain")',
]) {
  assert.ok(dialog.includes(needle), `dialog: ${needle}`);
}
const confirm = fn("askConfirm");
for (const needle of ['dialog.setAttribute("width", "small")', 'dialog.setAttribute("type", "alert")', '"dialog-copy"']) {
  assert.ok(confirm.includes(needle), `askConfirm: ${needle}`);
}
// No title field, no editable task.
for (const gone of ['createElement("textarea")', 'createElement("input")', "new_chat_title_label", "new_chat_brief_label"]) {
  assert.ok(!dialog.includes(gone), `dialog without ${gone}`);
}
// The X only closes: closing never dismisses the suggestion.
assert.ok(!dialog.includes("dismissNewChat"), "X is no dismiss");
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
assert.equal(I18N.de.new_chat_background, "Im Hintergrund");
assert.equal(I18N.de.new_chat_hint_action, "eigenen Chat starten");
assert.equal(I18N.de.continue_in_new_chat, "In neuem Chat fortsetzen");

// --- existing chat (1.6.4b11) ---
const withChat = {
  ...open,
  existing: { id: "c9", title: "Heimnetz Audit", updated_at: "2026-12-06T10:00:00+00:00" },
};
const seen = hintView(withChat);
assert.equal(seen.kind, "suggest");
assert.deepEqual(seen.existing, { id: "c9", title: "Heimnetz Audit", updated_at: "2026-12-06T10:00:00+00:00" });
assert.equal(existingOf(open), null);
assert.equal(existingOf({ existing: { id: "  " } }), null);
assert.equal(existingOf({ existing: "c9" }), null);
// Still one hint per reply.
assert.equal(suggestionOf([tool, withChat]), withChat);

const state = dialogState({ suggestion: seen });
assert.deepEqual(state.existing, seen.existing);
assert.equal(dialogState({ messageText: "Hallo" }).existing, undefined);
// The existing-chat question: "Continue in <chat>? (last active …)", with "New chat" to switch.
assert.deepEqual(confirmView(state, { mode: "existing", existing: seen.existing }), {
  heading: "continue_topic",
  text: { key: "new_chat_confirm_existing", title: "Heimnetz Audit" },
  lastActive: "2026-12-06T10:00:00+00:00",
  actions: ["new", "background", "switch"],
});
assert.equal(confirmView(state, { mode: "existing", existing: null }).heading, "continue_in_new_chat", "chat gone");
assert.deepEqual(confirmView(state, { mode: "new", existing: seen.existing }).actions, ["background", "switch"]);
const intoExisting = continueBody(state, { existing: true, background: true });
assert.equal(intoExisting.existing_id, "c9");
assert.equal(intoExisting.suggestion_id, "s1");
assert.equal(intoExisting.background, true);
assert.equal(intoExisting.brief, "Alle Geräte prüfen.");
assert.equal(continueBody(state).existing_id, undefined, "new chat: no existing_id");
assert.equal(continueBody(dialogState({ messageText: "Hi" }), { existing: true }).existing_id, undefined);

// The page's chat list has the newest title and time; a deleted chat is not offered.
const list = [
  { id: "c1", title: "Tailscale", updated_at: "2026-12-06T11:00:00+00:00" },
  { id: "c9", title: "Netzwerk-Audit (neu)", updated_at: "2026-12-06T11:30:00+00:00" },
];
assert.deepEqual(liveExisting(seen.existing, list, "c1"), {
  id: "c9",
  title: "Netzwerk-Audit (neu)",
  updated_at: "2026-12-06T11:30:00+00:00",
});
assert.equal(liveExisting(seen.existing, [list[0]], "c1"), null, "deleted");
assert.equal(liveExisting(seen.existing, list, "c9"), null, "never the open chat");
assert.deepEqual(liveExisting(seen.existing, [], "c1"), seen.existing, "list not loaded: the event's copy");
assert.equal(liveExisting(null, list, "c1"), null);

// "last active": relative up to a week, then a date.
const now = Date.parse("2026-12-06T12:00:00Z");
assert.equal(lastActive("2026-12-06T09:00:00Z", { now, locale: "de" }), "vor 3 Stunden");
assert.equal(lastActive("2026-12-06T11:58:00Z", { now, locale: "en" }), "2 minutes ago");
assert.equal(lastActive("2026-12-06T11:59:59Z", { now, locale: "en" }), "now");
assert.equal(lastActive("2026-12-05T10:00:00Z", { now, locale: "en" }), "yesterday");
assert.match(lastActive("2026-11-12T10:00:00Z", { now, locale: "de" }), /12\. Nov/);
assert.match(lastActive("2025-11-12T10:00:00Z", { now, locale: "en" }), /2025/);
assert.equal(lastActive("", { now }), "");
assert.equal(lastActive("kaputt", { now }), "");

// Used in the existing chat: "Continued in: <chat> →" under the reply, kind kept.
const usedExisting = withStatus([withChat], "s1", "used", "c9", "Heimnetz Audit", true)[0];
assert.equal(usedExisting.target_kind, "existing");
assert.deepEqual(hintView(usedExisting), { kind: "continued", target: "c9", title: "Heimnetz Audit", existing: true });
assert.equal(withStatus([withChat], "s1", "used", "c2", "Neu")[0].target_kind, undefined);

for (const needle of [
  "liveExisting(state.existing, cachedSessions, owner)",
  "confirmView(state, { mode, existing })",
  't("new_chat_choice_new")',
  't("new_chat_last_active"',
  'render("new")',
  "existing: intoExisting",
  'link.target_kind = "existing"',
]) {
  assert.ok(dialog.includes(needle), `dialog: ${needle}`);
}
assert.ok(fn("showNewChatHint").includes('t("new_chat_hint_existing"'), "one hint names the existing chat");
assert.ok(/\.new-chat-actions \{[^}]*flex-wrap: wrap;/.test(css), "plain buttons may wrap on a phone");
for (const gone of [".new-chat-form", ".new-chat-brief", ".new-chat-choice", ".new-chat-existing"]) {
  assert.ok(!css.includes(gone), `css without ${gone}`);
}
for (const [lang, strings] of Object.entries(I18N)) {
  for (const key of [
    "new_chat_hint_existing",
    "continue_topic",
    "new_chat_choice_new",
    "new_chat_last_active",
    "new_chat_confirm",
    "new_chat_confirm_plain",
    "new_chat_confirm_existing",
  ]) {
    assert.ok(strings[key], `${lang}.${key}`);
  }
  for (const gone of [
    "new_chat_title_label",
    "new_chat_brief_label",
    "new_chat_choice_existing",
    "new_chat_continue_existing",
    "new_chat_send_background",
    "new_chat_brief_label_existing",
  ]) {
    assert.equal(strings[gone], undefined, `${lang}.${gone} removed`);
  }
  assert.ok(strings.new_chat_hint_existing.includes("{chat}"), `${lang}.new_chat_hint_existing`);
  assert.ok(strings.new_chat_confirm.includes("{topic}"), `${lang}.new_chat_confirm`);
  assert.ok(strings.new_chat_confirm_existing.includes("{title}"), `${lang}.new_chat_confirm_existing`);
  assert.ok(strings.new_chat_last_active.includes("{time}"), `${lang}.new_chat_last_active`);
}
assert.equal(I18N.de.new_chat_confirm, "„{topic}“ in einem eigenen Chat fortsetzen?");
assert.equal(I18N.de.new_chat_confirm_existing, "In „{title}“ fortsetzen?");
assert.equal(I18N.de.new_chat_choice_new, "Neuer Chat");
assert.equal(I18N.de.new_chat_last_active, "zuletzt aktiv {time}");

console.log("new chat: hint, confirm dialog, message menu and links ok");
