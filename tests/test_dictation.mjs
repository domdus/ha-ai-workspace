// Dictation must never refill the composer after the text was sent: late `result` / `end`
// events (Android delivers the final words after stop()) of an ended session are ignored.
import { readFileSync } from "node:fs";
import { createDictation, joinSpoken } from "../custom_components/ai_workspace/www/dictation.js";

let failed = 0;
function eq(actual, expected, label) {
  const left = JSON.stringify(actual);
  const right = JSON.stringify(expected);
  if (left !== right) {
    console.error(`FAIL: ${label}: ${left} !== ${right}`);
    failed += 1;
  }
}

const made = [];
class FakeRecognition {
  constructor() {
    this.calls = [];
    made.push(this);
  }
  start() {
    this.calls.push("start");
  }
  stop() {
    this.calls.push("stop");
  }
  abort() {
    this.calls.push("abort");
  }
  // What a browser does: the handler that was registered when the event fires.
  say(parts) {
    const results = parts.map(([transcript, isFinal]) => Object.assign([{ transcript }], { isFinal }));
    this.onresult?.({ results });
  }
  end() {
    this.onend?.();
  }
}

function setup(initial = "") {
  const box = { text: initial, states: [] };
  const d = createDictation({
    Recognition: FakeRecognition,
    getText: () => box.text,
    setText: (text) => {
      box.text = text;
    },
    onState: (active) => box.states.push(active),
  });
  // Mirrors the composer submit: read the field, end the dictation for good, clear the field.
  box.send = () => {
    const sent = box.text.trim();
    d.cancel();
    box.text = "";
    return sent;
  };
  return { d, box };
}

eq(joinSpoken("", "ja bitte", ""), "ja bitte", "join finals");
eq(joinSpoken("Hallo", "ja", "bitte"), "Hallo ja bitte ", "join with interim keeps a trailing space");

// 1. The reported bug: send while the recognizer still delivers the final result.
{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  const rec = made[0];
  rec.say([["ja bitte entfernen", false]]);
  eq(box.text, "ja bitte entfernen ", "interim shows in the field");
  const sent = box.send();
  eq(sent, "ja bitte entfernen", "what was in the field is sent");
  eq(rec.calls.includes("abort"), true, "send aborts the recognizer");
  // Late events of the old session, also through a handler reference kept by the browser.
  rec.say([["ja bitte entfernen", true]]);
  rec.end();
  eq(box.text, "", "late final result after send does not refill the field");
  eq(rec.calls.filter((c) => c === "start").length, 1, "no restart after send");
  eq(d.listening, false, "not listening after send");
  eq(box.states, [true, false], "mic state reset on send");
}

// 2. Handlers captured before send (some engines call the captured function) stay inert.
{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  const rec = made[0];
  const onresult = rec.onresult;
  const onend = rec.onend;
  rec.say([["erste", true], ["zwei", false]]);
  box.send();
  onresult({ results: [Object.assign([{ transcript: "erste zwei" }], { isFinal: true })] });
  onend();
  eq(box.text, "", "captured handlers of the old session are ignored");
  eq(rec.calls.filter((c) => c === "start").length, 1, "captured onend does not restart");
}

// 3. A new dictation after send works normally and does not see the old text.
{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  made[0].say([["alt", true]]);
  box.send();
  d.start();
  eq(made.length, 2, "new session gets a fresh recognizer");
  eq(d.listening, true, "listening again");
  made[0].say([["alt", true]]);
  eq(box.text, "", "old session still ignored while the new one runs");
  made[1].say([["neu", false]]);
  eq(box.text, "neu ", "new session writes");
  made[1].say([["neu text", true]]);
  eq(box.text, "neu text", "new session final");
}

// 4. Manual mic stop keeps the final words that arrive after stop().
{
  made.length = 0;
  const { d, box } = setup("Hallo");
  d.start();
  const rec = made[0];
  rec.say([["wie geht", false]]);
  d.stop();
  eq(rec.calls.at(-1), "stop", "mic stop uses stop()");
  eq(d.listening, false, "mic state off after stop");
  rec.say([["wie geht es", true]]);
  eq(box.text, "Hallo wie geht es", "final result after manual stop completes the text");
  rec.end();
  rec.say([["noch mehr", true]]);
  eq(box.text, "Hallo wie geht es", "nothing after the session ended");
  eq(rec.calls.filter((c) => c === "start").length, 1, "no restart after manual stop");
}

// 5. Stop with the mic, then send before the final result arrives: still no refill.
{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  const rec = made[0];
  rec.say([["ja bitte", false]]);
  d.stop();
  const sent = box.send();
  eq(sent, "ja bitte", "sent text");
  rec.say([["ja bitte entfernen", true]]);
  rec.end();
  eq(box.text, "", "draining final dropped once sent");
}

// 6. Android restarts continuous recognition: earlier words stay, nothing doubles.
{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  const rec = made[0];
  rec.say([["eins", true]]);
  rec.end();
  eq(rec.calls.filter((c) => c === "start").length, 2, "restart while listening");
  rec.say([["zwei", true]]);
  eq(box.text, "eins zwei", "text from before the restart is kept");
  box.send();
  rec.say([["drei", true]]);
  eq(box.text, "", "no refill after send across a restart");
}

// 7. Error ends the session and resets the mic state.
{
  made.length = 0;
  const { d, box } = setup();
  d.start();
  made[0].onerror({ error: "network" });
  eq(d.listening, false, "error stops listening");
  eq(box.states.at(-1), false, "mic state reset on error");
  made[0].say([["spät", true]]);
  eq(box.text, "", "results after an error are ignored");
}

// chat.js: every send path ends the dictation for good, before any wait.
{
  const src = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  const submit = src.slice(src.indexOf('form.addEventListener("submit"'));
  const taken = submit.indexOf("text = messageEl.value.trim();");
  const discard = submit.indexOf("stopSpeech({ discard: true });");
  const firstWait = submit.indexOf("await sessionLoad");
  eq(taken > 0 && discard > taken && discard < firstWait, true, "submit discards dictation right after reading the field");
  const queue = src.slice(src.indexOf("function queueTurn("), src.indexOf("function queueTurn(") + 600);
  eq(queue.includes("stopSpeech({ discard: true })"), true, "queued prompt discards dictation");
  const steer = src.slice(src.indexOf("async function steerTurn("), src.indexOf("async function steerTurn(") + 600);
  eq(steer.includes("stopSpeech({ discard: true })"), true, "steered prompt discards dictation");
  eq(/epoch !== dictationEpoch/.test(src), true, "engine STT result dropped once sent");
  eq(/recognition\.onresult/.test(src), false, "no unguarded recognizer handlers left in chat.js");
}

if (failed) {
  console.error(`${failed} dictation check(s) failed`);
  process.exit(1);
}
console.log("dictation ok");
