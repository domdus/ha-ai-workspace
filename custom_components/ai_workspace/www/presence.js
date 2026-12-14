// Page presence for push notifications (push_notify.py; rule since 1.6.5b8).
// The integration sends no push while any page of the user has AI Workspace loaded in a visible
// document, whatever chat or Home Assistant panel it shows (the blue unread dots are enough
// there). Every such page reports {client, session_id, visible}: visible = the document is
// visible; session_id = the chat on screen ("" = none), only used to clear that chat's
// notification. Reported at once when that changes and every PRESENCE_BEAT_MS while visible;
// a hidden page reports once and goes quiet, so the server forgets it after ~40 s at the latest.
// Pure helpers (no DOM), tested in tests/test_presence.mjs.

export const PRESENCE_BEAT_MS = 15000;
// How often the page looks whether its state changed (cheap: no request unless it did).
export const PRESENCE_CHECK_MS = 1500;

export function newClientId(random = Math.random) {
  let out = "";
  while (out.length < 16) out += Math.floor(random() * 36).toString(36);
  return `p${out.slice(0, 16)}`;
}

/**
 * What the page reports now. visible: the document is visible (any panel). session_id: the chat
 * on screen, only while the page is visible and the chat view (not Usage/Tasks) is shown.
 */
export function presenceState({ pageVisible = false, sessionId = "", chatVisible = false, otherPage = false } = {}) {
  const page = Boolean(pageVisible);
  const id = String(sessionId || "");
  return { session_id: page && chatVisible && !otherPage ? id : "", visible: page };
}

export function presenceBody(client, state) {
  return { client, session_id: state.session_id, visible: state.visible };
}

/**
 * Decides when to report: on every change, and every PRESENCE_BEAT_MS while the page is visible.
 * A hidden page reports once (that it is hidden) and then stays quiet.
 */
export function createPresence(client, beatMs = PRESENCE_BEAT_MS) {
  let last = null;
  let at = 0;
  return {
    get client() {
      return client;
    },
    /** The body to send now, or null. */
    next(state, now = Date.now()) {
      const same = last && last.session_id === state.session_id && last.visible === state.visible;
      if (same && !(state.visible && now - at >= beatMs)) return null;
      last = { ...state };
      at = now;
      return presenceBody(client, state);
    },
    /** The page goes away (pagehide): report it hidden whatever was sent before. */
    leave(now = Date.now()) {
      const state = { session_id: "", visible: false };
      last = state;
      at = now;
      return presenceBody(client, state);
    },
    /** A failed request: the next check tries again. */
    failed() {
      last = null;
    },
  };
}
