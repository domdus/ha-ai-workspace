// "Continue in a new chat" (new_chat.py, 1.6.4b8).
// The agent may suggest a new chat for a new topic: the reply then carries a "new_chat" event, drawn as a
// small hint under the reply ("<title> – start its own chat"). A click opens a dialog (title, editable task,
// "Switch" / "Start in background"). Once used, the hint becomes "Continued in: <title> →". The user's own
// message offers the same dialog in its ⋯ menu (manual path). The new chat's first message carries a
// "source_chat" event ("From: <title>"). No DOM here, so tests run it in Node.

export const NEW_CHAT = "new_chat";
export const SOURCE_CHAT = "source_chat";
export const TITLE_MAX = 80;
export const BRIEF_MAX = 4000;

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

// A user message the user continued in a new chat by hand, or null.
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
    };
  }
  if (status === "dismissed" || event.manual) return null;
  const title = String(event.title || "").trim();
  if (!title || !event.id) return null;
  return { kind: "suggest", id: String(event.id), title, brief: String(event.brief || "") };
}

// A title for the manual path: the first words of the user's message.
export function titleFromText(text, maxWords = 6, maxChars = 60) {
  const line = String(text || "")
    .split("\n")
    .map((part) => part.trim())
    .find(Boolean);
  if (!line) return "";
  const words = line.replace(/\s+/g, " ").split(" ").slice(0, maxWords).join(" ");
  const cut = words.length > maxChars ? `${words.slice(0, maxChars).trimEnd()}…` : words;
  return cut.replace(/[\s,;:.!?-]+$/u, "");
}

// The dialog's starting state, for an agent suggestion or for a user message.
export function dialogState({ suggestion = null, messageText = "" } = {}) {
  if (suggestion) {
    return {
      title: String(suggestion.title || "").slice(0, TITLE_MAX),
      brief: String(suggestion.brief || "").slice(0, BRIEF_MAX),
      suggestionId: String(suggestion.id || ""),
      messageText: "",
    };
  }
  const text = String(messageText || "");
  return { title: titleFromText(text), brief: text.slice(0, BRIEF_MAX), suggestionId: "", messageText: text };
}

export function canStart(title, brief) {
  return Boolean(String(title || "").trim() && String(brief || "").trim());
}

// The POST /sessions/{id}/continue body. ``background``: stay in this chat.
export function continueBody(state, { title, brief, background = false, language = "", origin = "" } = {}) {
  const body = {
    title: String(title ?? state.title ?? "").trim().slice(0, TITLE_MAX),
    brief: String(brief ?? state.brief ?? "").trim().slice(0, BRIEF_MAX),
    start: true,
    background: Boolean(background),
  };
  if (state.suggestionId) body.suggestion_id = state.suggestionId;
  else body.message_text = state.messageText || "";
  if (language) body.language = language;
  if (origin) body.origin = origin;
  return body;
}

// Mark the suggestion of a stored message as used / dismissed (the page's copy, until it reloads).
export function withStatus(events, id, status, target = "", targetTitle = "") {
  return (events || []).map((event) => {
    if (!event || event.type !== NEW_CHAT || event.id !== id) return event;
    const next = { ...event, status };
    if (target) {
      next.target = target;
      next.target_title = targetTitle;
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

// Desktop shows the message menu on hover; touch screens on a tap of the message.
export function menuOnTap(matchMedia) {
  try {
    return Boolean(matchMedia && matchMedia("(hover: none)").matches);
  } catch (_error) {
    return false;
  }
}
