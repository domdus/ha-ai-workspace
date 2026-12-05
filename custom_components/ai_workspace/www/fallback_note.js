/**
 * The agent fallback's status line: one per turn, updated in place (paused, resumed, switched agent,
 * could not take over, gave up). It sits at the top of the turn's reply, live and after a reload.
 */
export function fallbackNote(bubble, data, doc = globalThis.document) {
  const text = String(data?.message || "").trim();
  if (!text || !bubble) return null;
  let note = Array.from(bubble.children || []).find((child) => child.classList?.contains("fallback-notice"));
  if (!note) {
    note = doc.createElement("p");
    note.className = "plan-notice fallback-notice";
    note.setAttribute("role", "status");
    bubble.insertBefore(note, bubble.firstChild || null);
  }
  note.dataset.phase = String(data.phase || "");
  note.textContent = text;
  return note;
}

/** The status line a stored reply shows: its latest fallback event. */
export function storedFallback(events) {
  return (events || []).filter((event) => event && event.type === "fallback").pop() || null;
}
