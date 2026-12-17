import {
  cloneVoice,
  fetchStatus,
  fetchVoices,
  getApiKey,
  requestSpeech,
  setApiKey,
} from './api.js';
import { initAdminPanel } from './admin.js';
import { streamSpeech, stopPlayback as stopAudioPlayback } from './audio.js';
import { initBatch } from './batch.js';
import { cleanWavName, defaultWavName } from './filename.js';
import { DEFAULT_VOICE, initSettings, selectDefaultVoice } from './settings.js';
import { initTabs } from './tabs.js';
import { initVoiceLibrary } from './voice-library.js';

const $ = (id) => document.getElementById(id);
const textEl = $('text');
const voiceEl = $('voice');
const languageEl = $('language');
const previewBtn = $('previewVoice');
const japaneseSample = 'こんにちは。音声の試聴です。';
const vietnameseSample = 'Xin chào, đây là bản nghe thử giọng đọc từ VieNeu TTS.';

function voiceLanguage(id) {
  return id.startsWith('ja:') ? 'ja' : 'vi';
}
const speakBtn = $('speakBtn');
const saveBtn = $('saveBtn');
const stopBtn = $('stopBtn');
const statusDot = $('statusDot');
const statusText = $('statusText');
const bannerError = $('bannerError');
const playerLabel = $('playerLabel');
const metricEl = $('metric');
const barsEl = $('bars');

const apiKeyModal = $('apiKeyModal');
const apiKeyForm = $('apiKeyForm');
const apiKeyInput = $('apiKeyInput');
const apiKeyError = $('apiKeyError');
const apiKeyCancelBtn = $('apiKeyCancelBtn');

let loadedVoices = [];
let modelReady = false;
let activeAbort = null;
let playing = false;
let preferredDefaultVoice = DEFAULT_VOICE;

function updateCounter() {
  if ($('count') && textEl) {
    $('count').textContent = String(textEl.value.length);
  }
  syncButtons();
}

async function downloadWavBlob(blob, filename, usePicker = true) {
  if (usePicker && typeof window.showSaveFilePicker === 'function') {
    try {
      const handle = await window.showSaveFilePicker({
        suggestedName: filename,
        types: [{ description: 'WAV Audio', accept: { 'audio/wav': ['.wav'] } }],
      });
      const writable = await handle.createWritable();
      await writable.write(blob);
      await writable.close();
      return;
    } catch (err) {
      if (err && err.name === 'AbortError') throw err;
    }
  }
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Khởi tạo tab
const tabs = initTabs();

// Quản lý modal API Key (401)
function openApiKeyModal(errorMsg = '') {
  if (!apiKeyModal || !apiKeyInput) return;
  apiKeyInput.value = getApiKey();
  if (apiKeyError) {
    if (errorMsg) {
      apiKeyError.textContent = errorMsg;
      apiKeyError.hidden = false;
    } else {
      apiKeyError.hidden = true;
    }
  }
  if (!apiKeyModal.open) {
    apiKeyModal.showModal();
  }
  setTimeout(() => apiKeyInput.focus(), 50);
}

const adminPanel = initAdminPanel(apiKeyModal);

window.addEventListener('vieneu:auth-required', (e) => {
  if (adminPanel.isActive()) return;

  openApiKeyModal(
    e.detail?.message ||
    'Vui lòng nhập API Key để tiếp tục.'
  );
});

apiKeyCancelBtn?.addEventListener('click', () => {
  apiKeyModal?.close();
});

apiKeyForm?.addEventListener('submit', async (e) => {
  e.preventDefault();
  setApiKey(apiKeyInput.value);
  if (apiKeyError) apiKeyError.hidden = true;
  apiKeyModal?.close();
  hideError();
  await Promise.all([loadVoices(), settings.reloadServerSettings()]);
});

// Khởi tạo các module con
const settings = initSettings({
  onChange: () => { },
  onOpenApiKeyModal: () => openApiKeyModal(),
  onServerSettingsLoaded: (srv) => {
    const previousDefault = selectDefaultVoice(
      loadedVoices.filter(({ id }) => voiceLanguage(id) === 'vi'),
      preferredDefaultVoice,
    );
    preferredDefaultVoice = srv.default_voice;
    if (loadedVoices.length) {
      applyVoices(loadedVoices, previousDefault);
    }
  },
  onPrecisionReloading: () => {
    modelReady = false;
    syncButtons();
    if (statusDot) statusDot.className = 'dot loading';
    if (statusText) statusText.textContent = 'Đang nạp lại mô hình…';
    pollStatus();
  },
});

const batch = initBatch({
  getVoices: () => loadedVoices,
  getSelectedVoice: () => voiceEl?.value || '',
  isModelReady: () => modelReady,
});

const voiceLib = initVoiceLibrary({
  fetchVoices,
  cloneVoice,
  onSelectVoice: (voiceId) => {
    languageEl.value = voiceLanguage(voiceId);
    renderVoiceOptions(voiceId);
    tabs.activate('tts');
  },
  onVoicesUpdated: (normalizedVoices) => {
    applyVoices(normalizedVoices);
  },
  onPreviewVoice: async (voiceId, sampleText) => {
    if (!voiceId || !modelReady || playing) return;
    hideError();

    playing = true;
    syncButtons();
    barsEl?.classList.add('active');
    if (playerLabel) playerLabel.textContent = 'Đang nghe thử giọng…';
    if (metricEl) metricEl.textContent = '';

    const controller = new AbortController();
    activeAbort = controller;

    try {
      await streamSpeech({
        text: voiceLanguage(voiceId) === 'ja' ? japaneseSample : sampleText,
        voice: voiceId,
        signal: controller.signal,
        onFirstAudio: () => {
          if (playerLabel) playerLabel.textContent = 'Đang phát mẫu giọng…';
        },
      });
      if (playerLabel) playerLabel.textContent = 'Hoàn tất nghe thử';
    } catch (err) {
      if (err.name !== 'AbortError') {
        showError(err.message);
        if (playerLabel) playerLabel.textContent = 'Lỗi nghe thử';
      }
    } finally {
      activeAbort = null;
      playing = false;
      barsEl?.classList.remove('active');
      syncButtons();
    }
  },
});

textEl?.addEventListener('input', updateCounter);

function showError(msg) {
  if (!bannerError) return;
  bannerError.textContent = msg;
  bannerError.classList.add('visible');
}

function formatError(err) {
  if (!err) return 'Đã xảy ra lỗi không xác định.';
  if (typeof err === 'string') return err;
  if (typeof err.message === 'string' && err.message && err.message !== '[object Object]') {
    return err.message;
  }
  if (typeof err.detail === 'string') return err.detail;
  if (Array.isArray(err.detail)) {
    return err.detail.map((item) => item?.msg || JSON.stringify(item)).join('; ');
  }
  try {
    const json = JSON.stringify(err);
    if (json && json !== '{}') return json;
  } catch { }
  return String(err);
}

function hideError() {
  bannerError?.classList.remove('visible');
}

function syncButtons() {
  const hasText = Boolean(textEl?.value.trim().length);
  const unavailable = !modelReady || !voiceEl?.value || playing;
  if (speakBtn) speakBtn.disabled = unavailable || !hasText;
  if (saveBtn) saveBtn.disabled = unavailable || !hasText;
  if (previewBtn) previewBtn.disabled = unavailable;
  if (stopBtn) stopBtn.disabled = !playing;
  const cloneBtn = $('cloneBtn');
  if (cloneBtn) {
    cloneBtn.disabled =
      !modelReady || !$('cloneName')?.value.trim() || !$('cloneFile')?.files?.length;
  }
  batch?.syncActionButtons?.();
}

function renderVoiceOptions(previous = voiceEl.value) {
  const language = languageEl.value;
  const filtered = loadedVoices.filter(({ id }) => voiceLanguage(id) === language);
  voiceEl.replaceChildren(...filtered.map(({ id, name, label }) => new Option(name || label || id, id)));
  if (!filtered.length) {
    const msg = language === 'ja' ? 'Chưa có giọng Nhật' : 'Không có giọng khả dụng';
    voiceEl.add(new Option(msg, ''));
  }
  const chosen = filtered.some((v) => v.id === previous)
    ? previous
    : selectDefaultVoice(filtered, preferredDefaultVoice);
  if (chosen) voiceEl.value = chosen;
  voiceEl.disabled = !filtered.length;
  textEl.placeholder = language === 'ja'
    ? 'Nhập văn bản tiếng Nhật muốn đọc…'
    : 'Nhập hoặc dán đoạn văn bản tiếng Việt muốn chuyển thành giọng nói…';
  syncButtons();
}

function applyVoices(voices, previousDefault) {
  loadedVoices = Array.isArray(voices) ? voices : [];
  const vietnameseVoices = loadedVoices.filter(({ id }) => voiceLanguage(id) === 'vi');
  renderVoiceOptions(voiceEl.value === previousDefault ? '' : voiceEl.value);
  batch?.populateVoices?.(loadedVoices, selectDefaultVoice(vietnameseVoices, preferredDefaultVoice), previousDefault);
  settings?.populateDefaultVoices?.(vietnameseVoices);
  voiceLib?.setVoices?.(loadedVoices);
  syncButtons();
}

async function loadVoices() {
  try {
    const voices = await fetchVoices();
    const list = Array.isArray(voices) ? voices : (voices?.voices || []);
    applyVoices(list);
  } catch (err) {
    showError(err.message);
  }
}

// Theo dõi trạng thái tải mô hình & mạng
let pollHandle = null;
async function pollStatus() {
  if (pollHandle) {
    clearTimeout(pollHandle);
    pollHandle = null;
  }

  try {
    const st = await fetchStatus();
    settings?.setDesktopMode?.(st.mode === 'desktop');
    settings?.setRuntimeContext?.({
      device: st.device,
      state: st.state,
      error: st.error,
      available: st.available_cpu_precisions,
      envPrecisionLocked: Boolean(st.env_precision_locked),
      envPrecision: st.env_precision || null,
      lockedReason: st.precision_locked_reason || null,
    });

    const ja = st.japanese;
    const dl = ja?.state === 'loading'
      ? { ...ja.download, active: true, file: 'Kokoro tiếng Nhật' }
      : st.download || {};
    const dlWrap = $('downloadWrap');
    if (dlWrap) {
      const isDownloading = Boolean(dl.active);
      dlWrap.classList.toggle('visible', isDownloading);
      if (isDownloading) {
        if ($('downloadFile')) {
          $('downloadFile').textContent = `Đang tải trọng số mô hình: ${dl.file || '…'}`;
        }
        if (dl.total > 0) {
          const pct = Math.min(100, Math.round((dl.done / dl.total) * 100));
          if ($('downloadPct')) $('downloadPct').textContent = `${pct}%`;
          if ($('downloadFill')) $('downloadFill').style.width = `${pct}%`;
        }
      } else {
        if ($('downloadPct')) $('downloadPct').textContent = '';
        if ($('downloadFill')) $('downloadFill').style.width = '0%';
      }
    }

    if (st.state === 'loading') {
      modelReady = false;
      syncButtons();
      if (statusDot) statusDot.className = 'dot loading';
      if (statusText) {
        statusText.textContent = dl.active
          ? 'Đang tải mô hình từ mạng…'
          : 'Đang nạp mô hình vào bộ nhớ…';
      }
      pollHandle = setTimeout(
        pollStatus,
        st.mode === 'desktop' ? 800 : 3000
      );
      return;
    }

    if (st.state === 'error') {
      modelReady = false;
      syncButtons();
      if (statusDot) statusDot.className = 'dot error';
      if (statusText) statusText.textContent = 'Lỗi nạp mô hình';
      const rawErr = String(st.error || '');
      const isNetworkIssue =
        !navigator.onLine ||
        /ConnectionError|Timeout|URLError|MaxRetryError|Temporary failure|NameResolutionError|offline|network/i.test(
          rawErr
        );
      showError(
        isNetworkIssue
          ? `Không thể tải mô hình do mất kết nối mạng. Vui lòng kiểm tra Internet và khởi động lại ứng dụng. (${rawErr})`
          : `Nạp mô hình thất bại: ${rawErr}`
      );
      return;
    }

    // Sẵn sàng
    const firstReady = !modelReady;
    modelReady = true;
    syncButtons();
    if (statusDot) statusDot.className = 'dot ready';
    if (statusText) {
      statusText.textContent = `Sẵn sàng (${st.device || 'cpu'} · ${st.precision || 'fp32'})`;
    }
    if ($('footDetail')) {
      $('footDetail').textContent = `${st.engine || 'VieNeu'} · ${st.voices || 0} giọng`;
    }
    if (firstReady && settings?.get?.().autoClearError) hideError();
    if (firstReady || !loadedVoices.length) await loadVoices();
    settings?.notifyReloadFinished?.(st.precision, st.precision_reload_error);
    pollHandle = setTimeout(
      pollStatus,
      st.mode === 'desktop' ? 1500 : 5000
    );
  } catch (err) {
    if (err?.status === 429) {
      pollHandle = setTimeout(
        pollStatus,
        Math.max(5000, err.retryAfterMs || 5000)
      );
      return;
    }

    modelReady = false;
    syncButtons();
    if (statusDot) statusDot.className = 'dot error';
    if (statusText) statusText.textContent = 'Mất kết nối máy chủ';
    showError(err.message);
    pollHandle = setTimeout(pollStatus, 2500);
  }
}

function stopPlayback() {
  stopAudioPlayback();
  if (activeAbort) {
    activeAbort.abort();
    activeAbort = null;
  }
  playing = false;
  barsEl?.classList.remove('active');
  if (playerLabel) playerLabel.textContent = 'Đã dừng';
  syncButtons();
}

function canReadText(text, voice) {
  if (voiceLanguage(voice) !== 'ja' || /[\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Han}]/u.test(text)) {
    return true;
  }
  showError('Hãy nhập văn bản bằng tiếng Nhật để dùng giọng Alpha hoặc Kumo.');
  return false;
}

async function speak(text = textEl.value.trim(), voice = voiceEl.value) {
  if (!text || !voice || !modelReady || playing || !canReadText(text, voice)) return;
  hideError();

  playing = true;
  syncButtons();
  barsEl?.classList.add('active');
  if (playerLabel) playerLabel.textContent = 'Đang tổng hợp giọng nói…';
  if (metricEl) metricEl.textContent = '';

  const controller = new AbortController();
  activeAbort = controller;
  const t0 = performance.now();
  let totalSamples = 0;

  try {
    await streamSpeech({
      text,
      voice,
      signal: controller.signal,
      onFirstAudio: () => {
        if (playerLabel) playerLabel.textContent = 'Đang phát…';
      },
      onProgress: (samples) => {
        totalSamples = samples;
      },
    });
    const elapsed = ((performance.now() - t0) / 1000).toFixed(2);
    const duration = totalSamples / 48000;
    if (playerLabel) playerLabel.textContent = 'Hoàn tất';
    if (metricEl && duration > 0) {
      metricEl.textContent = `${duration.toFixed(1)}s âm thanh · ${elapsed}s xử lý`;
    }
  } catch (err) {
    if (err.name !== 'AbortError') {
      showError(err.message);
      if (playerLabel) playerLabel.textContent = 'Lỗi';
    }
  } finally {
    activeAbort = null;
    playing = false;
    barsEl?.classList.remove('active');
    syncButtons();
  }
}

async function saveWav() {
  const text = textEl.value.trim();
  const voice = voiceEl.value;
  if (!text || !voice || !modelReady || playing || !canReadText(text, voice)) return;
  hideError();

  playing = true;
  syncButtons();
  if (playerLabel) playerLabel.textContent = 'Đang xuất tệp WAV…';
  const controller = new AbortController();
  activeAbort = controller;

  try {
    const res = await requestSpeech({
      text,
      voice,
      stream: false,
      signal: controller.signal,
    });
    const blob = await res.blob();
    const name = cleanWavName(text.slice(0, 40), defaultWavName());
    await downloadWavBlob(blob, name, settings?.get?.().useSavePicker ?? true);
    if (playerLabel) playerLabel.textContent = `Đã lưu ${name}`;
  } catch (err) {
    if (err?.name === 'AbortError') {
      if (playerLabel) playerLabel.textContent = 'Đã hủy xuất WAV';
    } else {
      showError(err.message);
      if (playerLabel) playerLabel.textContent = 'Lỗi xuất WAV';
    }
  } finally {
    activeAbort = null;
    playing = false;
    syncButtons();
  }
}

languageEl.addEventListener('change', () => renderVoiceOptions());
speakBtn?.addEventListener('click', () => speak());
previewBtn?.addEventListener('click', () => {
  speak(languageEl.value === 'ja' ? japaneseSample : vietnameseSample);
});
saveBtn?.addEventListener('click', saveWav);
stopBtn?.addEventListener('click', stopPlayback);

// Nhân bản giọng
$('cloneName')?.addEventListener('input', syncButtons);
$('cloneFile')?.addEventListener('change', syncButtons);
$('cloneBtn')?.addEventListener('click', async () => {
  const name = $('cloneName')?.value.trim() || '';
  const file = $('cloneFile')?.files?.[0];
  if (!name || !file) return;

  const btn = $('cloneBtn');
  const st = $('cloneStatus');
  if (btn) btn.disabled = true;
  if (st) st.textContent = 'Đang xử lý mẫu giọng…';
  try {
    await cloneVoice({ name, file });
    if ($('cloneName')) $('cloneName').value = '';
    if ($('cloneFile')) $('cloneFile').value = '';
    if (st) st.textContent = `Đã thêm giọng "${name}".`;
    await loadVoices();
  } catch (err) {
    if (st) st.textContent = formatError(err);
  } finally {
    syncButtons();
  }
});

// PHÍM TẮT TOÀN CỤC: Ctrl+Enter (Generate) & Esc (Stop)
document.addEventListener('keydown', (e) => {
  if (apiKeyModal && apiKeyModal.open) return;

  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
    e.preventDefault();
    const activeTab = document.querySelector('.tabpanel.active')?.id;
    if (activeTab === 'panel-batch') {
      batch?.startDefault?.();
    } else if (activeTab === 'panel-tts') {
      speak();
    }
  } else if (e.key === 'Escape') {
    if (playing) {
      e.preventDefault();
      stopPlayback();
    } else if (batch?.isRunning?.()) {
      e.preventDefault();
      batch.cancel();
    }
  }
});

updateCounter();
pollStatus();
