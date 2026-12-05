// Queue order, drain reconciliation, queue persistence and the frontend/backend version check.
// Pure helpers (plus a small IndexedDB backend) so chat.js stays the only DOM owner.

/**
 * What a message the user sends does now.
 * "steer": into the running reply (steer mode, a turn runs);
 * "queue": appended at the end of the chat's queue (a turn runs, or prompts still wait: never overtakes);
 * "send": goes out now.
 */
export function routeSend({ busy = false, queueLength = 0, sending = false, steer = false } = {}) {
  if (busy) return steer ? "steer" : "queue";
  if (queueLength > 0 || sending) return "queue";
  return "send";
}

/** The queue item that goes out next, or null: a failed head stops the queue (strict FIFO). */
export function nextToDrain(queue) {
  const head = Array.isArray(queue) ? queue[0] : null;
  if (!head || head.failed) return null;
  return head;
}

/**
 * Whether the open chat's queue should go on now. `serverPending` is the server's turn state
 * (null = unknown). Safe to call from any trigger (done event, timer, visibility, reconnect):
 * it is false while something is already on its way.
 */
export function shouldDrain({ streaming = false, liveStream = false, sending = false, queue = [], serverPending = null } = {}) {
  if (sending || liveStream) return false;
  if (!nextToDrain(queue)) return false;
  if (serverPending === true) return false;
  // The stream's done may have been missed: the server saying "idle" ends the turn here too.
  if (streaming && serverPending !== false) return false;
  return true;
}

/** A failed queue item keeps its place, marked; retry clears the mark. */
export function markFailed(queue, item, error = "") {
  if (!item) return queue;
  item.failed = true;
  item.error = String(error || "");
  if (!queue.includes(item)) queue.unshift(item);
  return queue;
}

export function clearFailed(item) {
  if (item) {
    delete item.failed;
    delete item.error;
  }
  return item;
}

// --- Version ---

/** "?v=1.6.3b9" (module URL search) -> "1.6.3b9". */
export function frontendVersion(search) {
  try {
    return new URLSearchParams(String(search || "")).get("v") || "";
  } catch (_err) {
    return "";
  }
}

/** True only when both versions are known and differ. */
export function versionMismatch(frontend, backend) {
  const a = String(frontend || "").trim();
  const b = String(backend || "").trim();
  return Boolean(a && b && a !== b);
}

/** Reloading would interrupt the user: never automatic, and the button waits while this is true. */
export function reloadBlocked({ streaming = false, typing = false } = {}) {
  return Boolean(streaming || typing);
}

/** Cache-busting URL for the reload. */
export function bustedUrl(href, version, now = Date.now()) {
  const url = new URL(String(href));
  url.searchParams.set("aiw_v", `${version || ""}-${now}`);
  return url.toString();
}

// --- Persistence of queued prompts (incl. attachments) across reloads ---

const DB_NAME = "ai_workspace";
const STORE = "queues";

function cleanItem(item) {
  return {
    text: String(item?.text || ""),
    attachments: (item?.attachments || []).map((att) => ({ ...att })),
    ...(item?.steerId ? { steerId: item.steerId } : {}),
    ...(item?.failed ? { failed: true, error: String(item.error || "") } : {}),
  };
}

/** IndexedDB key/value backend; null where IndexedDB is not available. */
export function idbBackend(idb = globalThis.indexedDB) {
  if (!idb) return null;
  let opened = null;
  const db = () => {
    if (!opened) {
      opened = new Promise((resolve, reject) => {
        const request = idb.open(DB_NAME, 1);
        request.onupgradeneeded = () => request.result.createObjectStore(STORE);
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
    }
    return opened;
  };
  const run = (mode, fn) =>
    db().then(
      (handle) =>
        new Promise((resolve, reject) => {
          const tx = handle.transaction(STORE, mode);
          const request = fn(tx.objectStore(STORE));
          tx.oncomplete = () => resolve(request?.result);
          tx.onerror = () => reject(tx.error);
          tx.onabort = () => reject(tx.error);
        }),
    );
  return {
    get: (key) => run("readonly", (store) => store.get(key)),
    set: (key, value) => run("readwrite", (store) => store.put(value, key)),
    delete: (key) => run("readwrite", (store) => store.delete(key)),
  };
}

/** In-memory backend (tests, or browsers without IndexedDB: then `durable` is false). */
export function memoryBackend() {
  const map = new Map();
  return {
    memory: true,
    get: async (key) => structuredClone(map.get(key)),
    set: async (key, value) => {
      map.set(key, structuredClone(value));
    },
    delete: async (key) => {
      map.delete(key);
    },
  };
}

/**
 * Queue store per user + chat. `unsaved()` is true while the last write failed (or there is no
 * durable backend) and items wait: the page then warns before it is reloaded or closed.
 */
export function createQueueStore(backend, prefix = "q") {
  const durable = Boolean(backend && !backend.memory);
  const store = backend || memoryBackend();
  const failing = new Set();
  const waiting = new Set();
  const key = (chat) => `${prefix}:${chat || ""}`;
  return {
    async save(chat, items) {
      const k = key(chat);
      const list = (items || []).map(cleanItem);
      if (list.length) waiting.add(k);
      else waiting.delete(k);
      try {
        if (list.length) await store.set(k, list);
        else await store.delete(k);
        failing.delete(k);
        return true;
      } catch (_err) {
        failing.add(k);
        return false;
      }
    },
    async load(chat) {
      try {
        const list = await store.get(key(chat));
        return Array.isArray(list) ? list.map(cleanItem) : [];
      } catch (_err) {
        return [];
      }
    },
    async clear(chat) {
      return this.save(chat, []);
    },
    unsaved() {
      if (!waiting.size) return false;
      if (!durable) return true;
      return [...failing].some((k) => waiting.has(k));
    },
  };
}

/** Queue restored after a reload: stored items first (they are older), then any not stored yet. */
export function mergeRestored(current, stored) {
  const seen = new Set(current.map((item) => JSON.stringify(cleanItem(item))));
  const restored = stored.filter((item) => !seen.has(JSON.stringify(cleanItem(item))));
  current.unshift(...restored);
  return restored.length;
}
