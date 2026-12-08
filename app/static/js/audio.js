import { requestSpeech } from './api.js';

const ctx = new AudioContext({ sampleRate: 48000 });
let sources = [];
let nextTime = 0;

export function stopPlayback() {
  sources.forEach((s) => {
    try { s.stop(); } catch {}
  });
  sources = [];
  nextTime = 0;
}

export async function streamSpeech({ text, voice, signal, onFirstAudio, onProgress }) {
  stopPlayback();
  await ctx.resume();
  const t0 = performance.now();
  let first = 0;
  let samples = 0;
  let carry = new Uint8Array(0);

  if (voice?.startsWith('ja:')) {
    const response = await requestSpeech({ text, voice, stream: false, signal });
    const buffer = await ctx.decodeAudioData(await response.arrayBuffer());
    if (signal?.aborted) return;

    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    sources.push(source);

    const ended = new Promise((resolve) => {
      source.onended = resolve;
    });

    try {
      source.start();
      onFirstAudio?.(Math.round(performance.now() - t0));
      onProgress?.(buffer.length);
      await ended;
    } finally {
      source.disconnect();
      sources = sources.filter((item) => item !== source);
    }
    return;
  }

  const res = await requestSpeech({ text, voice, stream: true, signal });
  const reader = res.body.getReader();

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    if (!first) {
      first = performance.now() - t0;
      onFirstAudio?.(Math.round(first));
    }
    const merged = new Uint8Array(carry.length + value.length);
    merged.set(carry);
    merged.set(value, carry.length);
    const even = merged.length & ~1;
    carry = merged.slice(even);
    if (!even) continue;

    const i16 = new Int16Array(merged.buffer, 0, even >> 1);
    const f32 = new Float32Array(i16.length);
    for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;

    const buf = ctx.createBuffer(1, f32.length, 48000);
    buf.copyToChannel(f32, 0);
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    const at = Math.max(ctx.currentTime + 0.04, nextTime);
    src.start(at);
    nextTime = at + buf.duration;
    sources.push(src);

    samples += i16.length;
    onProgress?.(samples);
  }
}
