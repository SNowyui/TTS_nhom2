import { requestSpeech } from './api.js';

const ctx = new AudioContext({ sampleRate: 48000 });
let sources = [];
let nextTime = 0;
let activeGeneration = 0;

function cleanupSource(src) {
  src.onended = null;
  try {
    src.disconnect();
  } catch {}
  sources = sources.filter((item) => item !== src);
}

export function stopPlayback() {
  activeGeneration += 1;
  const currentSources = sources;
  sources = [];
  nextTime = 0;

  for (const s of currentSources) {
    s.onended = null;
    try {
      s.stop();
    } catch {}
    try {
      s.disconnect();
    } catch {}
  }
}

function waitForSourcesToFinish(generation, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted || generation !== activeGeneration) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }

    const pending = sources.filter((s) => s.buffer);
    if (!pending.length || ctx.currentTime >= nextTime - 0.01) {
      if (generation === activeGeneration) nextTime = 0;
      resolve();
      return;
    }

    let settled = false;
    let remaining = pending.length;
    let fallbackTimer = null;

    const finish = () => {
      if (settled) return;
      settled = true;
      if (fallbackTimer) clearTimeout(fallbackTimer);
      signal?.removeEventListener('abort', onAbort);
      if (generation === activeGeneration) {
        nextTime = 0;
      }
      resolve();
    };

    const onAbort = () => {
      if (settled) return;
      settled = true;
      if (fallbackTimer) clearTimeout(fallbackTimer);
      signal?.removeEventListener('abort', onAbort);
      reject(new DOMException('Aborted', 'AbortError'));
    };

    signal?.addEventListener('abort', onAbort, { once: true });

    for (const src of pending) {
      const prevEnded = src.onended;
      src.onended = (ev) => {
        prevEnded?.(ev);
        cleanupSource(src);
        remaining -= 1;
        if (remaining <= 0) finish();
      };
    }

    const waitMs = Math.max(50, Math.ceil((nextTime - ctx.currentTime) * 1000) + 120);
    fallbackTimer = setTimeout(finish, waitMs);
  });
}

export async function streamSpeech({ text, voice, signal, onFirstAudio, onProgress }) {
  stopPlayback();
  const generation = activeGeneration;

  if (ctx.state === 'suspended') {
    await ctx.resume();
  }
  if (signal?.aborted || generation !== activeGeneration) {
    throw new DOMException('Aborted', 'AbortError');
  }

  const t0 = performance.now();
  let first = 0;
  let samples = 0;
  let carry = new Uint8Array(0);

  const res = await requestSpeech({ text, voice, stream: true, signal });
  const reader = res.body.getReader();

  try {
    while (true) {
      if (signal?.aborted || generation !== activeGeneration) {
        throw new DOMException('Aborted', 'AbortError');
      }

      const { done, value } = await reader.read();
      if (done) break;
      if (signal?.aborted || generation !== activeGeneration) {
        throw new DOMException('Aborted', 'AbortError');
      }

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
      src.onended = () => cleanupSource(src);

      const at = Math.max(ctx.currentTime + 0.04, nextTime);
      src.start(at);
      nextTime = at + buf.duration;
      sources.push(src);

      samples += i16.length;
      onProgress?.(samples);
    }

    if (carry.length > 0 && !(signal?.aborted || generation !== activeGeneration)) {
      const padded = new Uint8Array(2);
      padded[0] = carry[0];
      const i16 = new Int16Array(padded.buffer);
      const f32 = new Float32Array([i16[0] / 32768]);
      const buf = ctx.createBuffer(1, 1, 48000);
      buf.copyToChannel(f32, 0);
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      src.onended = () => cleanupSource(src);
      const at = Math.max(ctx.currentTime + 0.04, nextTime);
      src.start(at);
      nextTime = at + buf.duration;
      sources.push(src);
    }

    await waitForSourcesToFinish(generation, signal);
  } catch (err) {
    if (generation === activeGeneration) {
      stopPlayback();
    }
    throw err;
  } finally {
    try {
      reader.releaseLock();
    } catch {}
  }
}