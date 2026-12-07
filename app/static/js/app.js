import { fetchStatus, fetchVoices, requestSpeech, cloneVoice } from './api.js';
import { defaultWavName, cleanWavName } from './filename.js';
import { streamSpeech, stopPlayback } from './audio.js';
import { initTabs } from './tabs.js';
import { initVoiceLibrary } from './voice-library.js';
import { initSettings } from './settings.js';
import { initBatch } from './batch.js';

const $ = (id) => document.getElementById(id);
let busy = false;
let abort = null;
let voiceLibCtrl = null;
let settingsCtrl = null;
let batchCtrl = null;

function setPill(state, text) {
  $('dot').className = 'dot ' + (state === 'ready' ? 'ready' : state === 'error' ? 'error' : '');
  $('pillText').textContent = text;
}

async function loadVoices() {
  const { voices } = await fetchVoices();
  $('voice').innerHTML = voices.map((v) => `<option value="${v.id}">${v.label}</option>`).join('');
  refreshCloneAvailability();
  return voices;
}

function refreshCloneAvailability() {
  const japanese = $('voice').value.startsWith('ja:');
  for (const id of ['cloneBtn', 'libCloneBtn']) {
    const button = $(id);
    if (button) button.disabled = japanese;
  }
  if (japanese) {
    $('cloneMsg').textContent = 'Voice cloning hiện chỉ hỗ trợ engine tiếng Việt.';
    $('libCloneMsg').textContent = 'Voice cloning hiện chỉ hỗ trợ engine tiếng Việt.';
  }
}

async function poll() {
  try {
    const s = await fetchStatus();
    if (s.state === 'ready') {
      const dev = s.device === 'cuda' ? `GPU · ${s.gpu || 'CUDA'}` : 'CPU';
      setPill('ready', `${dev} · ${s.voices} voices`);
      $('pill').title = `${s.reason} · ${s.engine} ${s.precision}`
        + (s.load_seconds ? ` · loaded in ${s.load_seconds}s` : '');
      if (!busy) $('go').disabled = false;
      if (s.japanese?.state === 'loading') {
        const d = s.japanese.download || {};
        const pct = d.total ? Math.floor((d.done / d.total) * 100) : 0;
        setPill('loading', `loading Japanese model… ${pct}%`);
        $('prog').style.width = pct + '%';
        $('hint').dataset.japaneseLoading = '1';
        $('hint').textContent = d.total
          ? `Japanese model: ${(d.done / 1e6).toFixed(0)} / ${(d.total / 1e6).toFixed(0)} MB — first use only`
          : 'Preparing Japanese model and voice files — first use only.';
      } else if ($('hint').dataset.loading || $('hint').dataset.japaneseLoading) {
        $('hint').dataset.loading = '';
        $('hint').dataset.japaneseLoading = '';
        $('hint').textContent = 'Streams as it generates — audio starts before the sentence is finished.';
        $('prog').style.width = '0%';
      }
      if (!$('voice').options.length) await loadVoices();
      setTimeout(poll, 1500);
      return;
    }
    if (s.state === 'error') {
      setPill('error', 'model failed to load');
      $('err').textContent = (s.download && s.download.error) || s.error || 'unknown error';
      return;
    }
    const dl = s.download || {};
    if (dl.active) {
      const pct = dl.total ? Math.floor((dl.done / dl.total) * 100) : 0;
      setPill('loading', `downloading model… ${pct}%`);
      $('prog').style.width = pct + '%';
      $('hint').dataset.loading = '1';
      $('hint').textContent =
        `${(dl.done / 1e6).toFixed(0)} / ${(dl.total / 1e6).toFixed(0)} MB — first run only, next launches are instant`;
    } else {
      setPill('loading', 'loading model…');
      $('hint').dataset.loading = '1';
      $('hint').textContent = 'loading the model into memory…';
    }
    $('go').disabled = true;
    setTimeout(poll, 700);
  } catch {
    setPill('loading', 'backend offline');
    setTimeout(poll, 1200);
  }
}

async function speak() {
  const text = $('text').value.trim();
  if (!text || busy) return;
  const cfg = settingsCtrl?.getSettings();
  if (!cfg || cfg.autoClearError) $('err').textContent = '';
  busy = true;
  $('go').disabled = true;
  $('stop').disabled = false;
  $('prog').style.width = '0%';
  abort = new AbortController();

  try {
    await streamSpeech({
      text,
      voice: $('voice').value,
      signal: abort.signal,
      onFirstAudio: (ms) => { $('hint').textContent = `first audio in ${ms} ms`; },
      onProgress: (samples) => {
        $('prog').style.width = Math.min(100, (samples / 48000) * 12) + '%';
        $('meta').textContent = `${(samples / 48000).toFixed(1)} s generated`;
      },
    });
  } catch (e) {
    if (e.name !== 'AbortError') $('err').textContent = e.message;
  } finally {
    busy = false;
    $('go').disabled = false;
    $('stop').disabled = true;
    $('prog').style.width = '100%';
  }
}

async function saveWav() {
  const text = $('text').value.trim();
  if (!text) return;
  const fname = cleanWavName($('fname').value);
  $('fname').value = fname;
  const cfg = settingsCtrl?.getSettings();
  const allowPicker = !cfg || cfg.useSaveFilePicker;

  let handle = null;
  if (allowPicker && window.showSaveFilePicker) {
    try {
      handle = await window.showSaveFilePicker({
        suggestedName: fname,
        types: [{ description: 'WAV audio', accept: { 'audio/wav': ['.wav'] } }],
      });
    } catch (e) {
      if (e.name === 'AbortError') { $('meta').textContent = 'cancelled'; return; }
    }
  }

  $('meta').textContent = 'rendering…';
  try {
    const res = await requestSpeech({ text, voice: $('voice').value, stream: false });
    const blob = await res.blob();
    if (handle) {
      const w = await handle.createWritable();
      await w.write(blob);
      await w.close();
      $('meta').textContent = `saved ${handle.name}`;
      return;
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = fname;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    $('meta').textContent = `saved ${fname}`;
  } catch (e) {
    $('err').textContent = e.message;
  }
}

async function clone() {
  const name = $('cloneName').value.trim();
  const file = $('cloneFile').files[0];
  if (!name || !file) { $('cloneMsg').textContent = 'need a name and a clip'; return; }
  $('cloneMsg').textContent = 'cloning…';
  try {
    await cloneVoice(name, file);
    await loadVoices();
    await voiceLibCtrl?.refresh();
    $('voice').value = name;
    $('cloneMsg').textContent = 'added';
  } catch (e) {
    $('cloneMsg').textContent = e.message;
  }
}

function switchTab(tabName) {
  document.querySelector(`.tab-btn[data-tab="${tabName}"]`)?.click();
}

settingsCtrl = initSettings({ fetchStatus });

voiceLibCtrl = initVoiceLibrary({
  fetchVoices,
  cloneVoice: async (name, file) => {
    await cloneVoice(name, file);
    await loadVoices();
    $('voice').value = name;
  },
  onSelectVoice: (voiceId) => {
    $('voice').value = voiceId;
    $('voice').dispatchEvent(new Event('change', { bubbles: true }));
    switchTab('tts');
  },
  onPreviewVoice: (voiceId, sampleText) => {
    $('voice').value = voiceId;
    if (!$('text').value.trim()) $('text').value = sampleText;
    switchTab('tts');
    speak();
  },
});

batchCtrl = initBatch({
  getVoice: () => $('voice').value,
  streamSpeech: async (opts) => {
    if (busy) throw new Error('Engine đang bận xử lý một tác vụ khác.');
    busy = true;
    $('go').disabled = true;
    try {
      return await streamSpeech(opts);
    } finally {
      busy = false;
      $('go').disabled = false;
    }
  },
  stopPlayback,
  onUseInTts: (chunkText) => {
    $('text').value = chunkText;
    switchTab('tts');
  },
});

initTabs({
  onSelect: (tabName) => {
    if (tabName === 'voices') voiceLibCtrl?.refresh();
    if (tabName === 'settings') settingsCtrl?.refreshRuntimeInfo();
  },
});

$('go').onclick = speak;
$('voice').addEventListener('change', refreshCloneAvailability);
$('fname').value = defaultWavName();
$('stop').onclick = () => {
  abort?.abort();
  batchCtrl?.stop();
  stopPlayback();
  busy = false;
  $('go').disabled = false;
  $('stop').disabled = true;
};
$('save').onclick = saveWav;
$('cloneBtn').onclick = clone;
poll();
