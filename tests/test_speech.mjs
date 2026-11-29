import {
  clipWatch,
  CLIP_STALL_MS,
  speakUiState,
  speakControlView,
  speakTapAction,
  takeSpeech,
  speechPlain,
  takePendingClip,
  speechTail,
  splitSpeechClip,
  MAX_CHARS,
  speakQueued,
  speakFinished,
} from "../custom_components/ai_workspace/www/speech.js";
import * as speechModule from "../custom_components/ai_workspace/www/speech.js";
import { readFileSync } from "node:fs";

function eq(actual, expected, label) {
  const left = JSON.stringify(actual);
  const right = JSON.stringify(expected);
  if (left !== right) throw new Error(`${label}: ${left} !== ${right}`);
}

eq(takeSpeech("Hi! I'm here.", false, true).pieces, ["Hi! I'm here."], "short greeting with a second sentence");
eq(takeSpeech("Hi there!", false, true).pieces, ["Hi there!"], "short flush");
eq(takeSpeech("You’re talking to OpenAI gpt-5.", false, true).pieces, ["You’re talking to OpenAI gpt-5."], "one sentence");
eq(takeSpeech("Hi!", false, false).rest, "Hi!", "hold a short opener until more text arrives");

const streamed = takeSpeech("Hello there. More text follows now.", false, true);
if (!streamed.pieces.join(" ").includes("More text follows now.")) {
  throw new Error("flush dropped the rest of the reply");
}

const two = takeSpeech(
  "The kitchen lights are already on. The hallway motion light is also on.",
  false,
  true,
);
if (two.pieces.length < 2) {
  throw new Error(`google-style chunking should emit sentences: ${JSON.stringify(two.pieces)}`);
}

const list = `Here are your automations:
- [Close balcony reminder](/config/automation/edit/close_balcony_reminder) — on
- [Evening living room lights](/config/automation/edit/evening_living_room) — on
- [Hallway motion light](/config/automation/edit/hallway_motion_light) — on`;
const firstLook = takeSpeech(
  "Ich suche in der Installation nach Bewässerung und dem heutigen Verlauf.",
  false,
  false,
  { heavy: true },
);
if (firstLook.pieces.length !== 1 || !firstLook.pieces[0].includes("Bewässerung")) {
  throw new Error(`heavy TTS should speak the first sentence immediately: ${JSON.stringify(firstLook)}`);
}

const listed = takeSpeech(list, false, true, { heavy: true });
eq(listed.pieces.length, 1, "heavy TTS keeps a short list as one clip");
if (!listed.pieces[0].includes("Here are your automations")) {
  throw new Error(`list intro missing: ${JSON.stringify(listed.pieces)}`);
}
eq(
  speechPlain(list).split("\n")[1],
  "Close balcony reminder — on",
  "plain speech drops markdown links",
);

const lightList = takeSpeech(list, false, true);
eq(lightList.pieces.length, 1, "google-style flush still speaks a list without sentence punctuation");

const steps = speechPlain("Here are the steps:\n1. Turn off the kitchen lights.\n2. Close the blinds\n3. Lock the door");
eq(steps, "Here are the steps:\n1. Turn off the kitchen lights.\n2. Close the blinds.\n3. Lock the door.", "numbered items keep 1. and end with a period");
for (const heavy of [false, true]) {
  const spoken = takeSpeech(steps, heavy, true).pieces;
  if (spoken.some((piece) => /^\d+\.$/.test(piece.trim()))) {
    throw new Error(`a list number was spoken on its own: ${JSON.stringify(spoken)}`);
  }
}
eq(takeSpeech("The kitchen is off. 2.", false, false).pieces.includes("2."), false, "hold a list number until its item arrives");

const p1 = "Ich mache 1.5.0b18 fertig — zuerst schaue ich, wie die letzten Betas rausgekommen sind.";
const p2 = "Ich schaue die Änderungen und den letzten Release-Ablauf an, dann kommt 1.5.0b18.";
const p3 =
  "Version, Changelog und Release kommen jetzt auf 1.5.0b18. Runtime bleibt b13, nur die Nummer zieht mit.";
const firstStatus = takeSpeech(p1, false, false, { heavy: true });
eq(firstStatus.pieces.length, 1, "first status paragraph speaks immediately");
if (!firstStatus.pieces[0].includes("1.5.0b18")) {
  throw new Error(`first status missing: ${JSON.stringify(firstStatus)}`);
}

const heldNext = takeSpeech(`\n\n${p2}`, true, false, { heavy: true });
eq(heldNext.pieces.length, 0, "second short paragraph waits while text may still grow");
if (!heldNext.rest.includes("Änderungen")) {
  throw new Error(`second paragraph should stay held: ${JSON.stringify(heldNext)}`);
}

const afterPause = takeSpeech(heldNext.rest, true, false, { heavy: true, pause: true });
eq(afterPause.pieces.length, 1, "thinking pause speaks the held paragraph");
if (!afterPause.pieces[0].includes("Änderungen")) {
  throw new Error(`pause should speak paragraph two: ${JSON.stringify(afterPause)}`);
}

const twoParas = takeSpeech(`${p2}\n\n${p3}`, true, false, { heavy: true });
if (twoParas.pieces.length !== 1 || !twoParas.pieces[0].includes("Änderungen")) {
  throw new Error(`blank line should speak the finished paragraph: ${JSON.stringify(twoParas)}`);
}
if (!twoParas.rest.includes("Changelog")) {
  throw new Error(`later paragraph stays held until it is complete: ${JSON.stringify(twoParas)}`);
}

const thirdPause = takeSpeech(twoParas.rest, true, false, { heavy: true, pause: true });
if (thirdPause.pieces.length !== 1 || !thirdPause.pieces[0].includes("Changelog")) {
  throw new Error(`pause should speak paragraph three: ${JSON.stringify(thirdPause)}`);
}

eq(takeSpeech("Hi!", false, false, { pause: true }).pieces, ["Hi!"], "pause speaks a short complete opener");
eq(takeSpeech("Hi!", false, false).rest, "Hi!", "without a pause the short opener still waits");

eq(takePendingClip([]), "", "empty pending yields no clip");
{
  const pending = ["Short one.", "Also short."];
  eq(takePendingClip(pending), "Short one.\nAlso short.", "prefetch bundles short paragraphs");
  eq(pending.length, 0, "bundling consumes pending");
}
{
  const first = "A".repeat(280);
  const second = "B".repeat(200);
  const pending = [first, second, "tail"];
  const clip = takePendingClip(pending);
  eq(clip, first, "prefetch stops once the clip reaches 280");
  eq(pending.join("|"), `${second}|tail`, "leftover stays queued");
}
{
  const a = "A".repeat(200);
  const b = "B".repeat(200);
  const pending = [a, b];
  const clip = takePendingClip(pending, { flush: true });
  eq(clip, `${a}\n${b}`, "flush packs remaining shorts into one clip");
  eq(pending.length, 0, "flush drains pending");
}
{
  const pending = [];
  eq(takePendingClip(pending, { flush: true }), "", "empty pending does not loop");
}

const p4 = "Syntax ist in Ordnung. Als Nächstes Commit, Tag und Release.";
const answer =
  "**1.5.0b26** ist raus: [Release](https://example.com/v1.5.0b26)\n\nNach einem HACS-Update kommt der erste Satz vor den Tools.";
const afterTools = takeSpeech(`\n\n${answer}`, true, false, { heavy: true, fresh: true });
if (!afterTools.pieces.length || !afterTools.pieces[0].includes("1.5.0b26")) {
  throw new Error(`text after tools should speak immediately: ${JSON.stringify(afterTools)}`);
}

{
  const wall = "wort ".repeat(900);
  const flushed = takeSpeech(wall, false, true, { heavy: true });
  if (!flushed.pieces.length) throw new Error("unpunctuated flush should still speak");
  if (flushed.pieces.some((piece) => speechPlain(piece).length > MAX_CHARS)) {
    throw new Error(`flush clip exceeded ${MAX_CHARS}: ${flushed.pieces.map((p) => speechPlain(p).length)}`);
  }
  if (!flushed.pieces.join(" ").includes("wort")) {
    throw new Error("flush split dropped the leftover words");
  }
  const light = takeSpeech(wall, false, true);
  if (light.pieces.some((piece) => speechPlain(piece).length > MAX_CHARS)) {
    throw new Error(`light flush clip exceeded ${MAX_CHARS}`);
  }
}

{
  const huge = "A".repeat(MAX_CHARS + 80);
  const parts = splitSpeechClip(huge);
  if (parts.length < 2) throw new Error(`hard split should cut a ${huge.length}-char token`);
  if (parts.some((piece) => speechPlain(piece).length > MAX_CHARS)) {
    throw new Error("hard split left an oversized clip");
  }
  eq(parts.join(""), huge, "hard split keeps every character");
}

{
  const para =
    "Lokal war beta noch auf 1.5.0b27. Der Pull ist ein Fast-forward auf 1.5.0b30.";
  const parts = splitSpeechClip(para, MAX_CHARS, speechPlain);
  eq(parts, [para], "measure returning the spoken string keeps a short paragraph whole");
  if (parts.some((piece) => piece.length === 1)) {
    throw new Error(`string measure must not split into letters: ${JSON.stringify(parts)}`);
  }
}

{
  const wall = "Hier die README der aktuellen Beta, zum Vorlesen. ".repeat(40);
  const parts = splitSpeechClip(wall, MAX_CHARS, speechPlain);
  if (parts.some((piece) => piece.length === 1)) {
    throw new Error(`string measure split a long reply into letters: ${JSON.stringify(parts.slice(0, 12))}`);
  }
  if (parts.some((piece) => speechPlain(piece).length > MAX_CHARS)) {
    throw new Error("string measure left an oversized clip");
  }
  if (parts.join("").replace(/\s+/g, "") !== wall.trim().replace(/\s+/g, "")) {
    throw new Error("string measure dropped spoken text");
  }
}

{
  const pending = ["A".repeat(MAX_CHARS + 40), "tail"];
  const clip = takePendingClip(pending);
  if (speechPlain(clip).length > MAX_CHARS) throw new Error("pending clip kept an oversized first item");
  if (!pending.length || !pending[pending.length - 1].includes("tail")) {
    throw new Error(`oversized split should keep the tail queued: ${JSON.stringify(pending)}`);
  }
}

eq(speechTail("", answer), answer, "nothing spoken yet yields the full answer");
eq(speechTail(p4, `${p4}\n\n${answer}`).includes("HACS-Update"), true, "prefix match yields the later answer");
eq(speechTail(`${p4}\n\n`, `${p4}\n\n${answer}`).includes("ist raus"), true, "trailing break still yields the later answer");
eq(speechTail(`${p1}\n\n${p2}\n\n${p4}`, answer).includes("ist raus"), true, "Cursor result without intro still speaks the answer");
eq(speechTail(`${p4}\n\n${answer}`, answer), "", "do not repeat an answer that was already streamed");

console.log("ok");

{
  const base = { now: 100000, startedAt: 90000, lastProgress: 100000, started: true, paused: false, ended: false, currentTime: 5, duration: 30 };
  const check = (patch, want, label) => {
    const got = clipWatch({ ...base, ...patch });
    if (got !== want) throw new Error(`clipWatch ${label}: ${got}`);
  };
  check({}, "wait", "playing");
  check({ ended: true }, "done", "ended");
  check({ currentTime: 29.9 }, "done", "reached the end without an ended event");
  // A user pause keeps the clip, however long it lasts.
  check({ paused: true, lastProgress: 0 }, "wait", "paused by the user");
  check({ lastProgress: base.now - CLIP_STALL_MS - 1 }, "done", "stalled while playing");
  // Unknown length (streamed audio): a long clip keeps playing as long as it makes progress.
  check({ duration: Infinity, currentTime: 70 }, "wait", "long clip of unknown length");
  check({ started: false, startedAt: base.now - 20000 }, "done", "never started");
  check({ started: false, startedAt: base.now - 2000, paused: true }, "wait", "still loading");
}

{
  // Paused by the browser (screen off, app switch) is a stall, not a user pause.
  const base = { now: 100000, startedAt: 90000, started: true, ended: false, currentTime: 5, duration: 30 };
  const stalled = clipWatch({ ...base, paused: true, userPaused: false, lastProgress: base.now - CLIP_STALL_MS - 1 });
  if (stalled !== "done") throw new Error(`clipWatch browser pause: ${stalled}`);
  const kept = clipWatch({ ...base, paused: true, userPaused: true, lastProgress: 0 });
  if (kept !== "wait") throw new Error(`clipWatch user pause: ${kept}`);
}

{
  // One read-aloud control: its state never sticks when nothing plays.
  eq(speakUiState({}), "idle", "nothing to read");
  eq(speakUiState({ queued: true }), "playing", "clips queued or loading");
  eq(speakUiState({ hasClip: true }), "playing", "clip playing");
  eq(speakUiState({ hasClip: true, paused: true }), "idle", "autoplay blocked / browser stopped the clip");
  eq(speakUiState({ hasClip: true, paused: true, userPaused: true }), "paused", "paused by the user");
  eq(speakUiState({ hasClip: true, paused: true, userPaused: true, queued: true }), "paused", "user pause wins over the queue");
  eq(speakUiState({ hasClip: true, ended: true, paused: true }), "idle", "clip ended");
  eq(speakUiState({ hasClip: true, error: true }), "idle", "clip failed");
  eq(speakUiState({ hasClip: true, error: true, paused: true, userPaused: true }), "idle", "failed clip shows no play control");
}

{
  // Pause between clips of a chunked queue: the next clip waits, the control shows resume.
  eq(speakUiState({ queued: true, held: true }), "paused", "held between clips");
  eq(speakUiState({ hasClip: true, paused: true, userPaused: true, held: true }), "paused", "held clip");
  eq(speakUiState({ held: true }), "idle", "nothing left to resume");
  eq(speakUiState({ hasClip: true, error: true, held: true }), "idle", "failed clip while held");
  // Single button look per state (no stop button).
  eq(JSON.stringify(speakControlView("idle")), JSON.stringify({ icon: "mdi:volume-high", label: "speak_reply", pressed: false }), "idle view");
  eq(JSON.stringify(speakControlView("playing")), JSON.stringify({ icon: "mdi:pause", label: "pause_reply", pressed: true }), "playing view");
  eq(JSON.stringify(speakControlView("paused")), JSON.stringify({ icon: "mdi:play", label: "resume_reply", pressed: true }), "paused view");
  // Taps: same reply pauses / resumes, another reply starts reading.
  eq(speakTapAction("playing", true), "pause", "tap while playing");
  eq(speakTapAction("paused", true), "resume", "tap while paused");
  eq(speakTapAction("idle", true), "speak", "tap when idle");
  eq(speakTapAction("playing", false), "speak", "other reply");
  // A held clip that never started does not time out (the watchdog keeps waiting).
  eq(clipWatch({ now: 60000, startedAt: 59000, lastProgress: 59000, started: false, paused: true, ended: false, currentTime: 0, duration: 3, userPaused: true }), "wait", "held clip waits");
}

{
  // Finished = nothing fetched, playing or queued, and no streamed text still to come.
  eq(speakFinished({}), true, "nothing left");
  eq(speakFinished({ busy: true }), false, "clip playing");
  eq(speakFinished({ pending: 1 }), false, "clip queued");
  eq(speakFinished({ inflight: 1 }), false, "clip loading");
  eq(speakFinished({ starting: true }), false, "read just started");
  eq(speakFinished({ awaitingText: true }), false, "auto read-aloud, turn still streaming");
  eq(speakQueued({ awaitingText: true }), true, "waiting for streamed text shows pause");
}

console.log("speak control ok");

// The read-aloud engine of chat.js, run as is against a fake <audio>: the reply's one
// button must go back to the speaker once the read is over (1.6.2b9 stayed on pause).
async function engineTests() {
  const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  const cut = (from, to) => {
    const a = chat.indexOf(from);
    const b = chat.indexOf(to, a);
    if (a < 0 || b < 0) throw new Error(`chat.js section not found: ${from}`);
    return chat.slice(a, b);
  };
  const source = [
    cut("  function speechState()", "  // Rollback/history button"),
    cut("  let replyAudio = null;", "  function lastAssistantText()"),
  ].join("\n");

  class FakeAudio extends EventTarget {
    constructor() {
      super();
      this.paused = true;
      this.ended = false;
      this.error = null;
      this.currentTime = 0;
      this.duration = NaN;
      this._src = "";
      this._timer = 0;
    }
    get src() {
      return this._src;
    }
    set src(value) {
      clearTimeout(this._timer);
      this._src = String(value || "");
      this.ended = false;
      this.currentTime = 0;
      this.duration = 0.03;
    }
    setAttribute() {}
    getAttribute(name) {
      return name === "src" && this._src ? this._src : null;
    }
    hasAttribute(name) {
      return name === "src" && Boolean(this._src);
    }
    removeAttribute(name) {
      if (name === "src") this._src = "";
    }
    load() {
      clearTimeout(this._timer);
      this.paused = true;
      queueMicrotask(() => this.dispatchEvent(new Event("emptied")));
    }
    fire(name) {
      this.dispatchEvent(new Event(name));
    }
    play() {
      if (!this._src) return Promise.reject(Object.assign(new Error("no src"), { name: "NotSupportedError" }));
      if (FakeAudio.block) return Promise.reject(Object.assign(new Error("blocked"), { name: "NotAllowedError" }));
      if (this.ended) this.currentTime = 0;
      this.ended = false;
      this.paused = false;
      setTimeout(() => {
        this.fire("play");
        this.fire("playing");
      }, 0);
      const left = Math.max(1, (this.duration - this.currentTime) * 1000);
      const started = Date.now();
      this._timer = setTimeout(() => {
        this.currentTime = this.duration;
        this.ended = true;
        this.paused = true;
        // As in browsers: pause, then ended, on the same element.
        this.fire("pause");
        this.fire("ended");
      }, left);
      this._started = started;
      return Promise.resolve();
    }
    pause() {
      if (this.paused) return;
      clearTimeout(this._timer);
      this.currentTime = Math.min(this.duration, this.currentTime + (Date.now() - this._started) / 1000);
      this.paused = true;
      setTimeout(() => this.fire("pause"), 0);
    }
  }

  const bubble = (id) => ({ id, isConnected: true, querySelector: () => null });
  const bubbles = [bubble("b1"), bubble("b2")];
  const env = {
    voice: { speak: true, tts: true, ttsHeavy: false, ttsNatural: true },
    streaming: false,
    shown: [],
  };
  const sandbox = {
    ...speechModule,
    Audio: FakeAudio,
    env,
    logEl: { querySelectorAll: () => bubbles },
    window: { setTimeout, clearTimeout, setInterval, clearInterval, isSecureContext: true },
    document: { hidden: false },
    navigator: {},
    URL: { createObjectURL: () => `blob:${Math.random()}`, revokeObjectURL() {} },
    apiFetch: async () => {
      await new Promise((r) => setTimeout(r, 2));
      return { ok: true, blob: async () => ({ size: 64 }) };
    },
  };
  const body = `
    const voice = env.voice;
    const API = "/api";
    let sessionId = "s", bannerEl = null, micNoticeTimer = 0, capture = null, captureStarting = false, captureTicket = 0, listening = false;
    function clearMicHelp() {}
    function setMicListening() {}
    function showMicHelp() {}
    function speechLanguage() { return "en"; }
    function syncCopyChat() {
      // Mirrors syncReplySpeakUi: settle first, then what the button of each reply shows.
      if (typeof settleSpeech === "function") settleSpeech();
      const state = speechState();
      const shown = speakTarget && state !== "idle" ? speakTarget.id + ":" + state : "idle";
      if (env.shown.at(-1) !== shown) env.shown.push(shown);
    }
    ${source}
    return {
      speakReply: (id, text) => speakReply(text, false, logEl.querySelectorAll().find((b) => b.id === id)),
      pause: () => pauseSpeech(),
      resume: () => resumeSpeech(),
      feed: (delta) => feedSpeech(delta),
      drain: (flush) => drainSpeech(flush),
      newTurn: () => resetSpeechTurn(),
      halt: () => haltSpeech(),
      state: () => speechState(),
      target: () => (speakTarget ? speakTarget.id : null),
      sync: () => syncCopyChat(),
    };
  `;
  const names = Object.keys(sandbox);
  // streaming is the chat's turn flag (a closure variable there); route it to env.
  const wrapped = new Function(
    ...names,
    body.replace("const voice = env.voice;", "const voice = env.voice; let liveStream = false;").replace(
      /\bstreaming\b(?![:=])/g,
      "env.streaming",
    ),
  );
  const api = wrapped(...names.map((n) => sandbox[n]));
  const settle = (ms) => new Promise((r) => setTimeout(r, ms));
  const until = async (fn, ms = 3000) => {
    const end = Date.now() + ms;
    while (!fn()) {
      if (Date.now() > end) return false;
      await settle(5);
    }
    return true;
  };
  const LONG = "The kitchen lights are already on. The hallway motion light is also on. The garage door is closed.";

  // Finished multi-chunk read by hand: pause while reading, speaker afterwards.
  env.shown.length = 0;
  await api.speakReply("b1", LONG);
  if (!(await until(() => env.shown.includes("b1:playing")))) throw new Error("multi-chunk never showed pause");
  if (!(await until(() => api.state() === "idle" && api.target() === null))) {
    throw new Error(`multi-chunk stayed ${api.state()} on ${api.target()}`);
  }
  eq(env.shown.at(-1), "idle", "multi-chunk read ends on the speaker");

  // Finished single clip.
  env.shown.length = 0;
  await api.speakReply("b1", "The kitchen lights are already on.");
  if (!(await until(() => env.shown.at(-1) === "idle" && env.shown.includes("b1:playing")))) {
    throw new Error(`single clip ended as ${JSON.stringify(env.shown)}`);
  }

  // Auto read-aloud: pause while the turn streams (also between clips), speaker after it ended.
  env.shown.length = 0;
  env.streaming = true;
  api.newTurn();
  api.feed("The kitchen lights are already on. ");
  api.feed("The hallway light is on. ");
  await settle(300);
  eq(api.state(), "playing", "auto read-aloud waits for more text while the turn streams");
  eq(api.target(), "b2", "auto read-aloud uses the live reply's button");
  api.feed("Done for today.");
  api.drain(true);
  env.streaming = false;
  api.sync();
  if (!(await until(() => api.state() === "idle" && api.target() === null && env.shown.at(-1) === "idle"))) {
    throw new Error(`auto read-aloud stayed ${api.state()}: ${JSON.stringify(env.shown)}`);
  }

  // Auto read-aloud, turn already over when the last clip ends.
  env.shown.length = 0;
  env.streaming = true;
  api.newTurn();
  api.feed(LONG);
  api.drain(true);
  env.streaming = false;
  if (!(await until(() => env.shown.at(-1) === "idle" && env.shown.includes("b2:playing")))) {
    throw new Error(`auto read after turn end: ${JSON.stringify(env.shown)}`);
  }

  // Pause and resume still work, and the read ends on the speaker.
  env.shown.length = 0;
  await api.speakReply("b2", LONG);
  await until(() => api.state() === "playing");
  await settle(10);
  api.pause();
  await settle(150);
  eq(api.state(), "paused", "paused read stays paused");
  eq(api.target(), "b2", "paused read keeps its reply");
  await api.resume();
  if (!(await until(() => env.shown.at(-1) === "idle"))) throw new Error(`resume never finished: ${JSON.stringify(env.shown)}`);
  if (!env.shown.includes("b2:paused")) throw new Error(`no pause shown: ${JSON.stringify(env.shown)}`);

  // Another reply takes over; blocked autoplay resets to the speaker.
  env.shown.length = 0;
  await api.speakReply("b1", LONG);
  await until(() => api.state() === "playing");
  await api.speakReply("b2", "Another reply here.");
  eq(api.target(), "b2", "switch to another reply");
  await until(() => env.shown.at(-1) === "idle");
  FakeAudio.block = true;
  await api.speakReply("b1", "The kitchen lights are already on.");
  if (!(await until(() => api.state() === "idle" && api.target() === null))) throw new Error("NotAllowedError kept the control");
  FakeAudio.block = false;
}

await engineTests();
console.log("read-aloud engine ok");
