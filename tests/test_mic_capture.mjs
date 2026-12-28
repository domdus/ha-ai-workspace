// Dictation via an HA speech engine records with an AudioWorkletNode (pcm_worklet.js) and
// falls back to the deprecated ScriptProcessorNode only without AudioWorklet; the result is
// always 16 kHz mono PCM, with a level indicator, silence skip and cancel.
import { readFileSync } from "node:fs";
import {
  FLUSH_MS,
  SILENCE_RMS,
  TARGET_RATE,
  WORKLET_NAME,
  blockLevel,
  canUseWorklet,
  encodeWav,
  levelToUi,
  resamplePcm,
  startPcmCapture,
  worthSending,
} from "../custom_components/ai_workspace/www/mic_capture.js";

let failed = 0;
function eq(actual, expected, label) {
  const left = JSON.stringify(actual);
  const right = JSON.stringify(expected);
  if (left !== right) {
    console.error(`FAIL: ${label}: ${left} !== ${right}`);
    failed += 1;
  }
}
const near = (a, b, eps = 1e-4) => Math.abs(a - b) < eps;

function fakeNode(name) {
  return {
    name,
    links: [],
    disconnected: false,
    connect(target) {
      this.links.push(target);
    },
    disconnect() {
      this.disconnected = true;
    },
  };
}

function fakeCtx({ sampleRate = 48000, worklet = true, addModuleFails = false } = {}) {
  const ctx = {
    sampleRate,
    destination: fakeNode("destination"),
    modules: [],
    scriptProcessors: [],
    createGain() {
      const node = fakeNode("gain");
      node.gain = { value: 1 };
      return node;
    },
    createScriptProcessor(size, inputs, outputs) {
      const node = fakeNode("script");
      node.args = [size, inputs, outputs];
      ctx.scriptProcessors.push(node);
      return node;
    },
  };
  if (worklet) {
    ctx.audioWorklet = {
      addModule: async (url) => {
        if (addModuleFails) throw new Error("blocked");
        ctx.modules.push(url);
      },
    };
  }
  return ctx;
}

const made = [];
class FakeWorkletNode {
  constructor(ctx, name, options) {
    Object.assign(this, fakeNode("worklet"));
    this.ctx = ctx;
    this.processor = name;
    this.options = options;
    this.sent = [];
    this.port = {
      onmessage: null,
      closed: false,
      postMessage: (msg) => {
        this.sent.push(msg);
        // Like the real worklet: answer a stop with the remainder, then "flushed".
        if (msg.type === "stop" && this.autoFlush) {
          queueMicrotask(() => {
            this.port.onmessage?.({ data: { type: "pcm", samples: new Float32Array(this.autoFlush), level: 0.5 } });
            this.port.onmessage?.({ data: { type: "flushed" } });
          });
        }
      },
      close: () => {
        this.port.closed = true;
      },
    };
    made.push(this);
  }
}

// 1. Resampling to 16 kHz.
{
  const same = resamplePcm(Float32Array.from([0.1, 0.2, 0.3]), 16000, 16000);
  eq(Array.from(same).map((v) => Math.round(v * 10) / 10), [0.1, 0.2, 0.3], "16 kHz stays as is");
  const down = resamplePcm(new Float32Array(48000).fill(0.25), 48000, 16000);
  eq(down.length, 16000, "1 s at 48 kHz -> 16000 samples");
  eq(down.every((v) => near(v, 0.25)), true, "constant level survives downsampling");
  const alt = new Float32Array(4800);
  for (let i = 0; i < alt.length; i += 1) alt[i] = i % 3 === 0 ? 1 : -0.5;
  const avg = resamplePcm(alt, 48000, 16000);
  eq(avg.every((v) => near(v, 0)), true, "downsampling averages each window (no aliasing of 16 kHz tones)");
  eq(resamplePcm(new Float32Array(44100), 44100, 16000).length, 16000, "44.1 kHz -> 16 kHz length");
  const up = resamplePcm(Float32Array.from([0, 1]), 8000, 16000);
  eq(up.length, 4, "8 kHz upsampled to twice the length");
  eq(near(up[1], 0.5), true, "upsampling interpolates linearly");
  eq(resamplePcm(new Float32Array(0), 48000).length, 0, "empty stays empty");
}

// 2. Level, silence, WAV.
{
  eq(blockLevel(new Float32Array(10)), 0, "silence has level 0");
  eq(near(blockLevel(new Float32Array(10).fill(0.5)), 0.5), true, "RMS of a constant");
  eq(levelToUi(0), 0, "UI level 0");
  eq(levelToUi(1), 1, "UI level capped at 1");
  eq(levelToUi(0.05) > 0 && levelToUi(0.05) < 1, true, "speech shows a partial level");
  eq(worthSending({ samples: new Float32Array(100), peak: SILENCE_RMS / 2 }), false, "only silence: not sent");
  eq(worthSending({ samples: new Float32Array(0), peak: 1 }), false, "nothing recorded: not sent");
  eq(worthSending({ samples: new Float32Array(100), peak: 0.1 }), true, "speech: sent");
  const wav = new DataView(encodeWav(Float32Array.from([0, 1, -1]), 16000));
  eq(wav.byteLength, 44 + 6, "WAV size");
  eq(wav.getUint16(22, true), 1, "mono");
  eq(wav.getUint32(24, true), 16000, "16 kHz header");
  eq(wav.getUint16(34, true), 16, "16-bit");
  eq([wav.getInt16(44, true), wav.getInt16(46, true), wav.getInt16(48, true)], [0, 32767, -32768], "PCM samples");
}

// 3. Worklet path.
{
  made.length = 0;
  const ctx = fakeCtx({ sampleRate: 48000 });
  const source = fakeNode("source");
  const levels = [];
  eq(canUseWorklet(ctx, FakeWorkletNode), true, "worklet available");
  const rec = await startPcmCapture({ ctx, source, workletUrl: "/ai_workspace/static/pcm_worklet.js?v=1", onLevel: (v) => levels.push(v), WorkletNode: FakeWorkletNode });
  eq(rec.mode, "worklet", "AudioWorklet is used when available");
  eq(ctx.modules, ["/ai_workspace/static/pcm_worklet.js?v=1"], "module loaded from the static path");
  eq(ctx.scriptProcessors.length, 0, "no ScriptProcessorNode on the worklet path");
  const node = made[0];
  eq(node.processor, WORKLET_NAME, "registered processor name");
  eq(node.options.channelCount, 1, "mono input");
  eq(source.links[0] === node, true, "mic source feeds the worklet");
  eq(node.links[0].gain.value, 0, "worklet output is muted");
  node.port.onmessage({ data: { type: "pcm", samples: new Float32Array(48000).fill(0.2), level: 0.2 } });
  eq(levels.length, 1, "level reported per batch");
  eq(near(levels[0], 1), true, "loud batch -> full level");
  node.autoFlush = 4800;
  const result = await rec.stop();
  eq(node.sent.map((m) => m.type), ["stop"], "stop asks the worklet for its last batch");
  eq(result.sampleRate, TARGET_RATE, "result is 16 kHz");
  eq(result.samples.length, 16000 + 1600, "48 kHz input (incl. flushed tail) resampled to 16 kHz");
  eq(near(result.peak, 0.5), true, "peak level tracked");
  eq(source.disconnected && node.disconnected && node.port.closed, true, "graph torn down after stop");
  eq(node.port.onmessage, null, "no more messages after stop");
  eq(levels[levels.length - 1], 0, "level indicator reset on stop");
}

// 3b. Worklet that never answers the flush: stop still resolves after FLUSH_MS.
{
  made.length = 0;
  const ctx = fakeCtx({ sampleRate: 16000 });
  const timers = [];
  const rec = await startPcmCapture({
    ctx,
    source: fakeNode("source"),
    workletUrl: "pcm_worklet.js",
    WorkletNode: FakeWorkletNode,
    setTimer: (fn, ms) => timers.push([fn, ms]),
  });
  made[0].port.onmessage({ data: { type: "pcm", samples: new Float32Array(160).fill(0.1), level: 0.1 } });
  const pending = rec.stop();
  eq(timers[0]?.[1], FLUSH_MS, "flush has a timeout");
  timers[0][0]();
  const result = await pending;
  eq(result.samples.length, 160, "16 kHz context: samples kept as recorded");
}

// 3c. Cancel drops everything (sent / chat switched: no refill, no request).
{
  made.length = 0;
  const ctx = fakeCtx();
  const source = fakeNode("source");
  const rec = await startPcmCapture({ ctx, source, workletUrl: "pcm_worklet.js", WorkletNode: FakeWorkletNode });
  const node = made[0];
  node.port.onmessage({ data: { type: "pcm", samples: new Float32Array(100).fill(0.3), level: 0.3 } });
  rec.cancel();
  eq(node.sent.map((m) => m.type), ["stop"], "cancel stops the worklet");
  eq(source.disconnected && node.disconnected, true, "cancel tears the graph down");
  eq(node.port.onmessage, null, "late batches after cancel are ignored");
}

// 4. Fallback path: no AudioWorklet, or the module cannot load.
for (const [label, opts, Node] of [
  ["no audioWorklet", { worklet: false }, FakeWorkletNode],
  ["no AudioWorkletNode", {}, undefined],
  ["addModule rejected (CSP/WebView)", { addModuleFails: true }, FakeWorkletNode],
]) {
  made.length = 0;
  const ctx = fakeCtx({ sampleRate: 48000, ...opts });
  const source = fakeNode("source");
  const levels = [];
  const rec = await startPcmCapture({ ctx, source, workletUrl: "pcm_worklet.js", onLevel: (v) => levels.push(v), WorkletNode: Node });
  eq(rec.mode, "script", `${label}: ScriptProcessorNode fallback`);
  eq(made.length, 0, `${label}: no worklet node`);
  const proc = ctx.scriptProcessors[0];
  eq(proc.args, [4096, 1, 1], `${label}: mono script processor`);
  eq(source.links[0] === proc, true, `${label}: mic feeds the processor`);
  const block = new Float32Array(4800).fill(0.1);
  proc.onaudioprocess({ inputBuffer: { getChannelData: () => block } });
  block.fill(0); // the browser reuses its buffer: the recorder must have copied it
  eq(levels.length, 1, `${label}: level reported`);
  const result = await rec.stop();
  eq(result.samples.length, 1600, `${label}: resampled to 16 kHz`);
  eq(near(result.samples[0], 0.1), true, `${label}: samples copied, not referenced`);
  eq(proc.onaudioprocess, null, `${label}: handler removed on stop`);
}

// 5. The worklet processor itself.
{
  const registered = {};
  globalThis.AudioWorkletProcessor = class {
    constructor() {
      this.port = { posted: [], postMessage: (msg) => this.port.posted.push(msg), onmessage: null };
    }
  };
  globalThis.registerProcessor = (name, cls) => {
    registered[name] = cls;
  };
  await import("../custom_components/ai_workspace/www/pcm_worklet.js");
  const Proc = registered[WORKLET_NAME];
  eq(typeof Proc, "function", "worklet registers the processor name mic_capture.js uses");
  const proc = new Proc();
  const quantum = new Float32Array(128).fill(0.5);
  for (let i = 0; i < 20; i += 1) eq(proc.process([[quantum]]), true, "keeps running");
  eq(proc.port.posted.length, 1, "posts in batches (2048 frames), not per 128-frame quantum");
  eq(proc.port.posted[0].samples.length, 2048, "batch size");
  eq(near(proc.port.posted[0].level, 0.5), true, "batch carries its RMS level");
  eq(proc.process([[]]), true, "no input (muted track) is fine");
  proc.port.onmessage({ data: { type: "stop" } });
  eq(proc.port.posted.map((m) => m.type), ["pcm", "pcm", "flushed"], "stop posts the remainder, then flushed");
  eq(proc.port.posted[1].samples.length, 20 * 128 - 2048, "remainder size");
  eq(proc.process([[quantum]]), false, "processor ends after stop");
}

// 6. chat.js wiring.
{
  const src = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  const start = src.slice(src.indexOf("async function startEngineSpeech()"), src.indexOf("async function finishEngineSpeech()"));
  eq(/createScriptProcessor/.test(src), false, "chat.js no longer creates a ScriptProcessorNode itself");
  eq(/const PCM_WORKLET_URL = new URL\(`\.\/pcm_worklet\.js\$\{CACHE\}`, import\.meta\.url\)\.href;/.test(src), true, "worklet URL is relative to chat.js (static path, ingress-safe, no Blob URL)");
  eq(/startPcmCapture\(\{[\s\S]{0,200}workletUrl: PCM_WORKLET_URL/.test(start), true, "worklet URL passed to the recorder");
  eq(/onLevel: setMicLevel/.test(start), true, "level indicator wired");
  eq(/const recorder = await startPcmCapture[\s\S]{0,400}if \(ticket !== captureTicket\) \{[\s\S]{0,200}recorder\.cancel\(\)/.test(start), true, "stop/send while the worklet loads cancels the recording");
  const stop = src.slice(src.indexOf("function stopSpeech("), src.indexOf("function clearMicHelp()"));
  eq(/active\?\.cancel\(\);/.test(stop), true, "abandoned recordings are cancelled, never transcribed");
  const finish = src.slice(src.indexOf("async function finishEngineSpeech()"), src.indexOf("function showSttFailed()"));
  eq(/if \(!wav\) return;/.test(finish) && finish.indexOf("if (!wav) return;") < finish.indexOf("apiFetch("), true, "silence: no STT request");
  eq(/if \(!said \|\| epoch !== dictationEpoch\) return;/.test(finish), true, "b20 no-refill guard kept");
  const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
  eq(/\.mic\.listening \{[^}]*var\(--mic-level/.test(css), true, "mic button shows the level");
}

if (failed) {
  console.error(`${failed} mic capture check(s) failed`);
  process.exit(1);
}
console.log("mic capture ok");
