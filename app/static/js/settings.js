import {
  fetchServerSettings,
  shutdownDesktopApp,
  updateServerSettings,
} from './api.js';

const STORAGE_KEY = 'vieneu.settings.v1';
export const DEFAULT_VOICE = 'Thục Đoan';
export const DEFAULT_PRECISION = 'fp32';

export function selectDefaultVoice(voices, preferred) {
  return [preferred, DEFAULT_VOICE].find((id) => voices.some((voice) => voice.id === id)) ?? voices[0]?.id;
}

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
  const precisionHint = document.getElementById('precisionHint');
  const saveServerBtn = document.getElementById('settingSaveServerBtn');
  const apiKeyBtn = document.getElementById('settingApiKeyBtn');
  const saveStatusEl = document.getElementById('settingsSaveStatus');

  const desktopCard = document.getElementById('desktopControlCard');
  const shutdownBtn = document.getElementById('shutdownAppBtn');

  let state = loadSettings();
  let serverSettings = { default_voice: DEFAULT_VOICE, precision: DEFAULT_PRECISION };
  let runtimeContext = {
    device: 'cpu',
    state: 'loading',
    available: [DEFAULT_PRECISION, 'int8'],
    envPrecisionLocked: false,
    envPrecision: null,
    lockedReason: null,
  };
  let precisionReloadPending = false;

  function syncLocalUi() {
    if (savePickerEl) savePickerEl.checked = state.useSavePicker;
    if (autoClearEl) autoClearEl.checked = state.autoClearError;
    if (rememberTabEl) rememberTabEl.checked = state.rememberTab;
  }

  function syncPrecisionLockUi() {
    if (!precisionEl) return;
    const { available, device, state, envPrecision, envPrecisionLocked, lockedReason } = runtimeContext;
    const gpu = device === 'cuda';
    const locked = envPrecisionLocked || gpu || available.length < 2;
    precisionEl.disabled = locked || state === 'loading';
    for (const option of precisionEl.options) {
      option.disabled = !gpu && !available.includes(option.value);
    }
    if (!gpu && envPrecisionLocked) {
      precisionEl.value = envPrecision;
    } else if (!gpu && available.length === 1) {
      precisionEl.value = available[0];
    }
    if (precisionHint) {
      precisionHint.textContent = lockedReason || (
        state === 'loading' ? 'Chờ mô hình nạp xong để đổi Precision.' :
          'Đổi Precision trên CPU sẽ nạp lại mô hình ngay sau khi lưu.'
      );
    }
  }

  function notifyReloadFinished(activePrecision, reloadError) {
    if (!precisionReloadPending || (!reloadError && activePrecision !== serverSettings.precision)) return;
    precisionReloadPending = false;
    serverSettings.precision = activePrecision;
    if (precisionEl) precisionEl.value = activePrecision;
    if (saveStatusEl) saveStatusEl.textContent = reloadError
      ? `Không đổi được Precision. Đang dùng lại ${activePrecision}. ${reloadError}`
      : `Đã lưu '${activePrecision}' và nạp lại mô hình hoàn tất.`;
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
    const fallbackVoice = serverSettings.default_voice;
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
    defaultVoiceEl.value = selectDefaultVoice(voices, fallbackVoice);
    defaultVoiceEl.disabled = false;
  }

  async function loadFromServer() {
    try {
      const data = await fetchServerSettings();
      serverSettings = {
        default_voice: data.default_voice || DEFAULT_VOICE,
        precision: data.precision === 'int8' ? 'int8' : DEFAULT_PRECISION,
      };
      if (precisionEl && !runtimeContext.envPrecisionLocked) {
        precisionEl.value = serverSettings.precision;
      }
      syncPrecisionLockUi();
      if (onServerSettingsLoaded) onServerSettingsLoaded(serverSettings);
    } catch (err) {
      if (saveStatusEl) saveStatusEl.textContent = err.message;
    }
  }

  saveServerBtn?.addEventListener('click', async () => {
    if (saveServerBtn) saveServerBtn.disabled = true;
    if (saveStatusEl) {
      saveStatusEl.textContent = 'Đang lưu cấu hình…';
    }
    try {
      const payload = {
        default_voice: defaultVoiceEl?.value || serverSettings.default_voice,
        precision: precisionEl?.value || serverSettings.precision,
      };
      const next = await updateServerSettings(payload);
      serverSettings = {
        default_voice: next.default_voice || payload.default_voice,
        precision: next.precision === 'int8' ? 'int8' : DEFAULT_PRECISION,
      };
      if (precisionEl) precisionEl.value = serverSettings.precision;
      if (saveStatusEl) {
        saveStatusEl.textContent =
          next.message ||
          `Đã lưu cấu hình (giọng mặc định: ${serverSettings.default_voice}, precision: ${serverSettings.precision}).`;
      }
      if (onServerSettingsLoaded) onServerSettingsLoaded(serverSettings);
      if (next.reloaded) {
        precisionReloadPending = true;
        runtimeContext.state = 'loading';
        onPrecisionReloading?.();
      }
      syncPrecisionLockUi();
    } catch (err) {
      if (saveStatusEl) saveStatusEl.textContent = err.message;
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
      if (precisionReloadPending && runtimeContext.state === 'error') {
        precisionReloadPending = false;
        if (saveStatusEl) saveStatusEl.textContent = runtimeContext.error || 'Không nạp được mô hình.';
      }
      syncPrecisionLockUi();
    },
  };
}
