// Microphone capture for dictation via a Home Assistant speech-to-text engine.
//
// Records mono PCM with an AudioWorkletNode (pcm_worklet.js); only browsers without
// AudioWorklet (or where the module cannot load) use the deprecated ScriptProcessorNode.
// The result is always 16 kHz mono, which is what HA engines (Wyoming faster-whisper) take.

export const TARGET_RATE = 16000;
export const WORKLET_NAME = "ai-workspace-pcm";
// Below this RMS the whole recording counts as silence and is not sent to the engine.
export const SILENCE_RMS = 0.01;
// How long stop() waits for the worklet's last batch.
export const FLUSH_MS = 250;
const SCRIPT_BUFFER = 4096;

export function blockLevel(samples) {
  if (!samples?.length) return 0;
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) sum += samples[i] * samples[i];
  return Math.sqrt(sum / samples.length);
}

// RMS -> 0..1 for the mic button (speech is roughly 0.02..0.2 RMS).
export function levelToUi(rms) {
  const value = Math.sqrt(Math.max(0, Number(rms) || 0) / 0.2);
  return Math.min(1, value);
}

export function concatChunks(chunks) {
  const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const out = new Float32Array(length);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  return out;
}

// Downsampling averages each output window (simple low-pass against aliasing);
// upsampling interpolates linearly.
export function resamplePcm(input, fromRate, toRate = TARGET_RATE) {
  const from = Number(fromRate) || toRate;
  if (!input?.length) return new Float32Array(0);
  if (from === toRate) return Float32Array.from(input);
  const ratio = from / toRate;
  const length = Math.max(1, Math.round(input.length / ratio));
  const out = new Float32Array(length);
  if (ratio > 1) {
    for (let i = 0; i < length; i += 1) {
      const start = Math.floor(i * ratio);
      const end = Math.min(input.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
      let sum = 0;
      for (let j = start; j < end; j += 1) sum += input[j];
      out[i] = end > start ? sum / (end - start) : 0;
    }
  } else {
    for (let i = 0; i < length; i += 1) {
      const pos = i * ratio;
      const left = Math.floor(pos);
      const right = Math.min(input.length - 1, left + 1);
      const frac = pos - left;
      out[i] = input[left] * (1 - frac) + input[right] * frac;
    }
  }
  return out;
}

export function encodeWav(samples, sampleRate = TARGET_RATE) {
  const length = samples.length;
  const buffer = new ArrayBuffer(44 + length * 2);
  const view = new DataView(buffer);
  const write = (offset, text) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
  };
  write(0, "RIFF");
  view.setUint32(4, 36 + length * 2, true);
  write(8, "WAVE");
  write(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, "data");
  view.setUint32(40, length * 2, true);
  let offset = 44;
  for (let i = 0; i < length; i += 1) {
    const sample = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true);
    offset += 2;
  }
  return buffer;
}

// Nothing (or only silence) was recorded: no request to the engine.
export function worthSending(result) {
  return Boolean(result?.samples?.length) && Number(result.peak || 0) >= SILENCE_RMS;
}

export function canUseWorklet(ctx, Node = globalThis.AudioWorkletNode) {
  return Boolean(ctx?.audioWorklet && typeof ctx.audioWorklet.addModule === "function" && typeof Node === "function");
}

// Loads the worklet module once per AudioContext.
async function workletNode(ctx, url, Node) {
  await ctx.audioWorklet.addModule(url);
  return new Node(ctx, WORKLET_NAME, {
    numberOfInputs: 1,
    numberOfOutputs: 1,
    outputChannelCount: [1],
    channelCount: 1,
    channelCountMode: "explicit",
  });
}

// Starts recording from `source` (a MediaStreamAudioSourceNode of `ctx`).
// Returns { mode, stop(), cancel() }; stop() resolves to { samples, sampleRate, peak }
// with samples as 16 kHz mono Float32Array. onLevel(0..1) drives the mic level indicator.
export async function startPcmCapture({
  ctx,
  source,
  workletUrl,
  onLevel = () => {},
  WorkletNode = globalThis.AudioWorkletNode,
  setTimer = (fn, ms) => setTimeout(fn, ms),
} = {}) {
  const chunks = [];
  let peak = 0;
  let closed = false;
  const take = (samples, level) => {
    if (closed || !samples?.length) return;
    chunks.push(samples);
    const rms = level ?? blockLevel(samples);
    if (rms > peak) peak = rms;
    onLevel(levelToUi(rms));
  };

  let node = null;
  let mode = "script";
  if (workletUrl && canUseWorklet(ctx, WorkletNode)) {
    try {
      node = await workletNode(ctx, workletUrl, WorkletNode);
      mode = "worklet";
    } catch (_err) {
      node = null; // module blocked or unsupported: deprecated path below
    }
  }

  let flushed = null;
  if (node) {
    node.port.onmessage = (event) => {
      const data = event.data || {};
      if (data.type === "pcm") take(data.samples, data.level);
      else if (data.type === "flushed") flushed?.();
    };
  } else {
    node = ctx.createScriptProcessor(SCRIPT_BUFFER, 1, 1);
    node.onaudioprocess = (event) => {
      take(new Float32Array(event.inputBuffer.getChannelData(0)), undefined);
    };
  }
  // Muted path to the destination: some browsers only pull nodes that reach the output.
  const gain = ctx.createGain();
  gain.gain.value = 0;
  source.connect(node);
  node.connect(gain);
  gain.connect(ctx.destination);

  const teardown = () => {
    closed = true;
    try {
      source.disconnect();
    } catch (_err) {
      /* already gone */
    }
    try {
      node.disconnect();
      gain.disconnect();
    } catch (_err) {
      /* already gone */
    }
    if (mode === "worklet") {
      node.port.onmessage = null;
      try {
        node.port.close?.();
      } catch (_err) {
        /* ignore */
      }
    } else {
      node.onaudioprocess = null;
    }
    onLevel(0);
  };

  return {
    mode,
    async stop() {
      if (mode === "worklet" && !closed) {
        // The last batch (< 2048 frames) still sits in the worklet.
        await new Promise((resolve) => {
          flushed = resolve;
          setTimer(resolve, FLUSH_MS);
          try {
            node.port.postMessage({ type: "stop" });
          } catch (_err) {
            resolve();
          }
        });
      }
      teardown();
      const rate = Number(ctx.sampleRate) || TARGET_RATE;
      return { samples: resamplePcm(concatChunks(chunks), rate, TARGET_RATE), sampleRate: TARGET_RATE, peak };
    },
    cancel() {
      if (mode === "worklet" && !closed) {
        try {
          node.port.postMessage({ type: "stop" });
        } catch (_err) {
          /* ignore */
        }
      }
      teardown();
      chunks.length = 0;
    },
  };
}
