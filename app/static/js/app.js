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
let voices = [];
let modelReady = false;
const selectedVoices = new Map();
const previewSamples = {
  vi: 'Xin chào, đây là bản nghe thử giọng đọc từ VieNeu TTS.',
  ja: 'こんにちは。音声の試聴です。',
};

function voiceLanguage(voice) {
  return voice.lang === 'ja' || voice.id.startsWith('ja:') ? 'ja' : 'vi';
}

function updateSpeechControls() {
  const disabled = !modelReady || !$('voice').value || busy;
  $('go').disabled = disabled;
  $('previewVoice').disabled = disabled;
  $('save').disabled = disabled;
}

function renderVoices() {
  const language = $('language').value;
  const select = $('voice');
  const options = voices.filter((voice) => voiceLanguage(voice) === language);
  select.replaceChildren(...options.map(({ id, label }) => new Option(label, id)));
  const selected = selectedVoices.get(language);
  if (options.some(({ id }) => id === selected)) select.value = selected;
  select.disabled = !options.length;

  $('text').placeholder = language === 'ja'
    ? 'Nhập tiếng Việt để dịch sang tiếng Nhật, hoặc nhập trực tiếp tiếng Nhật…'
    : 'Nhập văn bản cần đọc…';
  $('go').textContent = language === 'ja' ? 'Dịch và đọc' : 'Đọc văn bản';
  if (language !== 'ja') clearTranslation();
  const note = $('languageNote');
  note.hidden = language !== 'ja' || !modelReady || Boolean(options.length);
  note.textContent = note.hidden ? '' :
    'Bản đang chạy chưa có giọng Nhật. Hãy cập nhật và chạy bản mới từ GitHub.';
  updateSpeechControls();
}

function selectVoice(id) {
  const voice = voices.find((item) => item.id === id);
  if (!voice) return false;
  const language = voiceLanguage(voice);
  $('language').value = language;
  selectedVoices.set(language, id);
  renderVoices();
  return true;
}

function setPill(state, text) {
  $('dot').className = 'dot ' + (state === 'ready' ? 'ready' : state === 'error' ? 'error' : '');
  $('pillText').textContent = text;
}

async function loadVoices() {
  ({ voices } = await fetchVoices());
  renderVoices();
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
      if (!modelReady) {
        await loadVoices();
        modelReady = true;
        renderVoices();
      }
      if (s.japanese?.state === 'loading' && $('language').value === 'ja') {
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
        $('hint').textContent = '';
        $('prog').style.width = '0%';
      }
      setTimeout(poll, 1500);
      return;
    }
    modelReady = false;
    renderVoices();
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
    setTimeout(poll, 700);
  } catch {
    modelReady = false;
    renderVoices();
    setPill('loading', 'backend offline');
    setTimeout(poll, 1200);
  }
}

function clearTranslation() {
  $('translatedText').textContent = '';
  $('translationResult').hidden = true;
}

async function prepareSpeechText(text, voice, signal) {
  clearTranslation();
  if (!voice.startsWith('ja:')) return text;

  $('hint').textContent = 'Đang chuẩn bị bản tiếng Nhật… Lần đầu có thể cần tải model dịch.';
  const response = await fetch('/api/translate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
    signal,
  });
  const result = await response.json();
  if (!response.ok) {
    throw new Error(typeof result.detail === 'string' ? result.detail : 'Không thể dịch văn bản.');
  }
  if (result.translated && $('language').value === 'ja' && $('text').value.trim() === text) {
    $('translatedText').textContent = result.text;
    $('translationResult').hidden = false;
  }
  $('hint').textContent = 'Đang tạo giọng tiếng Nhật…';
  return result.text;
}

async function speak(text = $('text').value, voice = $('voice').value, preview = false) {
  text = text.trim();
  if (!text || !voice || !modelReady || busy) return;
  const cfg = settingsCtrl?.getSettings();
  if (!cfg || cfg.autoClearError) $('err').textContent = '';
  busy = true;
  updateSpeechControls();
  $('stop').disabled = false;
  $('prog').style.width = '0%';
  abort = new AbortController();

  try {
    const speechText = preview ? text : await prepareSpeechText(text, voice, abort.signal);
    await streamSpeech({
      text: speechText,
      voice,
      signal: abort.signal,
      onFirstAudio: (ms) => { $('hint').textContent = `first audio in ${ms} ms`; },
      onProgress: (samples) => {
        $('prog').style.width = Math.min(100, (samples / 48000) * 12) + '%';
        $('meta').textContent = `${(samples / 48000).toFixed(1)} s generated`;
      },
    });
  } catch (e) {
    $('hint').textContent = '';
    if (e.name !== 'AbortError') $('err').textContent = e.message;
  } finally {
    abort = null;
    busy = false;
    updateSpeechControls();
    $('stop').disabled = true;
    $('prog').style.width = '100%';
  }
}

async function saveWav() {
  const text = $('text').value.trim();
  const voice = $('voice').value;
  if (!text || !voice || !modelReady || busy) return;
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

  if (busy) return;
  busy = true;
  updateSpeechControls();
  $('meta').textContent = 'rendering…';
  try {
    const speechText = await prepareSpeechText(text, voice);
    const res = await requestSpeech({ text: speechText, voice, stream: false });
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
  } finally {
    busy = false;
    updateSpeechControls();
    $('hint').textContent = '';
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
    selectVoice(name);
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
    selectVoice(name);
  },
  onSelectVoice: (voiceId) => {
    if (selectVoice(voiceId)) switchTab('tts');
  },
  onPreviewVoice: (voiceId, sampleText) => {
    if (!selectVoice(voiceId)) return;
    switchTab('tts');
    speak($('language').value === 'ja' ? previewSamples.ja : sampleText, voiceId, true);
  },
});

batchCtrl = initBatch({
  getVoice: () => $('voice').value,
  streamSpeech: async (opts) => {
    if (busy) throw new Error('Engine đang bận xử lý một tác vụ khác.');
    if (!$('voice').value) throw new Error('Hãy chọn một giọng đọc trong tab TTS.');
    busy = true;
    updateSpeechControls();
    try {
      return await streamSpeech(opts);
    } finally {
      busy = false;
      updateSpeechControls();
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

$('language').addEventListener('change', renderVoices);
$('voice').addEventListener('change', () => {
  selectedVoices.set($('language').value, $('voice').value);
  updateSpeechControls();
});
$('go').onclick = () => speak();
$('text').addEventListener('input', clearTranslation);
$('previewVoice').onclick = () => speak(previewSamples[$('language').value], $('voice').value, true);
$('fname').value = defaultWavName();
$('stop').onclick = () => {
  abort?.abort();
  batchCtrl?.stop();
  stopPlayback();
  $('stop').disabled = true;
};
$('save').onclick = saveWav;
$('cloneBtn').onclick = clone;
poll();
