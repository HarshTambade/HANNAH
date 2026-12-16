/**
 * Microphone → PCM16 (little-endian, mono) at the provider's rate, for Live
 * mode only. The microphone is open only between start and stop. An
 * AudioWorklet does the capture where available, a ScriptProcessor otherwise.
 */

export type MicrophoneChunk = { pcm16: Int16Array; level: number };
export type Microphone = (rate: number, onChunk: (chunk: MicrophoneChunk) => void) => Promise<() => void>;

/** Float samples at `from` Hz → PCM16 at `to` Hz (linear interpolation). Exported for tests. */
export function toPcm16(samples: Float32Array, from: number, to: number): Int16Array {
  const ratio = from / to;
  const length = Math.max(0, Math.floor(samples.length / ratio));
  const out = new Int16Array(length);
  for (let index = 0; index < length; index += 1) {
    const position = index * ratio;
    const left = Math.floor(position);
    const right = Math.min(left + 1, samples.length - 1);
    const value = samples[left] + (samples[right] - samples[left]) * (position - left);
    const clamped = Math.max(-1, Math.min(1, value));
    out[index] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
  }
  return out;
}

export function rms(samples: Float32Array) {
  let sum = 0;
  for (const sample of samples) sum += sample * sample;
  return samples.length ? Math.sqrt(sum / samples.length) : 0;
}

export function pcm16ToBase64(pcm: Int16Array) {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  let binary = "";
  for (let index = 0; index < bytes.length; index += 0x8000) binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
  return btoa(binary);
}

const WORKLET = `class HannahPcm extends AudioWorkletProcessor {
  process(inputs) { const channel = inputs[0] && inputs[0][0]; if (channel) this.port.postMessage(channel.slice(0)); return true; }
}
registerProcessor("hannah-pcm", HannahPcm);`;

/** The browser microphone, sent in ~100 ms chunks. */
export const browserMicrophone: Microphone = async (rate, onChunk) => {
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) throw new Error("This device can't record audio.");
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } }).catch(() => {
    throw new Error("Allow microphone access to use Live.");
  });
  const context = new AudioContext();
  const source = context.createMediaStreamSource(stream);
  let pending: Float32Array[] = [];
  let pendingLength = 0;
  const chunkSamples = Math.round(context.sampleRate / 10);
  const push = (samples: Float32Array) => {
    pending.push(samples);
    pendingLength += samples.length;
    if (pendingLength < chunkSamples) return;
    const joined = new Float32Array(pendingLength);
    let offset = 0;
    for (const part of pending) { joined.set(part, offset); offset += part.length; }
    pending = [];
    pendingLength = 0;
    onChunk({ pcm16: toPcm16(joined, context.sampleRate, rate), level: rms(joined) });
  };

  let node: AudioNode;
  let moduleUrl = "";
  try {
    moduleUrl = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
    await context.audioWorklet.addModule(moduleUrl);
    const worklet = new AudioWorkletNode(context, "hannah-pcm");
    worklet.port.onmessage = (event: MessageEvent<Float32Array>) => push(event.data);
    node = worklet;
  } catch {
    // Older engines: ScriptProcessor (deprecated, still widely supported).
    const processor = context.createScriptProcessor(4096, 1, 1);
    processor.onaudioprocess = (event) => push(new Float32Array(event.inputBuffer.getChannelData(0)));
    node = processor;
  }
  // A muted sink keeps the graph running without playing the mic back.
  const sink = context.createGain();
  sink.gain.value = 0;
  source.connect(node);
  node.connect(sink);
  sink.connect(context.destination);

  return () => {
    try { source.disconnect(); node.disconnect(); sink.disconnect(); } catch { /* already gone */ }
    stream.getTracks().forEach((track) => track.stop());
    void context.close().catch(() => undefined);
    if (moduleUrl) URL.revokeObjectURL(moduleUrl);
  };
};
