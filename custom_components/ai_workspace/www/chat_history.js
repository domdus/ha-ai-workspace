// Paged chat transcript (display only). Tested in tests/test_chat_history.mjs.

/** ~40 turns (user + assistant rows), aligned with the backend page default. */
export const HISTORY_PAGE_SIZE = 80;
/** Bubbles kept fully laid out at the live end (content-visibility off). */
export const CV_LIVE_TAIL = 12;
/** Auto-load older rows when the reader scrolls within this many px of the top. */
export const HISTORY_SCROLL_THRESHOLD = 240;

export function sessionMessagesUrl(base, sessionId, { limit = HISTORY_PAGE_SIZE, before = null } = {}) {
  const url = new URL(`${base}/sessions/${encodeURIComponent(sessionId)}`, "http://local");
  url.searchParams.set("limit", String(limit));
  if (before != null) url.searchParams.set("before", String(before));
  return `${url.pathname}${url.search}`;
}

export function createHistoryState() {
  return { messages: [], hasMore: false, before: null, loading: false };
}

/** First page after opening a chat (or a full replace on repaint). */
export function adoptHistoryPage(state, page) {
  const messages = Array.isArray(page?.messages) ? page.messages : [];
  state.messages = messages.slice();
  state.hasMore = Boolean(page?.messages_has_more);
  state.before = page?.messages_before ?? null;
  state.loading = false;
}

/** Older page prepended while scrolling up. */
export function prependHistoryPage(state, page) {
  const older = Array.isArray(page?.messages) ? page.messages : [];
  if (!older.length) {
    state.hasMore = Boolean(page?.messages_has_more);
    state.before = page?.messages_before ?? state.before;
    state.loading = false;
    return [];
  }
  const seen = new Set(state.messages.map((m) => m.id));
  const unique = older.filter((m) => m && m.id != null && !seen.has(m.id));
  state.messages = [...unique, ...state.messages];
  state.hasMore = Boolean(page?.messages_has_more);
  state.before = page?.messages_before ?? null;
  state.loading = false;
  return unique;
}

/**
 * Refresh the newest slice without dropping rows the user already scrolled into view.
 * ``page`` is the newest window from the server; older client rows stay above it.
 */
export function mergeHistoryTail(state, page) {
  const tail = Array.isArray(page?.messages) ? page.messages : [];
  if (!tail.length) {
    state.hasMore = Boolean(page?.messages_has_more);
    if (page?.messages_before != null) state.before = page.messages_before;
    return;
  }
  const firstId = tail[0].id;
  const older = state.messages.filter((m) => m && m.id != null && m.id < firstId);
  state.messages = [...older, ...tail];
  state.hasMore = Boolean(page?.messages_has_more);
  if (page?.messages_before != null) state.before = page.messages_before;
  else if (!state.hasMore) state.before = null;
}

/** Keep scroll position stable when rows are inserted above the viewport. */
export async function anchorPrepend(logEl, chatEl, fn) {
  const anchor = logEl.querySelector(".bubble:not(.history-load-more)");
  const scrollTop = chatEl.scrollTop;
  const beforeTop = anchor ? anchor.offsetTop : 0;
  fn();
  const adjust = () => {
    if (!anchor) return;
    chatEl.scrollTop = scrollTop + (anchor.offsetTop - beforeTop);
  };
  const raf = typeof globalThis.requestAnimationFrame === "function" ? globalThis.requestAnimationFrame.bind(globalThis) : (fn) => setTimeout(fn, 0);
  const wait = (fn) =>
    new Promise((resolve) => {
      raf(() => {
        fn();
        resolve();
      });
    });
  adjust();
  await wait(adjust);
  await wait(adjust);
}

/** Mark finished bubbles for content-visibility except the live tail and streaming row. */
export function syncContentVisibility(logEl, tail = CV_LIVE_TAIL) {
  if (!logEl) return;
  const bubbles = [...logEl.querySelectorAll(".bubble:not(.history-load-more)")].filter(
    (el) => !el.classList.contains("reply-part"),
  );
  const liveFrom = Math.max(0, bubbles.length - tail);
  bubbles.forEach((el, index) => {
    el.classList.remove("cv-live");
    const keepLive = el.classList.contains("streaming") || index >= liveFrom;
    if (keepLive) {
      el.classList.remove("cv-auto");
      if (!el.classList.contains("streaming")) el.classList.add("cv-live");
    } else {
      el.classList.add("cv-auto");
    }
  });
}