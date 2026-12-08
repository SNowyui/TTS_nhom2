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

let availableVoices = [];

function renderVoiceOptions() {
  const language = $('tts-language').value;
  const select = $('voice');
  const previous = select.value;
  const filtered = availableVoices.filter((v) => (v.lang || 'vi') === language);
  select.replaceChildren(...filtered.map((v) => new Option(v.label, v.id)));
  if (filtered.some((v) => v.id === previous)) select.value = previous;
}

function selectTtsVoice(id) {
  const voice = availableVoices.find((v) => v.id === id);
  if (!voice) return;
  $('tts-language').value = voice.lang || 'vi';
  renderVoiceOptions();
  $('voice').value = id;
}

async function loadVoices() {
  const { voices } = await fetchVoices();
  availableVoices = voices;
  renderVoiceOptions();
  return voices;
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
      if ($('hint').dataset.loading) {
        $('hint').dataset.loading = '';
        $('hint').textContent = 'Streams as it generates — audio starts before the sentence is finished.';
        $('prog').style.width = '0%';
      }
      if (!$('voice').options.length) await loadVoices();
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
    selectTtsVoice(name);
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
    selectTtsVoice(name);
  },
  onSelectVoice: (voiceId) => {
    selectTtsVoice(voiceId);
    $('voice').dispatchEvent(new Event('change', { bubbles: true }));
    switchTab('tts');
  },
  onPreviewVoice: (voiceId, sampleText) => {
    selectTtsVoice(voiceId);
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
const ttsSamples = {
  vi: 'Xin ch\u00e0o c\u00e1c b\u1ea1n. H\u00f4m nay tr\u1eddi \u0111\u1eb9p qu\u00e1.',
  ja: '\u3053\u3093\u306b\u3061\u306f\u3002\u4eca\u65e5\u306f\u3044\u3044\u5929\u6c17\u3067\u3059\u306d\u3002',
};

function writeTtsSample() {
  const input = $('text');
  input.value = ttsSamples[$('tts-language').value] || ttsSamples.vi;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

$('tts-language').addEventListener('change', () => {
  renderVoiceOptions();
  const input = $('text');
  const samples = ['', input.defaultValue.trim(), ...Object.values(ttsSamples)];
  if (samples.includes(input.value.trim())) writeTtsSample();
});

$('insert-sample').addEventListener('click', () => {
  const input = $('text');
  if (input.value.trim() && input.value !== ttsSamples[$('tts-language').value]) {
    if (!window.confirm('Thay n\u1ed9i dung hi\u1ec7n t\u1ea1i b\u1eb1ng c\u00e2u m\u1eabu?')) return;
  }
  writeTtsSample();
  input.focus();
});
