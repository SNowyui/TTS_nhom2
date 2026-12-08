import {
  fetchServerSettings,
  shutdownDesktopApp,
  updateServerSettings,
} from './api.js';

const STORAGE_KEY = 'vieneu.settings.v1';

const DEFAULTS = {
  useSavePicker: true,
  autoClearError: true,
  rememberTab: false,
};

export function loadSettings() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULTS };
    return { ...DEFAULTS, ...JSON.parse(raw) };
  } catch {
    return { ...DEFAULTS };
  }
}

export function saveSettings(next) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    /* ignore storage errors */
  }
}

export function initSettings({ onChange, onOpenApiKeyModal, onServerSettingsLoaded }) {
  const savePickerEl = document.getElementById('settingSavePicker');
  const autoClearEl = document.getElementById('settingAutoClearErr');
  const rememberTabEl = document.getElementById('settingRememberTab');
  const resetBtn = document.getElementById('settingsResetBtn');

  const defaultVoiceEl = document.getElementById('settingDefaultVoice');
  const precisionEl = document.getElementById('settingPrecision');
  const saveServerBtn = document.getElementById('settingSaveServerBtn');
  const apiKeyBtn = document.getElementById('settingApiKeyBtn');
  const saveStatusEl = document.getElementById('settingsSaveStatus');

  const desktopCard = document.getElementById('desktopControlCard');
  const shutdownBtn = document.getElementById('shutdownAppBtn');

  let state = loadSettings();
  let serverSettings = { default_voice: 'Minh Quân', precision: 'int8' };

  function syncLocalUi() {
    savePickerEl.checked = state.useSavePicker;
    autoClearEl.checked = state.autoClearError;
    rememberTabEl.checked = state.rememberTab;
  }

  function updateLocal(patch) {
    state = { ...state, ...patch };
    saveSettings(state);
    syncLocalUi();
    if (onChange) onChange(state);
  }

  function populateDefaultVoices(voices) {
    if (!defaultVoiceEl) return;
    defaultVoiceEl.innerHTML = '';
    if (!voices || !voices.length) {
      const opt = document.createElement('option');
      opt.textContent = serverSettings.default_voice || 'Minh Quân';
      opt.value = serverSettings.default_voice || 'Minh Quân';
      defaultVoiceEl.appendChild(opt);
      defaultVoiceEl.disabled = true;
      return;
    }
    for (const v of voices) {
      const opt = document.createElement('option');
      opt.value = v.id;
      opt.textContent = v.name || v.id;
      defaultVoiceEl.appendChild(opt);
    }
    const chosen = voices.some((v) => v.id === serverSettings.default_voice)
      ? serverSettings.default_voice
      : voices[0].id;
    defaultVoiceEl.value = chosen;
    defaultVoiceEl.disabled = false;
  }

  async function loadFromServer() {
    try {
      const data = await fetchServerSettings();
      serverSettings = {
        default_voice: data.default_voice || 'Minh Quân',
        precision: data.precision === 'fp32' ? 'fp32' : 'int8',
      };
      if (precisionEl) precisionEl.value = serverSettings.precision;
      if (defaultVoiceEl && !defaultVoiceEl.disabled) {
        defaultVoiceEl.value = serverSettings.default_voice;
      }
      if (onServerSettingsLoaded) onServerSettingsLoaded(serverSettings);
    } catch (err) {
      if (saveStatusEl) saveStatusEl.textContent = err.message;
    }
  }

  saveServerBtn?.addEventListener('click', async () => {
    saveServerBtn.disabled = true;
    saveStatusEl.textContent = 'Đang lưu cấu hình…';
    try {
      const next = await updateServerSettings({
        default_voice: defaultVoiceEl.value || serverSettings.default_voice,
        precision: precisionEl.value || 'int8',
      });
      serverSettings = next;
      saveStatusEl.textContent = 'Đã lưu cấu hình thành công.';
      if (onServerSettingsLoaded) onServerSettingsLoaded(serverSettings);
    } catch (err) {
      saveStatusEl.textContent = err.message;
    } finally {
      saveServerBtn.disabled = false;
    }
  });

  apiKeyBtn?.addEventListener('click', () => {
    if (onOpenApiKeyModal) onOpenApiKeyModal();
  });

  shutdownBtn?.addEventListener('click', async () => {
    if (!window.confirm('Bạn có chắc muốn tắt ứng dụng VieNeu-TTS không?')) return;
    shutdownBtn.disabled = true;
    shutdownBtn.textContent = 'Đang tắt ứng dụng…';
    try {
      await shutdownDesktopApp();
      document.getElementById('statusText').textContent = 'Ứng dụng đã tắt.';
    } catch (err) {
      alert(err.message);
      shutdownBtn.disabled = false;
      shutdownBtn.textContent = 'Tắt ứng dụng';
    }
  });

  savePickerEl.addEventListener('change', () => updateLocal({ useSavePicker: savePickerEl.checked }));
  autoClearEl.addEventListener('change', () => updateLocal({ autoClearError: autoClearEl.checked }));
  rememberTabEl.addEventListener('change', () => updateLocal({ rememberTab: rememberTabEl.checked }));

  resetBtn.addEventListener('click', () => {
    state = { ...DEFAULTS };
    saveSettings(state);
    syncLocalUi();
    if (onChange) onChange(state);
  });

  syncLocalUi();
  loadFromServer();

  return {
    get: () => state,
    getServerSettings: () => serverSettings,
    populateDefaultVoices,
    reloadServerSettings: loadFromServer,
    setDesktopMode: (isDesktop) => {
      if (desktopCard) desktopCard.hidden = !isDesktop;
    },
  };
}