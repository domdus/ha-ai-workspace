// Which chat this page shows, for push notifications (push_notify.py, 1.6.5b3).
// The integration sends a push for a chat only when none of the user's pages shows it. Every
// page reports {client, session_id, visible}: at once when that changes, and as a heartbeat
// every PRESENCE_BEAT_MS while a chat is visible (the server forgets a page after ~40 s).
// Pure helpers (no DOM), tested in tests/test_presence.mjs.

export const PRESENCE_BEAT_MS = 15000;
// How often the page looks whether its state changed (cheap: no request unless it did).
export const PRESENCE_CHECK_MS = 1500;

export function newClientId(random = Math.random) {
  let out = "";
  while (out.length < 16) out += Math.floor(random() * 36).toString(36);
  return `p${out.slice(0, 16)}`;
}

/** What the page shows now: a chat only counts while it is on screen (not the Usage/Tasks page). */
export function presenceState({ sessionId = "", chatVisible = false, otherPage = false } = {}) {
  const id = String(sessionId || "");
  return { session_id: id, visible: Boolean(id && chatVisible && !otherPage) };
}

export function presenceBody(client, state) {
  return { client, session_id: state.session_id, visible: state.visible };
}

/**
 * Decides when to report: on every change, and every PRESENCE_BEAT_MS while a chat is visible.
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
      const state = { session_id: last?.session_id || "", visible: false };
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
