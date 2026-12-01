const STORAGE_KEY = 'vieneu_tts_settings_v1';

const DEFAULT_SETTINGS = Object.freeze({
  useSaveFilePicker: true,
  autoClearError: true,
  rememberTab: false,
});

export function loadSettings() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_SETTINGS };
    return { ...DEFAULT_SETTINGS, ...JSON.parse(raw) };
  } catch {
    return { ...DEFAULT_SETTINGS };
  }
}

export function saveSettings(next) {
  const merged = { ...DEFAULT_SETTINGS, ...next };
  localStorage.setItem(STORAGE_KEY, JSON.stringify(merged));
  return merged;
}

export function initSettings({ fetchStatus } = {}) {
  const pickerEl = document.getElementById('settingSavePicker');
  const autoClearEl = document.getElementById('settingAutoClearErr');
  const rememberTabEl = document.getElementById('settingRememberTab');
  const resetBtn = document.getElementById('resetSettingsBtn');
  const msgEl = document.getElementById('settingsMsg');
  const runtimeEl = document.getElementById('runtimeInfo');

  let current = loadSettings();

  function syncInputs() {
    if (pickerEl) pickerEl.checked = Boolean(current.useSaveFilePicker);
    if (autoClearEl) autoClearEl.checked = Boolean(current.autoClearError);
    if (rememberTabEl) rememberTabEl.checked = Boolean(current.rememberTab);
  }

  function flashMessage(text) {
    if (!msgEl) return;
    msgEl.textContent = text;
    window.clearTimeout(flashMessage._timer);
    flashMessage._timer = window.setTimeout(() => {
      if (msgEl.textContent === text) msgEl.textContent = '';
    }, 2000);
  }

  function persistFromInputs() {
    current = saveSettings({
      useSaveFilePicker: Boolean(pickerEl?.checked),
      autoClearError: Boolean(autoClearEl?.checked),
      rememberTab: Boolean(rememberTabEl?.checked),
    });
    flashMessage('Đã lưu cài đặt.');
  }

  async function refreshRuntimeInfo() {
    if (!runtimeEl || typeof fetchStatus !== 'function') return;
    try {
      const status = await fetchStatus();
      runtimeEl.textContent = JSON.stringify(status, null, 2);
    } catch (err) {
      runtimeEl.textContent = `Không lấy được trạng thái: ${err.message || err}`;
    }
  }

  pickerEl?.addEventListener('change', persistFromInputs);
  autoClearEl?.addEventListener('change', persistFromInputs);
  rememberTabEl?.addEventListener('change', persistFromInputs);

  resetBtn?.addEventListener('click', () => {
    current = saveSettings(DEFAULT_SETTINGS);
    syncInputs();
    flashMessage('Đã khôi phục mặc định.');
  });

  syncInputs();
  refreshRuntimeInfo();

  return {
    getSettings: () => ({ ...current }),
    refreshRuntimeInfo,
  };
}