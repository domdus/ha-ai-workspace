// Dictation fallback: browser dictation that cannot work (no Web Speech API, Brave, recognizer
// errors, no result) switches to recording for the Home Assistant STT engine; permission
// errors never do; the decision is remembered per browser; nothing refills after a send.
import { readFileSync } from "node:fs";
import { createDictation } from "../custom_components/ai_workspace/www/dictation.js";
import {
  FALLBACK_KEY,
  REMEMBER_MS,
  errorNeedsFallback,
  fallbackReason,
  forgetFallback,
  isBrave,
  isPermissionError,
  rememberFallback,
  rememberedFallback,
  takeHint,
} from "../custom_components/ai_workspace/www/stt_fallback.js";

let failed = 0;
function eq(actual, expected, label) {
  const left = JSON.stringify(actual);
  const right = JSON.stringify(expected);
  if (left !== right) {
    console.error(`FAIL: ${label}: ${left} !== ${right}`);
    failed += 1;
  }
}

function memoryStorage() {
  const data = new Map();
  return {
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => data.set(key, String(value)),
    removeItem: (key) => data.delete(key),
    data,
  };
}

class FakeRecognition {}
const engine = "stt.faster_whisper";

// 1. Why a browser skips its own recognizer.
{
  const storage = memoryStorage();
  const chrome = { userAgent: "Chrome" };
  const brave = { brave: { isBrave: () => Promise.resolve(true) } };
  eq(fallbackReason({ engine, Recognition: undefined, nav: chrome, storage }), "missing", "no Web Speech API -> fallback");
  eq(fallbackReason({ engine, Recognition: FakeRecognition, nav: brave, storage }), "brave", "Brave -> fallback");
  eq(isBrave(brave), true, "Brave detected via navigator.brave.isBrave");
  eq(isBrave({ brave: {} }), false, "a navigator.brave without isBrave is not Brave");
  eq(isBrave(chrome), false, "Chrome is not Brave");
  eq(fallbackReason({ engine, Recognition: FakeRecognition, nav: chrome, storage }), "", "working browser tries itself first");
  eq(fallbackReason({ engine: "", Recognition: undefined, nav: brave, storage }), "", "no HA engine -> no fallback");
}

// 2. Which recognizer errors switch, which do not.
{
  eq(errorNeedsFallback("network"), true, "network -> fallback");
  eq(errorNeedsFallback("service-not-allowed"), true, "service-not-allowed -> fallback");
  eq(errorNeedsFallback("language-not-supported"), true, "language-not-supported -> fallback");
  eq(errorNeedsFallback("not-allowed"), false, "permission denied is no fallback");
  eq(isPermissionError("not-allowed"), true, "not-allowed is a permission error");
  eq(errorNeedsFallback("no-speech"), false, "no-speech is no fallback");
  eq(errorNeedsFallback("aborted"), false, "aborted is no fallback");
  eq(errorNeedsFallback("audio-capture"), false, "no microphone is no fallback");
}

// 3. The decision is remembered per browser (and an error-based one expires after a week).
{
  const storage = memoryStorage();
  const now = 1_000_000_000;
  rememberFallback(storage, "network", now);
  eq(rememberedFallback(storage, now + 1000), "network", "remembered decision");
  eq(fallbackReason({ engine, Recognition: FakeRecognition, nav: {}, storage, now: now + 1000 }), "network", "next dictation goes straight to the fallback");
  eq(fallbackReason({ engine, Recognition: FakeRecognition, nav: {}, storage, now: now + REMEMBER_MS + 1 }), "", "after a week the browser is tried again");
  eq(storage.getItem(FALLBACK_KEY), null, "expired decision is dropped");
  rememberFallback(storage, "brave", now);
  forgetFallback(storage);
  eq(rememberedFallback(storage, now), "", "forget clears it");
  storage.setItem(FALLBACK_KEY, "{broken");
  eq(rememberedFallback(storage, now), "", "broken storage value is ignored");
  eq(rememberedFallback(null, now), "", "no storage at all");
}

// 4. The hint appears once per browser.
{
  const storage = memoryStorage();
  eq(takeHint(storage), true, "first time shows the hint");
  eq(takeHint(storage), false, "second time does not");
}

// 5. dictation.js: recognizer errors that mean "unavailable" end the session via onUnavailable.
const made = [];
class Rec {
  constructor() {
    made.push(this);
  }
  start() {}
  stop() {}
  abort() {
    this.aborted = true;
  }
  say(parts) {
    const results = parts.map(([transcript, isFinal]) => Object.assign([{ transcript }], { isFinal }));
    this.onresult?.({ results });
  }
}

function setup({ withFallback = true } = {}) {
  const box = { text: "", states: [], unavailable: [], blocked: 0, failed: 0, timers: [] };
  const d = createDictation({
    Recognition: Rec,
    getText: () => box.text,
    setText: (text) => {
      box.text = text;
    },
    onState: (active) => box.states.push(active),
    onBlocked: () => {
      box.blocked += 1;
    },
    onFail: () => {
      box.failed += 1;
    },
    unavailable: errorNeedsFallback,
    onUnavailable: withFallback ? (reason) => box.unavailable.push(reason) : null,
    noResultMs: 7000,
    setTimer: (fn, ms) => {
      box.timers.push({ fn, ms, live: true });
      return box.timers.length;
    },
    clearTimer: (id) => {
      if (box.timers[id - 1]) box.timers[id - 1].live = false;
    },
  });
  box.fire = () => box.timers.filter((timer) => timer.live).forEach((timer) => ((timer.live = false), timer.fn()));
  return { d, box };
}

{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  made[0].onerror({ error: "network" });
  eq(box.unavailable, ["network"], "Brave's network error -> onUnavailable");
  eq(d.listening, false, "browser session ended");
  eq(made[0].aborted, true, "recognizer aborted");
  eq(box.failed, 0, "no generic failure hint on top");
  made[0].say([["spät", true]]);
  eq(box.text, "", "nothing from the dead recognizer");
}

{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  made[0].onerror({ error: "not-allowed" });
  eq(box.unavailable, [], "permission denied does NOT switch to the fallback");
  eq(box.blocked, 1, "permission denied shows the permission hint");
  eq(d.listening, false, "and ends the session");
}

{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  made[0].onsoundstart();
  eq(box.timers.at(-1)?.ms, 7000, "watchdog armed once sound is heard");
  box.fire();
  eq(box.unavailable, ["no-result"], "sound but no result -> fallback");
  eq(d.listening, false, "session ended");
}

{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  made[0].onspeechstart();
  made[0].say([["hallo", false]]);
  box.fire();
  eq(box.unavailable, [], "a result disarms the watchdog");
  eq(d.listening, true, "dictation goes on");
  eq(box.text, "hallo ", "interim text shown");
}

{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  made[0].onerror({ error: "no-speech" });
  made[0].onsoundstart();
  box.fire();
  eq(box.unavailable, [], "no-speech proves the recognizer works; no fallback");
  eq(d.listening, true, "no-speech keeps listening");
}

{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  made[0].onsoundstart();
  d.cancel();
  box.fire();
  eq(box.unavailable, [], "sent before the watchdog fired: no fallback");
}

{
  made.length = 0;
  const { d, box } = setup({ withFallback: false });
  d.start();
  made[0].onsoundstart();
  eq(box.timers.length, 0, "no fallback engine: no watchdog");
  made[0].onerror({ error: "network" });
  eq(d.listening, false, "no fallback engine: an error just ends dictation as before");
}

// 6. chat.js wiring.
{
  const src = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  const start = src.slice(src.indexOf("  function startSpeech() {"), src.indexOf("  function startSpeech() {") + 400);
  eq(start.indexOf("useSttFallback()") > 0 && start.indexOf("useSttFallback()") < start.indexOf("!SpeechRecognitionAPI"), true, "fallback is checked before giving up on a missing API");
  eq(/onUnavailable: \(reason\) => \{[\s\S]{0,300}switchToSttFallback\(reason\);[\s\S]{0,200}startEngineSpeech\(\)/.test(src), true, "a failing recognizer switches and records right away");
  eq(/function switchToSttFallback[\s\S]{0,200}rememberFallback\(storage\(\), reason\)/.test(src), true, "switch is remembered per browser");
  eq(/takeHint\(storage\(\)\)/.test(src), true, "one-time hint");
  eq(/if \(capture\) finishEngineSpeech\(\);/.test(src), true, "mic tap while recording for HA ends that recording (both paths)");
  eq(/sttFallback: String\(body\.stt_fallback \|\| ""\)/.test(src), true, "fallback engine comes from /ui");
  const finish = src.slice(src.indexOf("async function finishEngineSpeech()"), src.indexOf("function showSttFailed()"));
  eq(/if \(!said \|\| epoch !== dictationEpoch\) return;/.test(finish), true, "fallback text is dropped once the message was sent (b20)");
  eq(/useSttFallback\(\) \{\s*if \(voice\.stt && voice\.stt !== "browser"\) return false;/.test(src), true, "a chosen HA engine is not affected");
}

if (failed) {
  console.error(`${failed} stt fallback check(s) failed`);
  process.exit(1);
}
console.log("stt fallback ok");
