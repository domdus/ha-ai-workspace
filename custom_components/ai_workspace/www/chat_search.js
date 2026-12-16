/**
 * Sidebar chat search: which list is on screen and which request may still paint.
 *
 * Rule (1.6.5b17): a hidden search box never leaves the list filtered. Closing the box (icon,
 * Escape, sidebar closed or collapsed, new chat) or emptying the field (✕) clears the filter at
 * once: the cached full list is painted right away and every search request still on its way is
 * aborted and ignored, so a late answer cannot filter the list again.
 */

/** The query as the server sees it ("" = no filter). */
export function searchQuery(value) {
  return String(value || "").trim();
}

export function createSearchState() {
  let gen = 0;
  let ctrl = null;
  let shown = "";
  let busy = false;
  return {
    /** A new list request; aborts the one before (only the newest may paint). */
    begin(query) {
      ctrl?.abort();
      ctrl = typeof AbortController === "function" ? new AbortController() : null;
      gen += 1;
      busy = true;
      return { gen, query: searchQuery(query), signal: ctrl?.signal };
    },
    /** Whether the answer for this request may still be painted. */
    current(ticket) {
      return Boolean(ticket) && ticket.gen === gen && !ticket.signal?.aborted;
    },
    /** The request is answered (or failed). */
    done(ticket) {
      if (ticket?.gen === gen) busy = false;
    },
    /** Drops every request on its way. */
    cancel() {
      ctrl?.abort();
      ctrl = null;
      gen += 1;
      busy = false;
    },
    /** A list request is on its way. */
    get busy() {
      return busy;
    },
    /** Remembers the query of the list just painted ("" = full list). */
    painted(query) {
      shown = searchQuery(query);
    },
    /** Query of the list on screen. */
    get shownQuery() {
      return shown;
    },
    /** The rows on screen are a search result, not all chats. */
    get filtered() {
      return Boolean(shown);
    },
  };
}

/**
 * Leaves the search: aborts pending requests and says how to get the full list back.
 * Returns { paint: sessions to paint now or null, reload: fetch the full list }.
 */
export function clearSearchFilter(state, { pending = false, cached = [] } = {}) {
  const wasFiltered = state.filtered;
  pending = pending || state.busy;
  state.cancel();
  if (!wasFiltered && !pending) return { paint: null, reload: false };
  const list = Array.isArray(cached) ? cached : [];
  if (wasFiltered && list.length) state.painted("");
  return { paint: wasFiltered && list.length ? list : null, reload: true };
}
