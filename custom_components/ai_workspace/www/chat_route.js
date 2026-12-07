// Which chat the screen shows, and the header usage line that belongs to it.
// Pure helpers (no DOM), tested in tests/test_chat_route.mjs.

/**
 * What a URL change (link, sidebar, Android back gesture, history.back()) means for the chat view.
 * route: { view, sessionId } from the address; shownId: the chat on screen ("" = new chat);
 * leavingPage: the Usage or Tasks page was open.
 *   "usage" / "tasks": open that page; "none": the chat on screen already is the address;
 *   "open": load route.sessionId; "new": a real new chat (empty, no usage line).
 */
export function routeAction(route, shownId = "", { leavingPage = false, tasksAllowed = true } = {}) {
  const view = route?.view || "chat";
  if (view === "usage") return "usage";
  if (view === "tasks" && tasksAllowed) return "tasks";
  const id = route?.sessionId || "";
  if (id === (shownId || "") && !leavingPage) return "none";
  return id ? "open" : "new";
}

/**
 * The header usage line is bound to one chat id. Every switch (other chat, new chat, back
 * navigation) clears it at once; an answer that arrives for another chat, or an older answer
 * for the same chat, is dropped. A new chat ("") never shows a line.
 */
export function createUsageBinding() {
  let owner = "";
  let seq = 0;
  return {
    get owner() {
      return owner;
    },
    /** The screen now shows chat ``id``: whatever the line showed is stale. Returns true if it changed. */
    bind(id) {
      const next = id || "";
      const changed = next !== owner;
      owner = next;
      seq += 1;
      return changed;
    },
    /** A usage request for the chat on screen; null for a new chat (nothing to ask). */
    ticket(id = owner) {
      const sid = id || "";
      if (!sid || sid !== owner) return null;
      seq += 1;
      return { id: sid, seq };
    },
    /** May this answer paint the line? Only the latest request for the chat still on screen. */
    accepts(ticket, shownId) {
      return Boolean(ticket && ticket.id && ticket.seq === seq && ticket.id === owner && ticket.id === (shownId || ""));
    },
    /** May a live turn result (stream usage) paint the line? Only for the chat on screen. */
    owns(id, shownId) {
      const sid = id || "";
      return Boolean(sid) && sid === owner && sid === (shownId || "");
    },
  };
}
