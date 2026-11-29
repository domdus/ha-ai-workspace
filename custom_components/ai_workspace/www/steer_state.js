/**
 * Steering in the chat: a message sent while a reply runs goes into that reply
 * (setting "Messages while a reply runs" = Steer). Home Assistant keeps the message
 * (steer.py) until the agent took it or, when the reply ended first, until a page sends it
 * as the next message. These helpers hold the browser's side: which chips to show and what
 * an event from the server means for them. Pure, so the tests run them without a page.
 */

export const BUSY_QUEUE = "queue";
export const BUSY_STEER = "steer";

export function busyModeOf(value) {
  return String(value || "").trim().toLowerCase() === BUSY_STEER ? BUSY_STEER : BUSY_QUEUE;
}

/** Steer only text into a reply that runs in a chat with an id; attachments always queue. */
export function shouldSteer({ mode, streaming, chatId, text, attachments } = {}) {
  return (
    busyModeOf(mode) === BUSY_STEER &&
    Boolean(streaming) &&
    Boolean(String(chatId || "").trim()) &&
    Boolean(String(text || "").trim()) &&
    !(attachments || []).length
  );
}

/** A queued steer message as a turn of the chat's queue: sent once with its id (steer_id). */
export function queuedSteerTurn(item) {
  return { text: String(item?.text || ""), attachments: [], steerId: String(item?.id || "") };
}

/** Adds server-queued messages that the queue does not hold yet. Returns how many were added. */
export function mergeQueuedSteers(queue, items) {
  let added = 0;
  for (const item of items || []) {
    if (!item || item.state !== "queued" || !item.id) continue;
    if (queue.some((turn) => turn && turn.steerId === item.id)) continue;
    queue.push(queuedSteerTurn(item));
    added += 1;
  }
  return added;
}

/**
 * The chips of steer messages that wait for the running reply, and the ones already
 * delivered (so a replayed event after a reload paints no second bubble).
 */
export function createSteerState() {
  return { pending: [], delivered: new Set() };
}

/**
 * One "steer" event (or a POST /steer answer) for the open chat. Returns what the page does:
 *   { kind: "pending" }                  chip "goes into this reply"
 *   { kind: "injected", id, text }       chip away, user bubble "steered in" (once)
 *   { kind: "queued", turn }             chip away, the turn joins the queue (once)
 *   { kind: "dropped" } / { kind: "none" }
 */
export function applySteer(state, queue, event) {
  const id = String(event?.id || "");
  const kind = String(event?.state || "");
  if (!id) return { kind: "none" };
  const at = state.pending.findIndex((item) => item.id === id);
  if (kind === "pending" || kind === "forwarding") {
    if (state.delivered.has(id) || at >= 0 || queue.some((turn) => turn?.steerId === id)) return { kind: "none" };
    state.pending.push({ id, text: String(event.text || "") });
    return { kind: "pending" };
  }
  const text = String(event.text || (at >= 0 ? state.pending[at].text : "") || "");
  if (at >= 0) state.pending.splice(at, 1);
  if (kind === "injected") {
    if (state.delivered.has(id)) return { kind: "none" };
    state.delivered.add(id);
    return { kind: "injected", id, text };
  }
  if (kind === "queued") {
    if (state.delivered.has(id) || queue.some((turn) => turn?.steerId === id)) return { kind: "none" };
    const turn = queuedSteerTurn({ id, text });
    queue.push(turn);
    return { kind: "queued", turn };
  }
  if (kind === "dropped") {
    const index = queue.findIndex((turn) => turn?.steerId === id);
    if (index >= 0) queue.splice(index, 1);
    return { kind: "dropped" };
  }
  return { kind: "none" };
}

/** GET /steer after a reload: pending chips back, queued messages into the queue. */
export function restoreSteers(state, queue, items) {
  state.pending = [];
  for (const item of items || []) {
    if (!item?.id) continue;
    if (item.state === "pending" || item.state === "forwarding") {
      if (!state.delivered.has(item.id)) state.pending.push({ id: item.id, text: String(item.text || "") });
    }
  }
  return mergeQueuedSteers(queue, items);
}

/** The ids a chat bubble carries when it was steered in (stored events of the user message). */
export function steeredId(events) {
  const mark = (events || []).find((event) => event && event.type === "steer");
  return mark ? String(mark.id || "") || "steer" : "";
}
