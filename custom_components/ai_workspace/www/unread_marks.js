/**
 * Unread agent replies in the chat list: one source of truth for the row dots and the badge.
 *
 * The row's `data-unread="1"` is the state; the `.unread-dot` inside the row is its picture. The
 * badge on the buttons that open the chat list (and the panel header) is computed from the rows
 * only after every flagged row was given its dot, so "badge shown" ⇔ "some row shows a dot".
 *
 * Before 1.6.4b28 a freshly built row was flagged before its `.session` item was attached: the
 * flag was set, the dot was not drawn, and the header showed a dot no row had.
 *
 *   paintRowUnread(row, on, label, doc) – flag + dot on one row (pinned or not, any position)
 *   unreadRowIds(container, doc)        – repairs flagged rows without a dot, returns their ids
 */

/** Set a row's unread flag and its dot. Without the row's item yet, the flag stays and the dot follows. */
export function paintRowUnread(row, on, label = "", doc = globalThis.document) {
  if (!row) return;
  row.dataset.unread = on ? "1" : "0";
  let dot = row.querySelector(".unread-dot");
  if (!on) {
    dot?.remove();
    return;
  }
  const item = row.querySelector(".session");
  if (dot || !item || !doc) return;
  dot = doc.createElement("span");
  dot.className = "unread-dot";
  dot.setAttribute("role", "img");
  if (label) {
    dot.setAttribute("aria-label", label);
    dot.title = label;
  }
  const text = item.querySelector(".item-text");
  if (text) text.after(dot);
  else item.prepend(dot);
}

/** Ids of the rows that show an unread dot; a flagged row missing its dot gets it first. */
export function unreadRowIds(container, label = "", doc = globalThis.document) {
  if (!container) return [];
  const ids = [];
  for (const row of container.querySelectorAll(".session-row[data-unread='1']")) {
    if (!row.querySelector(".unread-dot")) paintRowUnread(row, true, label, doc);
    if (row.querySelector(".unread-dot")) ids.push(row.dataset.sessionId);
  }
  return ids;
}
