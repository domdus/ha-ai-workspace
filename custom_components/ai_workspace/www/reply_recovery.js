/**
 * A reply whose stream dropped (Android pauses the page in the background, the network blips on
 * resume): what became of it is decided by the chat as the server has it, never by the dropped
 * connection alone. While the page is hidden nothing is decided; the bubble keeps waiting.
 */

/** Failed fetches in a row before the chat says it cannot reach Home Assistant (about a minute). */
export const RETRY_LIMIT = 7;

/** Wait before the next try after `failures` failed fetches in a row: 1 s, 2 s, 4 s … at most 15 s. */
export function retryDelay(failures) {
  return Math.min(15000, 1000 * 2 ** Math.max(0, failures - 1));
}

/**
 * Poll the chat until no reply runs in it any more.
 * Resolves to { kind }:
 *   "session"  – not pending (any more); `session` is the server's chat
 *   "hidden"   – page or chat not on screen: decide nothing, look again once it is
 *   "stale"    – another chat is open or another watch took over
 *   "gone"     – the chat was deleted (404)
 *   "gave_up"  – Home Assistant did not answer after several tries with backoff
 */
export async function pollSession({
  fetchSession,
  follow = async () => false,
  isStale = () => false,
  isVisible = () => true,
  sleep,
  now = () => Date.now(),
  onPending,
  attempts = 1800,
  retryLimit = RETRY_LIMIT,
}) {
  let failures = 0;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    if (isStale()) return { kind: "stale" };
    if (!isVisible()) return { kind: "hidden" };
    let session;
    try {
      const response = await fetchSession();
      if (isStale()) return { kind: "stale" };
      if (response?.status === 404) return { kind: "gone" };
      // Right after a resume the network or the sign-in is often not back yet: try again.
      if (!response?.ok) throw new Error(`HTTP ${response?.status ?? "-"}`);
      session = await response.json();
    } catch (_error) {
      failures += 1;
      if (failures > retryLimit) return { kind: "gave_up" };
      await sleep(retryDelay(failures));
      continue;
    }
    failures = 0;
    if (session?.pending) {
      onPending?.(session);
      const followed = now();
      if (await follow()) {
        // A follow that ends at once (dropped connection) must not turn into a tight loop.
        if (now() - followed < 2000) await sleep(1000);
        else attempt -= 1;
        continue;
      }
      await sleep(2000);
      continue;
    }
    return { kind: "session", session };
  }
  return { kind: "gave_up" };
}

function eventsOf(message) {
  const events = message?.events;
  if (Array.isArray(events)) return events;
  if (typeof events === "string" && events) {
    try {
      const parsed = JSON.parse(events);
      return Array.isArray(parsed) ? parsed : [];
    } catch (_error) {
      return [];
    }
  }
  return [];
}

/** The server's marker on a stored reply that stopped in the middle, or null. */
export function interruptedEvent(events) {
  return (Array.isArray(events) ? events : []).find((event) => event && event.type === "interrupted") || null;
}

/**
 * The note under a stopped reply, by the reason the server stored: only a reply that went down with
 * Home Assistant or the integration says so; one stopped in the chat says that; older rows stay neutral.
 */
export function cutNoteKey(events) {
  const marker = interruptedEvent(events);
  if (!marker) return "";
  if (marker.reason === "restart") return "reply_cut";
  if (marker.reason === "stopped") return "reply_cut_stopped";
  return "reply_cut_unknown";
}

/**
 * What became of the reply whose stream dropped, from the chat the server has now:
 *   "pending"     – still running (follow it)
 *   "complete"    – stored in full: no note
 *   "interrupted" – stored with the server's interrupted marker: the note goes under it
 *   "lost"        – nothing stored after the message
 */
export function recoveryVerdict(session) {
  if (!session) return "unknown";
  if (session.pending) return "pending";
  const messages = Array.isArray(session.messages) ? session.messages : [];
  const last = messages[messages.length - 1];
  if (!last || last.role !== "assistant") return "lost";
  return interruptedEvent(eventsOf(last)) ? "interrupted" : "complete";
}

/**
 * What the chat does with the bubble after a poll ended:
 *   "wait"        – keep it neutral (still "Thinking"); look again once the page is back
 *   "complete" / "interrupted" / "lost" – as recoveryVerdict, confirmed by the server
 *   "unconfirmed" – Home Assistant did not answer: a neutral note, looked at again later
 *   "drop"        – the chat is gone or another one is open: nothing to show here
 */
export function recoveryStep(result) {
  const kind = result?.kind;
  if (kind === "hidden" || kind === "stale") return "wait";
  if (kind === "gone") return "drop";
  if (kind === "gave_up") return "unconfirmed";
  const verdict = recoveryVerdict(result?.session);
  return verdict === "pending" || verdict === "unknown" ? "wait" : verdict;
}
