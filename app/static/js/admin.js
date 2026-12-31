import {
  fetchAdminKeys,
  createAdminKey,
  revokeAdminKey,
  rotateAdminKey,
  fetchAdminUsage,
} from './api.js';

const ENABLE_MOCK_PLAN_UPGRADE = true;

export function getPlanLabel(record) {
  if (record?.client_id === 'legacy') return 'Legacy';
  if (record?.plan_id === 'free') return 'Free';
  if (record?.plan_id === 'pro') return 'Pro';
  return 'Chưa xác định';
}

export function createPlanBadge(record) {
  const badge = document.createElement('span');
  badge.className = 'plan-badge';
  badge.textContent = getPlanLabel(record);
  return badge;
}

export function keyActionsDisabled(record) {
  return record?.client_id === 'legacy' || Boolean(
    record?.revoked ||
    record?.revoked_at ||
    record?.active === false ||
    record?.status === 'revoked'
  );
}

export function buildSnippet(language, origin = window.location.origin) {
  const url = new URL('/api/speech', origin).href;

  if (language === 'curl-bash') {
    return [
      `curl --fail-with-body --request POST "${url}" \\`,
      '  --header "X-API-Key: ${VIENEU_API_KEY:?Set VIENEU_API_KEY}" \\',
      '  --header "Content-Type: application/json" \\',
      `  --data '{"text":"Xin chao tu VieNeu TTS","lang":"vi","stream":false,"format":"wav"}' \\`,
      '  --output speech.wav',
    ].join('\n');
  }

  if (language === 'python') {
    return `import os
import ssl
import json
import urllib.request

url = ${JSON.stringify(url)}

payload = {
    "text": "Xin chao tu VieNeu TTS",
    "lang": "vi",
    "stream": False,
    "format": "wav"
}

headers = {
    "Content-Type": "application/json",
    "X-API-Key": os.environ["VIENEU_API_KEY"]
}

request = urllib.request.Request(
    url,
    data=json.dumps(payload).encode("utf-8"),
    headers=headers,
    method="POST"
)

context = ssl.create_default_context(
    cafile=os.environ.get("VIENEU_CA_FILE")
)

with urllib.request.urlopen(
    request,
    context=context,
    timeout=300
) as response:
    with open("speech.wav", "wb") as audio:
        audio.write(response.read())

print("Saved speech.wav")`;
  }

  if (language === 'node') {
    return `import { writeFile } from 'node:fs/promises';

const apiKey = process.env.VIENEU_API_KEY;

if (!apiKey) {
  throw new Error('Missing VIENEU_API_KEY');
}

const response = await fetch(${JSON.stringify(url)}, {
  method: 'POST',
  headers: {
    'Content-Type': 'application/json',
    'X-API-Key': apiKey
  },
  body: JSON.stringify({
    text: 'Xin chao tu VieNeu TTS',
    lang: 'vi',
    stream: false,
    format: 'wav'
  })
});

if (!response.ok) {
  throw new Error(await response.text());
}

const audio = Buffer.from(await response.arrayBuffer());
await writeFile('speech.wav', audio);

console.log('Saved speech.wav');`;
  }

  return [
    '@{',
    '    text = "Xin chao tu VieNeu TTS"',
    '    lang = "vi"',
    '    stream = $false',
    '    format = "wav"',
    '} | ConvertTo-Json -Compress |',
    `    curl.exe --fail --request POST "${url}" \``,
    '    --header "X-API-Key: $env:VIENEU_API_KEY" `',
    '    --header "Content-Type: application/json" `',
    "    --data-binary '@-' --output speech.wav",
  ].join('\n');
}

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
  const dailyQuotaInput = $('adminDailyQuota');
  const monthlyQuotaInput = $('adminMonthlyQuota');

  const scopeInputs = Array.from(
    card.querySelectorAll('input[name="adminScope"]')
  );

  const keyList = $('adminKeyList');
  const usageResult = $('adminUsageResult');

  const newKeyBox = $('adminNewKeyBox');
  const newKey = $('adminNewKey');
  const copyBtn = $('adminCopyKeyBtn');
  const closeKeyBtn = $('adminCloseKeyBtn');

  const snippetLanguage = $('adminSnippetLanguage');
  const snippetCode = $('adminSnippetCode');
  const copySnippetBtn = $('adminCopySnippetBtn');
  const dialogStatus = $('adminKeyDialogStatus');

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
        busy ||
        !unlocked ||
        btn.dataset.legacy === 'true' ||
        btn.dataset.revoked === 'true';
    }
  }

  async function runAction(action) {
    if (busy) return;

    busy = true;
    syncButtons();

    try {
      await action();
    } catch (err) {
      showStatus(err?.message || 'Đã xảy ra lỗi.');
    } finally {
      busy = false;
      syncButtons();
    }
  }

  function clearIssuedKey() {
    newKey.value = '';
    snippetCode.value = '';
    dialogStatus.textContent = '';
    snippetLanguage.value = 'curl';
  }

  function clearSession() {
    unlocked = false;

    keyInput.value = '';

    if (newKeyBox.open) {
      newKeyBox.close();
    }

    clearIssuedKey();

    panel.hidden = true;
    keyList.replaceChildren();
    usageResult.textContent = '';

    syncButtons();
  }

  function readInteger(input, label, minimum) {
    const value = input.value.trim();

    if (value === '') {
      return null;
    }

    const number = Number(value);

    if (!Number.isSafeInteger(number) || number < minimum) {
      throw new Error(
        `${label} phải là số nguyên từ ${minimum} trở lên.`
      );
    }

    return number;
  }

  function formatQuota(value) {
    if (value === null || value === undefined) {
      return 'Không giới hạn';
    }

    return Number(value).toLocaleString('vi-VN');
  }

  function formatScopes(scopes) {
    if (!Array.isArray(scopes)) {
      return 'Mặc định';
    }

    return scopes.length
      ? scopes.join(', ')
      : 'Không có quyền';
  }

  function createQuotaRow(table, label, limit) {
    const row = document.createElement('tr');
    const period = document.createElement('th');
    const limitCell = document.createElement('td');
    const usedCell = document.createElement('td');
    const remainingCell = document.createElement('td');

    period.scope = 'row';
    period.textContent = label;
    limitCell.textContent = formatQuota(limit);
    usedCell.textContent = limit == null ? '—' : 'Đang tải…';
    remainingCell.textContent =
      limit == null ? 'Không giới hạn' : 'Đang tải…';

    row.append(period, limitCell, usedCell, remainingCell);
    table.appendChild(row);
    return { limit, usedCell, remainingCell };
  }

  function createQuotaTable(record) {
    const table = document.createElement('table');
    table.className = 'admin-quota-table';

    const head = document.createElement('thead');
    const header = document.createElement('tr');

    for (const label of ['Kỳ quota', 'Hạn mức', 'Đã dùng', 'Còn lại']) {
      const cell = document.createElement('th');
      cell.scope = 'col';
      cell.textContent = label;
      header.appendChild(cell);
    }

    head.appendChild(header);
    table.appendChild(head);

    const body = document.createElement('tbody');
    table.appendChild(body);

    const daily = createQuotaRow(
      body,
      'Ngày (UTC)',
      record.daily_char_quota
    );
    const monthly = createQuotaRow(
      body,
      'Tháng (UTC)',
      record.monthly_char_quota
    );

    return { table, daily, monthly };
  }

  async function loadQuotaUsage(record, quotaRows, errorNode) {
    const hasDailyLimit = record.daily_char_quota != null;
    const hasMonthlyLimit = record.monthly_char_quota != null;

    if (!hasDailyLimit && !hasMonthlyLimit) return;

    const now = new Date();
    const end = now.toISOString();
    const dayStart = new Date(Date.UTC(
      now.getUTCFullYear(),
      now.getUTCMonth(),
      now.getUTCDate()
    )).toISOString();
    const monthStart = new Date(Date.UTC(
      now.getUTCFullYear(),
      now.getUTCMonth(),
      1
    )).toISOString();

    try {
      const [dailyUsage, monthlyUsage] = await Promise.all([
        hasDailyLimit
          ? fetchAdminUsage(keyInput.value, {
            clientId: record.client_id,
            start: dayStart,
            end,
          })
          : Promise.resolve(null),
        hasMonthlyLimit
          ? fetchAdminUsage(keyInput.value, {
            clientId: record.client_id,
            start: monthStart,
            end,
          })
          : Promise.resolve(null),
      ]);

      for (const [row, usage] of [
        [quotaRows.daily, dailyUsage],
        [quotaRows.monthly, monthlyUsage],
      ]) {
        if (!usage) continue;
        const used = Number(usage.total_chars);
        if (!Number.isSafeInteger(used) || used < 0) {
          throw new Error('Máy chủ trả dữ liệu quota không hợp lệ.');
        }
        row.usedCell.textContent = formatQuota(used);
        row.remainingCell.textContent = formatQuota(
          Math.max(0, Number(row.limit) - used)
        );
      }
    } catch (err) {
      for (const row of [quotaRows.daily, quotaRows.monthly]) {
        if (row.limit == null) continue;
        row.usedCell.textContent = 'Không tải được';
        row.remainingCell.textContent = 'Không xác định';
      }
      errorNode.hidden = false;
      errorNode.textContent =
        `Không tải được mức sử dụng quota: ${err?.message || 'Lỗi không xác định.'}`;
    }
  }

  function resetCreateForm() {
    clientInput.value = '';
    projectInput.value = '';
    rpmInput.value = '';
    dailyQuotaInput.value = '';
    monthlyQuotaInput.value = '';

    for (const input of scopeInputs) {
      input.checked = true;
    }
  }

  function updateSnippet() {
    snippetCode.value = newKey.value
      ? buildSnippet(snippetLanguage.value)
      : '';
  }

  function showIssuedKey(result) {
    if (
      typeof result?.api_key !== 'string' ||
      !result.api_key
    ) {
      throw new Error(
        'Máy chủ không trả về key mới. Hãy kiểm tra danh sách trước khi thử lại.'
      );
    }

    clearIssuedKey();

    newKey.value = result.api_key;
    updateSnippet();

    if (
      Array.isArray(result.scopes) &&
      !result.scopes.includes('tts')
    ) {
      dialogStatus.textContent =
        'Key này không có scope tts nên không thể chạy ví dụ Speech.';
    }

    if (!newKeyBox.open) {
      newKeyBox.showModal();
    }
  }

  async function copyText(input, successMessage) {
    if (!input.value) return;

    try {
      await navigator.clipboard.writeText(input.value);
      dialogStatus.textContent = successMessage;
    } catch {
      input.focus();
      input.select();

      dialogStatus.textContent =
        'Nhấn Ctrl+C để sao chép nội dung đã chọn.';
    }
  }

  async function refreshAfterMutation(message) {
    showStatus(message);

    try {
      await loadKeys();
    } catch {
      showStatus(
        `${message} Chưa tải lại được danh sách, hãy bấm Làm mới.`
      );
    }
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
      row.style.marginTop = '12px';
      row.style.flexWrap = 'wrap';

      const info = document.createElement('div');

      const client = document.createElement('strong');

      client.textContent =
        record.client_id || 'Unknown';

      const planBadge = createPlanBadge(record);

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

      const scopes = document.createElement('p');
      scopes.className = 'hint';

      scopes.textContent =
        `Scopes: ${formatScopes(record.scopes)}`;

      const quotaRows = createQuotaTable(record);
      const quotaError = document.createElement('p');
      quotaError.className = 'hint';
      quotaError.hidden = true;

      info.append(
        client,
        planBadge,
        detail,
        scopes,
        quotaRows.table,
        quotaError
      );
      void loadQuotaUsage(record, quotaRows, quotaError);

      // Legacy API keys are managed through environment variables.
      if (record.client_id === 'legacy') {
        const legacyNote = document.createElement('p');
        legacyNote.className = 'hint';

        legacyNote.textContent =
          'Key này được quản lý qua biến môi trường VIENEU_API_KEY.';

        info.appendChild(legacyNote);
      }

      const actions = document.createElement('div');
      actions.className = 'clone-actions';

      const rotateBtn = document.createElement('button');

      rotateBtn.type = 'button';
      rotateBtn.className = 'ghost';
      rotateBtn.textContent = 'Rotate Key';
      rotateBtn.dataset.revoked = String(revoked);
      rotateBtn.dataset.legacy = String(record.client_id === 'legacy');
      rotateBtn.disabled =
        keyActionsDisabled(record) || busy || !unlocked;

      rotateBtn.addEventListener('click', () => {
        if (!unlocked || busy || keyActionsDisabled(record)) return;

        const confirmed = window.confirm(
          `Tạo key mới cho ${record.client_id}?\n` +
          'Key cũ sẽ mất hiệu lực. ' +
          'Các client cần cập nhật sang key mới.'
        );

        if (!confirmed) return;

        runAction(async () => {
          const result = await rotateAdminKey(
            keyInput.value,
            record.client_id
          );

          showIssuedKey(result);

          await refreshAfterMutation(
            'Rotate API Key thành công.'
          );
        });
      });

      const revokeBtn = document.createElement('button');

      revokeBtn.type = 'button';
      revokeBtn.className = 'ghost';

      revokeBtn.textContent = revoked
        ? 'Đã thu hồi'
        : 'Thu hồi';

      revokeBtn.dataset.revoked = String(revoked);
      revokeBtn.dataset.legacy = String(record.client_id === 'legacy');
      revokeBtn.disabled =
        keyActionsDisabled(record) || busy || !unlocked;

      revokeBtn.addEventListener('click', () => {
        if (!unlocked || busy || keyActionsDisabled(record)) return;

        if (!window.confirm(
          `Thu hồi API Key của ${record.client_id}?`
        )) return;

        runAction(async () => {
          await revokeAdminKey(
            keyInput.value,
            record.client_id
          );

          await refreshAfterMutation(
            'Đã thu hồi API Key.'
          );
        });
      });

      actions.append(rotateBtn, revokeBtn);

      if (ENABLE_MOCK_PLAN_UPGRADE && record.plan_id === 'free') {
        const upgradeBtn = document.createElement('button');
        upgradeBtn.type = 'button';
        upgradeBtn.className = 'ghost';
        upgradeBtn.textContent = 'Nâng cấp gói (mock)';
        upgradeBtn.dataset.revoked = String(revoked);
        upgradeBtn.dataset.legacy = String(record.client_id === 'legacy');
        upgradeBtn.disabled = busy || !unlocked || revoked;
        upgradeBtn.addEventListener('click', () => {
          if (!unlocked || busy || keyActionsDisabled(record)) return;
          showStatus(
            'Mock: API đổi gói chưa được backend hỗ trợ; gói chưa thay đổi.'
          );
        });
        actions.appendChild(upgradeBtn);
      }

      row.append(info, actions);

      keyList.appendChild(row);
    }
  }

  loadBtn.addEventListener('click', () => {
    managing = true;

    runAction(async () => {
      if (!keyInput.value.trim()) {
        throw new Error('Vui lòng nhập Admin Key.');
      }

      unlocked = false;
      panel.hidden = true;

      await loadKeys();

      unlocked = true;
      panel.hidden = false;

      showStatus('Truy cập quản trị thành công.');
    });
  });

  logoutBtn.addEventListener('click', () => {
    if (busy) return;

    clearSession();
    managing = false;

    showStatus('Đã đăng xuất quản trị.');
  });

  createBtn.addEventListener('click', () => {
    runAction(async () => {
      if (!unlocked) return;

      const clientId = clientInput.value.trim();
      const project = projectInput.value.trim();

      if (!clientId || clientId.length > 128) {
        throw new Error(
          'Client ID phải có từ 1 đến 128 ký tự.'
        );
      }

      const rpm = readInteger(
        rpmInput,
        'RPM',
        1
      );

      const dailyQuota = readInteger(
        dailyQuotaInput,
        'Quota ngày',
        0
      );

      const monthlyQuota = readInteger(
        monthlyQuotaInput,
        'Quota tháng',
        0
      );

      const scopes = scopeInputs
        .filter((input) => input.checked)
        .map((input) => input.value);

      const payload = {
        client_id: clientId,
        project: project || 'default',
        scopes,
        daily_char_quota: dailyQuota,
        monthly_char_quota: monthlyQuota,
      };

      if (rpm !== null) {
        payload.rate_limit_rpm = rpm;
      }

      const result = await createAdminKey(
        keyInput.value,
        payload
      );

      showIssuedKey(result);

      resetCreateForm();

      await refreshAfterMutation(
        'Tạo API Key thành công.'
      );
    });
  });

  refreshBtn.addEventListener('click', () => {
    runAction(async () => {
      if (!unlocked) return;

      await loadKeys();

      showStatus('Đã cập nhật danh sách API Key.');
    });
  });

  usageBtn.addEventListener('click', () => {
    runAction(async () => {
      if (!unlocked) return;

      const data = await fetchAdminUsage(
        keyInput.value
      );

      usageResult.textContent =
        JSON.stringify(data, null, 2);

      showStatus('Đã tải thống kê sử dụng.');
    });
  });

  copyBtn.addEventListener('click', () => {
    copyText(
      newKey,
      'Đã sao chép API Key.'
    );
  });

  snippetLanguage.addEventListener(
    'change',
    updateSnippet
  );

  copySnippetBtn.addEventListener('click', () => {
    copyText(
      snippetCode,
      'Đã sao chép code tích hợp API.'
    );
  });

  closeKeyBtn.addEventListener('click', () => {
    newKeyBox.close();
  });

  newKeyBox.addEventListener('close', () => {
    if (!newKeyBox.open) {
      clearIssuedKey();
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
      if (
        apiKeyModal instanceof HTMLElement &&
        !apiKeyModal.querySelector('[data-open-admin]')
      ) {
        const button = document.createElement('button');

        button.type = 'button';
        button.className = 'ghost';
        button.textContent = 'Quản trị API Key';
        button.dataset.openAdmin = 'true';

        button.addEventListener('click', () => {
          managing = true;

          apiKeyModal.close?.();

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