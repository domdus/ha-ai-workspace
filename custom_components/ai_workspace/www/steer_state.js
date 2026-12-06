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
 * The chips of steer messages that wait for the running reply, and the ids that are settled
 * (delivered, queued or removed), so a replayed or late event never brings a chip back.
 *
 * A chip's status:
 *   "sending"     this page's POST is on its way (no server id yet)
 *   "pending"     Home Assistant holds it for the reply's next step: the X takes it back
 *   "forwarding"  handed to the Runtime / engine: it can no longer be taken back (no X)
 * Delivered ("injected") or queued messages have no steer chip: the log bubble or the queue
 * item is their only representation.
 */
export function createSteerState() {
  return { pending: [], delivered: new Set(), settled: new Set() };
}

/** Only a message Home Assistant still holds for the next step can be withdrawn. */
export function canCancelSteer(item) {
  return Boolean(item) && item.status === "pending" && Boolean(item.id) && !String(item.id).startsWith("local-");
}

/** A chip of this page's own POST, before Home Assistant answered. */
export function localSteer(state, id, text) {
  const item = { id: String(id), text: String(text || ""), status: "sending", local: true };
  state.pending.push(item);
  return item;
}

function settledIds(state) {
  if (!state.settled) state.settled = new Set();
  return state.settled;
}

function removeChip(state, id, local) {
  const before = state.pending.length;
  state.pending = state.pending.filter((item) => item.id !== id && item !== local);
  return before !== state.pending.length;
}

/**
 * One "steer" event (or a POST /steer answer) for the open chat. Returns what the page does:
 *   { kind: "pending" }                  chip "goes into this reply" / "handed over"
 *   { kind: "injected", id, text }       chip away, user bubble "steered in" (once)
 *   { kind: "queued", turn }             chip away, the turn joins the queue (once)
 *   { kind: "dropped" } / { kind: "none" }
 * `changed` tells whether the chips changed (the page renders them again).
 */
export function applySteer(state, queue, event) {
  const id = String(event?.id || "");
  const kind = String(event?.state || "");
  if (!id) return { kind: "none", changed: false };
  const settled = settledIds(state);
  const at = state.pending.findIndex((item) => item.id === id);
  if (kind === "pending" || kind === "forwarding") {
    if (state.delivered.has(id) || settled.has(id) || queue.some((turn) => turn?.steerId === id)) {
      return { kind: "none", changed: false };
    }
    if (at >= 0) {
      // pending -> forwarding: handed over, the X goes away. Never back to pending.
      const item = state.pending[at];
      if (kind === "forwarding" && item.status !== "forwarding") {
        item.status = "forwarding";
        return { kind: "pending", changed: true };
      }
      return { kind: "none", changed: false };
    }
    const text = String(event.text || "");
    // This page's own message, announced on the stream before the POST answered: same chip.
    const own = state.pending.find((item) => item.local && item.status === "sending" && item.text === text);
    if (own) {
      own.id = id;
      own.local = false;
      own.status = kind;
      return { kind: "pending", changed: true };
    }
    state.pending.push({ id, text, status: kind });
    return { kind: "pending", changed: true };
  }
  const text = String(event.text || (at >= 0 ? state.pending[at].text : "") || "");
  const changed = at >= 0 ? removeChip(state, id) : false;
  if (kind === "injected") {
    settled.add(id);
    if (state.delivered.has(id)) return { kind: "none", changed };
    state.delivered.add(id);
    return { kind: "injected", id, text, changed: true };
  }
  if (kind === "queued") {
    if (state.delivered.has(id) || settled.has(id) || queue.some((turn) => turn?.steerId === id)) {
      settled.add(id);
      return { kind: "none", changed };
    }
    settled.add(id);
    const turn = queuedSteerTurn({ id, text });
    queue.push(turn);
    return { kind: "queued", turn, changed: true };
  }
  if (kind === "dropped") {
    settled.add(id);
    const index = queue.findIndex((turn) => turn?.steerId === id);
    if (index >= 0) queue.splice(index, 1);
    return { kind: "dropped", changed: changed || index >= 0 };
  }
  return { kind: "none", changed };
}

/**
 * This page's POST /steer answered (`answer` = { id, state } or null). The local chip goes away
 * or becomes the server's chip; an event that came first on the stream is not applied twice.
 * Returns applySteer's result, or { kind: "queue" } when the reply cannot take messages
 * (the page queues the text as before). `changed` is always true: the chips are rendered again.
 */
export function settleLocalSteer(state, queue, local, answer) {
  const id = String(answer?.id || "");
  const kind = String(answer?.state || "");
  const wasLocal = local.local !== false;
  if (wasLocal) removeChip(state, null, local);
  if (!id || !kind || kind === "queue") {
    if (!wasLocal) removeChip(state, local.id);
    return { kind: "queue", changed: true };
  }
  const result = applySteer(state, queue, { id, text: local.text, state: kind });
  return { ...result, changed: true };
}

/**
 * The user tapped a chip's X. Returns { forget: id } when Home Assistant must take it back
 * (only while it is pending there); otherwise the chip just goes away (it was handed over in
 * the meantime: its bubble or queue item follows from the server).
 */
export function cancelSteer(state, item) {
  removeChip(state, null, item);
  if (canCancelSteer(item)) {
    settledIds(state).add(item.id);
    return { forget: item.id };
  }
  if (item?.status === "sending") item.dropped = true;
  return { forget: "" };
}

/**
 * GET /steer after a reload or a chat switch: Home Assistant's list is the truth. Pending and
 * forwarding chips come back, queued messages join the queue, anything delivered or removed
 * (not listed, or settled here) gets no chip. This page's own "sending" chips stay.
 */
export function restoreSteers(state, queue, items) {
  const settled = settledIds(state);
  const own = state.pending.filter((item) => item.status === "sending");
  const restored = [];
  for (const item of items || []) {
    if (!item?.id) continue;
    if (item.state !== "pending" && item.state !== "forwarding") continue;
    if (state.delivered.has(item.id) || settled.has(item.id)) continue;
    if (restored.some((chip) => chip.id === item.id)) continue;
    restored.push({ id: item.id, text: String(item.text || ""), status: item.state });
  }
  state.pending = [...restored, ...own];
  return mergeQueuedSteers(queue, items);
}

/** A stored message was steered in (its bubble is in the log): never a chip for it again. */
export function markDelivered(state, id) {
  const key = String(id || "");
  if (!key || key === "steer") return;
  state.delivered.add(key);
  settledIds(state).add(key);
  removeChip(state, key);
}

/** The ids a chat bubble carries when it was steered in (stored events of the user message). */
export function steeredId(events) {
  const mark = (events || []).find((event) => event && event.type === "steer");
  return mark ? String(mark.id || "") || "steer" : "";
}

/**
 * Where the running reply was when a stored steered message went into it (events of the user
 * message, written by steer.py): { chars, tools, before } or null for older messages.
 */
export function steerAt(events) {
  const mark = (events || []).find((event) => event && event.type === "steer");
  const at = mark?.at;
  if (!at || typeof at !== "object") return null;
  const num = (value) => Math.max(0, Math.floor(Number(value) || 0));
  return { chars: num(at.chars), tools: num(at.tools), before: String(at.before || "") };
}

/** Events shown as tool steps (the rest — images, files, errors, "cut" — belong to the end). */
function isStep(event) {
  return Boolean(event) && !["image", "file", "error", "interrupted", "steer"].includes(event.type);
}

function cutText(text, at, from) {
  const before = at.before;
  if (before) {
    let best = -1;
    let index = text.indexOf(before, from);
    while (index >= 0) {
      const end = index + before.length;
      if (best < 0 || Math.abs(end - at.chars) < Math.abs(best - at.chars)) best = end;
      index = text.indexOf(before, index + 1);
    }
    if (best >= 0) return best;
  }
  return Math.min(Math.max(at.chars, from), text.length);
}

/**
 * One stored reply split at the points where steered messages went in (`positions`, in order).
 * Returns positions.length + 1 parts { text, events }: text and tool steps before the first
 * message, between the messages, and after the last one (with the reply's other events).
 */
export function turnSegments(content, events, positions) {
  const text = String(content || "");
  const all = events || [];
  const steps = all.filter(isStep);
  const parts = [];
  let char = 0;
  let step = 0;
  for (const at of positions || []) {
    const cut = cutText(text, at, char);
    const toolCut = Math.min(Math.max(at.tools, step), steps.length);
    parts.push({ text: text.slice(char, cut).trim(), events: steps.slice(step, toolCut) });
    char = cut;
    step = toolCut;
  }
  parts.push({
    text: text.slice(char).trim(),
    events: [...steps.slice(step), ...all.filter((event) => event && !isStep(event))],
  });
  return parts;
}

/**
 * The stored messages as the chat paints them. Steered messages with a position split the
 * reply that follows them: part (assistant, `part: true`, no action row), steered message,
 * ..., the rest of the reply. Older steered messages (no position) stay above the reply.
 * Items: { role, content, events, createdAt, part }.
 */
export function paintPlan(messages) {
  const list = messages || [];
  const plan = [];
  const item = (message, part = false) => ({
    id: message.id,
    role: message.role,
    content: message.content,
    events: message.events,
    createdAt: part ? "" : message.created_at,
    part,
  });
  for (let i = 0; i < list.length; i += 1) {
    const message = list[i];
    const at = message?.role === "user" ? steerAt(message.events) : null;
    if (!at) {
      plan.push(item(message));
      continue;
    }
    let end = i;
    while (end < list.length && list[end]?.role === "user" && steerAt(list[end].events)) end += 1;
    const reply = list[end];
    if (!reply || reply.role !== "assistant") {
      for (let k = i; k < end; k += 1) plan.push(item(list[k]));
      i = end - 1;
      continue;
    }
    const steered = list.slice(i, end);
    const parts = turnSegments(reply.content, reply.events, steered.map((m) => steerAt(m.events)));
    steered.forEach((m, k) => {
      const part = parts[k];
      if (part.text || part.events.length) {
        plan.push({ role: "assistant", content: part.text, events: part.events, createdAt: "", part: true });
      }
      plan.push(item(m));
    });
    const last = parts[parts.length - 1];
    plan.push({ ...item(reply), content: last.text, events: last.events });
    i = end;
  }
  return plan;
}

/** The whole reply text of a turn from its parts, in order (copy / read aloud). */
export function joinTurnText(texts) {
  return (texts || []).map((text) => String(text || "").trim()).filter(Boolean).join("\n\n");
}
