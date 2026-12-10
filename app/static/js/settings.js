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

export function initSettings({
  onChange,
  onOpenApiKeyModal,
  onServerSettingsLoaded,
  onPrecisionReloading,
}) {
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
  let serverSettings = { default_voice: 'Thục Đoan', precision: 'fp32' };
  let runtimeContext = {
    device: 'cpu',
    envPrecisionLocked: false,
    envPrecision: null,
    lockedReason: null,
  };

  function syncLocalUi() {
    if (savePickerEl) savePickerEl.checked = state.useSavePicker;
    if (autoClearEl) autoClearEl.checked = state.autoClearError;
    if (rememberTabEl) rememberTabEl.checked = state.rememberTab;
  }

  function syncPrecisionLockUi() {
    if (!precisionEl) return;
    const locked = Boolean(runtimeContext.envPrecisionLocked || runtimeContext.device === 'cuda');
    precisionEl.disabled = locked;
    if (locked && runtimeContext.lockedReason && saveStatusEl) {
      delete saveStatusEl.dataset.manual;
      saveStatusEl.textContent = runtimeContext.lockedReason;
    } else if (!locked && saveStatusEl && !saveStatusEl.dataset.manual) {
      saveStatusEl.textContent = '';
    }
  }

  function notifyReloadFinished(activePrecision) {
    if (!saveStatusEl) return;
    if (
      saveStatusEl.dataset.manual === '1' &&
      /đang nạp lại mô hình/i.test(saveStatusEl.textContent || '')
    ) {
      const p = activePrecision || serverSettings.precision;
      saveStatusEl.textContent = `Đã lưu '${p}' và nạp lại mô hình hoàn tất.`;
    }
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
    const fallbackVoice = serverSettings.default_voice || 'Thục Đoan';
    if (!voices || !voices.length) {
      const opt = document.createElement('option');
      opt.textContent = fallbackVoice;
      opt.value = fallbackVoice;
      defaultVoiceEl.appendChild(opt);
      defaultVoiceEl.disabled = true;
      return;
    }
    for (const v of voices) {
      const opt = document.createElement('option');
      opt.value = v.id;
      opt.textContent = v.name || v.label || v.id;
      defaultVoiceEl.appendChild(opt);
    }
    const chosen = voices.some((v) => v.id === fallbackVoice)
      ? fallbackVoice
      : voices[0].id;
    defaultVoiceEl.value = chosen;
    defaultVoiceEl.disabled = false;
  }

  async function loadFromServer() {
    try {
      const data = await fetchServerSettings();
      serverSettings = {
        default_voice: data.default_voice || 'Thục Đoan',
        precision: data.precision === 'int8' ? 'int8' : 'fp32',
      };
      if (precisionEl && !runtimeContext.envPrecisionLocked) {
        precisionEl.value = serverSettings.precision;
      }
      if (defaultVoiceEl && !defaultVoiceEl.disabled) {
        defaultVoiceEl.value = serverSettings.default_voice;
      }
      syncPrecisionLockUi();
      if (onServerSettingsLoaded) onServerSettingsLoaded(serverSettings);
    } catch (err) {
      if (saveStatusEl) {
        saveStatusEl.dataset.manual = '1';
        saveStatusEl.textContent = err.message;
      }
    }
  }

  saveServerBtn?.addEventListener('click', async () => {
    if (saveServerBtn) saveServerBtn.disabled = true;
    if (saveStatusEl) {
      saveStatusEl.dataset.manual = '1';
      saveStatusEl.textContent = 'Đang lưu cấu hình…';
    }
    try {
      const payload = {
        default_voice: defaultVoiceEl?.value || serverSettings.default_voice || 'Thục Đoan',
        precision: precisionEl?.value || serverSettings.precision || 'fp32',
      };
      const next = await updateServerSettings(payload);
      serverSettings = {
        default_voice: next.default_voice || payload.default_voice,
        precision: next.precision === 'int8' ? 'int8' : 'fp32',
      };
      if (precisionEl) precisionEl.value = serverSettings.precision;
      if (saveStatusEl) {
        saveStatusEl.dataset.manual = '1';
        saveStatusEl.textContent =
          next.message ||
          `Đã lưu cấu hình (giọng mặc định: ${serverSettings.default_voice}, precision: ${serverSettings.precision}).`;
      }
      if (onServerSettingsLoaded) onServerSettingsLoaded(serverSettings);
      if (next.reloaded && onPrecisionReloading) {
        onPrecisionReloading();
      }
    } catch (err) {
      if (saveStatusEl) {
        saveStatusEl.dataset.manual = '1';
        saveStatusEl.textContent = err.message;
      }
    } finally {
      if (saveServerBtn) saveServerBtn.disabled = false;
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
      const statusTextEl = document.getElementById('statusText');
      if (statusTextEl) statusTextEl.textContent = 'Ứng dụng đã tắt.';
    } catch (err) {
      alert(err.message);
      shutdownBtn.disabled = false;
      shutdownBtn.textContent = 'Tắt ứng dụng';
    }
  });

  savePickerEl?.addEventListener('change', () =>
    updateLocal({ useSavePicker: savePickerEl.checked })
  );
  autoClearEl?.addEventListener('change', () =>
    updateLocal({ autoClearError: autoClearEl.checked })
  );
  rememberTabEl?.addEventListener('change', () =>
    updateLocal({ rememberTab: rememberTabEl.checked })
  );

  resetBtn?.addEventListener('click', () => {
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
    notifyReloadFinished,
    setDesktopMode: (isDesktop) => {
      if (desktopCard) desktopCard.hidden = !isDesktop;
    },
    setRuntimeContext: (ctx = {}) => {
      runtimeContext = { ...runtimeContext, ...ctx };
      if (precisionEl && runtimeContext.envPrecisionLocked && runtimeContext.envPrecision) {
        precisionEl.value = runtimeContext.envPrecision;
      }
      syncPrecisionLockUi();
    },
  };
}