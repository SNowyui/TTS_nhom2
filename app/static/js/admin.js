import {
  fetchAdminKeys,
  createAdminKey,
  revokeAdminKey,
  fetchAdminUsage,
} from './api.js';

export function initAdminPanel(apiKeyModal) {
  const $ = (id) => document.getElementById(id);

  const card = $('adminControlCard');

  if (!card) {
    return { isActive: () => false };
  }

  const keyInput = $('adminKeyInput');
  const panel = $('adminManagePanel');
  const status = $('adminStatus');

  const loadBtn = $('adminLoadBtn');
  const logoutBtn = $('adminLogoutBtn');
  const createBtn = $('adminCreateBtn');
  const refreshBtn = $('adminRefreshBtn');
  const usageBtn = $('adminUsageBtn');

  const clientInput = $('adminClientId');
  const projectInput = $('adminProject');
  const rpmInput = $('adminRPM');

  const keyList = $('adminKeyList');
  const newKeyBox = $('adminNewKeyBox');
  const newKey = $('adminNewKey');
  const copyBtn = $('adminCopyKeyBtn');
  const usageResult = $('adminUsageResult');

  let managing = false;
  let unlocked = false;
  let busy = false;

  function showStatus(message) {
    status.textContent = message;
  }

  function syncButtons() {
    loadBtn.disabled = busy;
    logoutBtn.disabled = busy;
    createBtn.disabled = busy || !unlocked;
    refreshBtn.disabled = busy || !unlocked;
    usageBtn.disabled = busy || !unlocked;

    keyInput.readOnly = unlocked || busy;

    for (const btn of keyList.querySelectorAll('button')) {
      btn.disabled =
        busy || btn.dataset.revoked === 'true';
    }
  }

  async function runAction(action) {
    if (busy) return;

    busy = true;
    syncButtons();

    try {
      await action();
    } catch (err) {
      showStatus(err.message);
    } finally {
      busy = false;
      syncButtons();
    }
  }

  function clearSession() {
    unlocked = false;

    keyInput.value = '';
    newKey.value = '';

    newKeyBox.hidden = true;
    panel.hidden = true;

    keyList.replaceChildren();
    usageResult.textContent = '';

    syncButtons();
  }

  async function loadKeys() {
    const data = await fetchAdminKeys(keyInput.value);

    keyList.replaceChildren();

    const records = Array.isArray(data.keys)
      ? data.keys
      : [];

    if (!records.length) {
      keyList.textContent = 'Chưa có API Key nào.';
      return;
    }

    for (const record of records) {
      const row = document.createElement('div');
      row.className = 'field-row';
      row.style.marginTop = '10px';

      const info = document.createElement('div');

      const client = document.createElement('strong');
      client.textContent = record.client_id || 'Unknown';

      const detail = document.createElement('p');
      detail.className = 'hint';

      const revoked = Boolean(
        record.revoked ||
        record.revoked_at ||
        record.active === false ||
        record.status === 'revoked'
      );

      detail.textContent =
        `Dự án: ${record.project || 'default'} | ` +
        `RPM: ${record.rate_limit_rpm ?? 'Mặc định'} | ` +
        `Trạng thái: ${revoked ? 'Đã thu hồi' : 'Hoạt động'}`;

      info.append(client, detail);

      const revokeBtn = document.createElement('button');
      revokeBtn.type = 'button';
      revokeBtn.className = 'ghost';

      revokeBtn.textContent = revoked
        ? 'Đã thu hồi'
        : 'Thu hồi';

      revokeBtn.dataset.revoked = String(revoked);
      revokeBtn.disabled = revoked || busy;

      revokeBtn.addEventListener('click', () => {
        if (!window.confirm(
          `Thu hồi API Key của ${record.client_id}?`
        )) return;

        runAction(async () => {
          await revokeAdminKey(
            keyInput.value,
            record.client_id
          );

          showStatus('Đã thu hồi API Key.');
          await loadKeys();
        });
      });

      row.append(info, revokeBtn);
      keyList.appendChild(row);
    }
  }

  loadBtn.addEventListener('click', () => {
    managing = true;

    runAction(async () => {
      await loadKeys();

      unlocked = true;
      panel.hidden = false;

      showStatus('Truy cập quản trị thành công.');
    });
  });

  logoutBtn.addEventListener('click', () => {
    clearSession();
    managing = false;

    showStatus('Đã đăng xuất quản trị.');
  });

  createBtn.addEventListener('click', () => {
    runAction(async () => {
      if (!unlocked) return;

      const clientId = clientInput.value.trim();
      const project = projectInput.value.trim();
      const rpmText = rpmInput.value.trim();

      if (!clientId || clientId.length > 128) {
        throw new Error(
          'Client ID phải có từ 1 đến 128 ký tự.'
        );
      }

      const payload = {
        client_id: clientId,
        project: project || 'default',
      };

      if (rpmText !== '') {
        const rpm = Number(rpmText);

        if (!Number.isSafeInteger(rpm) || rpm < 1) {
          throw new Error(
            'RPM phải là số nguyên dương.'
          );
        }

        payload.rate_limit_rpm = rpm;
      }

      const result = await createAdminKey(
        keyInput.value,
        payload
      );

      newKey.value = result.api_key || '';
      newKeyBox.hidden = !result.api_key;

      clientInput.value = '';
      projectInput.value = '';
      rpmInput.value = '';

      showStatus('Tạo API Key thành công.');

      try {
        await loadKeys();
      } catch {
        showStatus(
          'Đã tạo Key nhưng chưa tải lại được danh sách.'
        );
      }
    });
  });

  refreshBtn.addEventListener('click', () => {
    runAction(async () => {
      await loadKeys();
      showStatus('Đã cập nhật danh sách API Key.');
    });
  });

  usageBtn.addEventListener('click', () => {
    runAction(async () => {
      const data = await fetchAdminUsage(
        keyInput.value
      );

      usageResult.textContent =
        JSON.stringify(data, null, 2);

      showStatus('Đã tải thống kê sử dụng.');
    });
  });

  copyBtn.addEventListener('click', async () => {
    if (!newKey.value) return;

    try {
      await navigator.clipboard.writeText(
        newKey.value
      );

      showStatus('Đã sao chép API Key.');
    } catch {
      newKey.focus();
      newKey.select();

      showStatus('Nhấn Ctrl+C để sao chép.');
    }
  });

  card.addEventListener('focusin', () => {
    managing = true;
  });

  // Public health endpoint: no client API key required.
  async function detectServerMode() {
    try {
      const res = await fetch('/api/health', {
        cache: 'no-store',
      });

      if (!res.ok) return;

      const health = await res.json();

      if (health.mode !== 'server') return;

      card.hidden = false;

      // Allow administrators to bootstrap the first client.
      if (apiKeyModal) {
        const button = document.createElement('button');

        button.type = 'button';
        button.className = 'ghost';
        button.textContent = 'Quản trị API Key';

        button.addEventListener('click', () => {
          managing = true;

          apiKeyModal.close();

          document.querySelector(
            '[aria-controls="panel-settings"]'
          )?.click();

          card.scrollIntoView({
            behavior: 'smooth',
            block: 'start',
          });

          keyInput.focus();
        });

        apiKeyModal.appendChild(button);
      }
    } catch {
      // Keep the admin panel hidden if health is unavailable.
    }
  }

  syncButtons();
  detectServerMode();

  return {
    isActive: () =>
      managing &&
      !card.hidden &&
      card.getClientRects().length > 0,
  };
}