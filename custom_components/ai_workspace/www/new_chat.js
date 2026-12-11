// "Continue in a new chat" (new_chat.py, 1.6.4b8).
// The agent may suggest a new chat for a new topic: the reply then carries a "new_chat" event, drawn as a
// small hint under the reply ("<title> – start its own chat"). A click opens a small confirm dialog
// (the look of the history's rollback confirm): one sentence naming the topic, "In background" / "Switch".
// Once used, the hint becomes "Continued in: <title> →". The new chat's first message carries a
// "source_chat" event ("From: <title>").
// No DOM here, so tests run it in Node.
// 1.6.4b11: a suggestion may name an existing chat where the topic is already handled ("existing":
// { id, title, updated_at }). Still one hint; the dialog then asks "Continue in <chat>?" and sends the
// brief into that chat (queued or steered there when a reply runs); "New chat" switches the dialog.
// 1.6.4b14: no title field, no editable task. The brief (or the message) goes in unchanged; the new chat
// is titled like every new chat. The suggested title only names the topic in the dialog's sentence.
// 1.6.4b15: the manual path is a button in every finished reply's row (next to read aloud), no longer the
// ⋯ menu of the user's message. The new chat's first message is the question that led to the reply plus
// the reply, quoted (replyBrief); the reply then shows "Continued in: <title> →".

export const NEW_CHAT = "new_chat";
export const SOURCE_CHAT = "source_chat";
export const BRIEF_MAX = 4000;
// The manual path's first message: the question and the reply, cut so both fit into BRIEF_MAX.
export const QUESTION_MAX = 800;
export const REPLY_MAX = 2600;

// Events that never become tool chips.
export function isNewChatEvent(event) {
  return Boolean(event && (event.type === NEW_CHAT || event.type === SOURCE_CHAT));
}

function lastOf(events, test) {
  if (!Array.isArray(events)) return null;
  for (let i = events.length - 1; i >= 0; i -= 1) {
    if (events[i] && test(events[i])) return events[i];
  }
  return null;
}

// The agent's suggestion under a reply (open, used or dismissed), or null.
export function suggestionOf(events) {
  return lastOf(events, (event) => event.type === NEW_CHAT && !event.manual && event.id);
}

// A message continued in a new chat by hand (a reply; a user message before 1.6.4b15), or null.
export function continuedOf(events) {
  return lastOf(events, (event) => event.type === NEW_CHAT && event.manual && event.target);
}

// The chat this chat's first message continues, or null.
export function sourceOf(events) {
  return lastOf(events, (event) => event.type === SOURCE_CHAT && event.id);
}

// What a reply or user message shows: { kind: "suggest" | "continued" | "source", ... } or null.
export function hintView(event) {
  if (!event) return null;
  if (event.type === SOURCE_CHAT) {
    return event.id ? { kind: "source", target: String(event.id), title: String(event.title || "") } : null;
  }
  if (event.type !== NEW_CHAT) return null;
  const status = String(event.status || "open");
  if (status === "used" && event.target) {
    return {
      kind: "continued",
      target: String(event.target),
      title: String(event.target_title || event.title || ""),
      ...(event.target_kind === "existing" ? { existing: true } : {}),
    };
  }
  if (status === "dismissed" || event.manual) return null;
  const title = String(event.title || "").trim();
  if (!title || !event.id) return null;
  const view = { kind: "suggest", id: String(event.id), title, brief: String(event.brief || "") };
  const existing = existingOf(event);
  if (existing) view.existing = existing;
  return view;
}

// The existing chat a suggestion names ({ id, title, updated_at }), or null.
export function existingOf(event) {
  const raw = event && typeof event.existing === "object" ? event.existing : null;
  const id = raw ? String(raw.id || "").trim() : "";
  if (!id) return null;
  return { id, title: String(raw.title || "").trim(), updated_at: String(raw.updated_at || "") };
}

// The existing chat as the page knows it now: newest title and time from the chat list. ``sessions``
// empty (list not loaded, floating window): the event's copy. Listed without it, or the current
// chat: null – the chat was deleted, so the dialog offers a new chat only.
export function liveExisting(existing, sessions, currentId = "") {
  if (!existing || !existing.id || existing.id === currentId) return null;
  const list = Array.isArray(sessions) ? sessions : [];
  if (!list.length) return existing;
  const found = list.find((item) => item && String(item.id) === existing.id);
  if (!found) return null;
  return {
    id: existing.id,
    title: String(found.title || existing.title || ""),
    updated_at: String(found.updated_at || existing.updated_at || ""),
  };
}

const UNITS = [
  ["minute", 60, 60],
  ["hour", 3600, 24],
  ["day", 86400, 7],
];

// "vor 3 Stunden" up to a week, then a date ("12. Nov."), with the year when it is another year.
export function lastActive(updatedAt, { now = Date.now(), locale = "en" } = {}) {
  const stamp = Date.parse(String(updatedAt || ""));
  if (!Number.isFinite(stamp)) return "";
  const seconds = Math.max(0, Math.round((now - stamp) / 1000));
  try {
    if (seconds < 60) return new Intl.RelativeTimeFormat(locale, { numeric: "auto" }).format(0, "second");
    for (const [unit, size, limit] of UNITS) {
      const value = Math.floor(seconds / size);
      if (value < limit) return new Intl.RelativeTimeFormat(locale, { numeric: "auto" }).format(-value, unit);
    }
    const date = new Date(stamp);
    const sameYear = date.getFullYear() === new Date(now).getFullYear();
    return date.toLocaleDateString(locale, { day: "numeric", month: "short", ...(sameYear ? {} : { year: "numeric" }) });
  } catch (_error) {
    return new Date(stamp).toISOString().slice(0, 10);
  }
}

function cutStart(text, max) {
  const value = String(text || "").trim();
  if (value.length <= max) return value;
  return `${value.slice(0, max).replace(/\s+\S*$/u, "").trimEnd()} …`;
}

// The end of a long reply is kept (its conclusion), cut at a line or word start.
export function cutEnd(text, max = REPLY_MAX) {
  const value = String(text || "").trim();
  if (value.length <= max) return value;
  let tail = value.slice(value.length - max);
  const line = tail.indexOf("\n");
  if (line >= 0 && line < max / 4) tail = tail.slice(line + 1);
  else tail = tail.replace(/^\S*\s+/u, "");
  return `… ${tail.trim()}`;
}

// The manual path's first message: the question first (it names the new chat, like every first message),
// then the reply as a quote, marked with the chat it comes from, and one line asking to go on with it.
// ``t`` is the page's translate function. The agent also gets the chat's id (source_note on the server).
export function replyBrief({ question = "", answer = "", chatTitle = "" } = {}, t = (key) => key) {
  const quote = cutEnd(answer)
    .split("\n")
    .map((line) => (line.trim() ? `> ${line}` : ">"))
    .join("\n");
  const parts = [];
  const asked = cutStart(question, QUESTION_MAX);
  if (asked) parts.push(asked);
  const title = String(chatTitle || "").trim();
  parts.push(`${title ? t("new_chat_reply_from", { title }) : t("new_chat_reply_plain")}\n${quote}`);
  parts.push(t("new_chat_reply_go_on"));
  return parts.join("\n\n").slice(0, BRIEF_MAX);
}

// The dialog's state, for an agent suggestion or for a reply (the button in its row). ``topic`` only names
// it in the text; a reply has none (a neutral sentence). ``reply``: { brief, text, id }.
export function dialogState({ suggestion = null, reply = null } = {}) {
  if (suggestion) {
    return {
      topic: String(suggestion.title || "").trim(),
      brief: String(suggestion.brief || "").slice(0, BRIEF_MAX),
      suggestionId: String(suggestion.id || ""),
      ...(suggestion.existing && suggestion.existing.id ? { existing: { ...suggestion.existing } } : {}),
    };
  }
  return {
    topic: "",
    brief: String(reply?.brief || "").slice(0, BRIEF_MAX),
    suggestionId: "",
    reply: { text: String(reply?.text || ""), id: reply?.id != null ? String(reply.id) : "" },
  };
}

export function canStart(state) {
  return Boolean(String(state?.brief || "").trim());
}

// What the confirm dialog shows: heading, one sentence (i18n key + values), the buttons left to right
// (the last one is the primary). ``mode`` "existing" needs the live ``existing`` chat.
export function confirmView(state, { mode = "new", existing = null } = {}) {
  if (mode === "existing" && existing && existing.id) {
    return {
      heading: "continue_topic",
      text: { key: "new_chat_confirm_existing", title: String(existing.title || "") },
      lastActive: String(existing.updated_at || ""),
      actions: ["new", "background", "switch"],
    };
  }
  const topic = String(state?.topic || "").trim();
  if (state?.reply) {
    return { heading: "continue_in_new_chat", text: { key: "new_chat_confirm_reply" }, lastActive: "", actions: ["background", "switch"] };
  }
  return {
    heading: "continue_in_new_chat",
    text: topic ? { key: "new_chat_confirm", topic } : { key: "new_chat_confirm_plain" },
    lastActive: "",
    actions: ["background", "switch"],
  };
}

// The POST /sessions/{id}/continue body: the brief as it is. ``background``: stay in this chat.
// ``existing``: send the brief into the existing chat the suggestion names instead of creating one.
export function continueBody(state, { background = false, language = "", origin = "", existing = false } = {}) {
  const body = {
    brief: String(state.brief || "").trim().slice(0, BRIEF_MAX),
    start: true,
    background: Boolean(background),
  };
  if (existing && state.existing?.id) body.existing_id = state.existing.id;
  if (state.suggestionId) body.suggestion_id = state.suggestionId;
  else if (state.reply) {
    // Which reply shows "Continued in": its id when the page has it, else its text (a reply just finished).
    if (state.reply.id) body.reply_id = state.reply.id;
    body.reply_text = String(state.reply.text || "").slice(-BRIEF_MAX);
  }
  if (language) body.language = language;
  if (origin) body.origin = origin;
  return body;
}

// Mark the suggestion of a stored message as used / dismissed (the page's copy, until it reloads).
export function withStatus(events, id, status, target = "", targetTitle = "", existing = false) {
  return (events || []).map((event) => {
    if (!event || event.type !== NEW_CHAT || event.id !== id) return event;
    const next = { ...event, status };
    if (target) {
      next.target = target;
      next.target_title = targetTitle;
      if (existing) next.target_kind = "existing";
    }
    return next;
  });
}

// Changes in new-chat hints repaint a cached chat (chat_cache.js compares this too).
export function hintSignature(messages) {
  const parts = [];
  for (const message of messages || []) {
    for (const event of message?.events || []) {
      if (event && event.type === NEW_CHAT) parts.push(`${event.id || "m"}:${event.status || ""}:${event.target || ""}`);
    }
  }
  return parts.join(",");
}
