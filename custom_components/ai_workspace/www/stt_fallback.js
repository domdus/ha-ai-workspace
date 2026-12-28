// Dictation fallback: when the browser cannot dictate (no Web Speech API, Brave without a
// speech backend, recognition errors like "network"), the chat records the microphone and
// sends it to the Home Assistant speech-to-text engine (e.g. stt.faster_whisper) instead.
//
// The decision is remembered per browser (localStorage), so the next dictation goes straight
// to the fallback. Microphone permission errors are never a reason to switch.

export const FALLBACK_KEY = "ai_workspace_stt_fallback";
export const HINT_KEY = "ai_workspace_stt_fallback_hint";
// A decision made from a recognition error is retried after a week (a one-off network
// outage on a phone must not switch its browser dictation off for good).
export const REMEMBER_MS = 7 * 24 * 60 * 60 * 1000;
// Sound was heard but the browser recognizer delivered nothing in this time: it is not working.
export const NO_RESULT_MS = 7000;

// SpeechRecognition error codes that mean "this browser has no working recognizer".
const UNAVAILABLE = new Set(["network", "service-not-allowed", "language-not-supported"]);
// The user (or the site settings) blocked the microphone: show the permission hint instead.
const PERMISSION = new Set(["not-allowed"]);

export function errorNeedsFallback(code) {
  return UNAVAILABLE.has(String(code || ""));
}

export function isPermissionError(code) {
  return PERMISSION.has(String(code || ""));
}

// Brave ships SpeechRecognition but has no Google speech backend behind it.
export function isBrave(nav) {
  return Boolean(nav?.brave && typeof nav.brave.isBrave === "function");
}

function readStored(storage) {
  try {
    const raw = storage?.getItem(FALLBACK_KEY);
    if (!raw) return null;
    const value = JSON.parse(raw);
    return value && typeof value === "object" ? value : null;
  } catch (_err) {
    return null;
  }
}

export function rememberFallback(storage, reason, now = Date.now()) {
  try {
    storage?.setItem(FALLBACK_KEY, JSON.stringify({ reason: String(reason || "error"), at: now }));
  } catch (_err) {
    /* private mode: decide again next time */
  }
}

export function forgetFallback(storage) {
  try {
    storage?.removeItem(FALLBACK_KEY);
  } catch (_err) {
    /* ignore */
  }
}

export function rememberedFallback(storage, now = Date.now()) {
  const stored = readStored(storage);
  if (!stored) return "";
  const at = Number(stored.at) || 0;
  if (!at || now - at > REMEMBER_MS) {
    forgetFallback(storage);
    return "";
  }
  return String(stored.reason || "error");
}

// Why this browser should skip its own recognizer right away ("" = try the browser first).
// engine: the HA fallback engine the server offers ("" = no fallback, keep the browser path).
export function fallbackReason({ engine, Recognition, nav, storage, now = Date.now() } = {}) {
  if (!engine) return "";
  if (!Recognition) return "missing";
  if (isBrave(nav)) return "brave";
  return rememberedFallback(storage, now);
}

// The "Browser dictation unavailable – using …" hint appears once per browser.
export function takeHint(storage) {
  try {
    if (storage?.getItem(HINT_KEY)) return false;
    storage?.setItem(HINT_KEY, "1");
  } catch (_err) {
    /* storage blocked: still show it this once */
  }
  return true;
}
