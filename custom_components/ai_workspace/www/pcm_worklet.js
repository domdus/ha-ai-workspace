// AudioWorklet processor for dictation via a Home Assistant speech-to-text engine
// (replaces the deprecated ScriptProcessorNode). Loaded by mic_capture.js from the
// integration's static path, same origin as the chat (no Blob URL: works with HA's CSP,
// ingress paths and the Android app WebView).
//
// It copies the mono input into batches and posts them (plus their RMS level) to the main
// thread; resampling to 16 kHz happens there. "flush" posts what is left, then "flushed".
// Self-contained on purpose: no imports inside the worklet scope.

const BATCH = 2048;

class AiWorkspacePcm extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Float32Array(BATCH);
    this.len = 0;
    this.sum = 0;
    this.done = false;
    this.port.onmessage = (event) => {
      const type = event.data?.type;
      if (type === "flush" || type === "stop") {
        this.post();
        this.port.postMessage({ type: "flushed" });
        if (type === "stop") this.done = true;
      }
    };
  }

  post() {
    if (!this.len) return;
    const samples = this.buf.slice(0, this.len);
    const level = Math.sqrt(this.sum / this.len);
    this.port.postMessage({ type: "pcm", samples, level }, [samples.buffer]);
    this.len = 0;
    this.sum = 0;
  }

  process(inputs) {
    if (this.done) return false;
    const channel = inputs[0]?.[0];
    if (channel) {
      for (let i = 0; i < channel.length; i += 1) {
        const value = channel[i];
        this.buf[this.len] = value;
        this.sum += value * value;
        this.len += 1;
        if (this.len === BATCH) this.post();
      }
    }
    return true;
  }
}

registerProcessor("ai-workspace-pcm", AiWorkspacePcm);
