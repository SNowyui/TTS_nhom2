const API_KEY_STORAGE = 'vieneu.api_key';

export function getApiKey() {
  try {
    return localStorage.getItem(API_KEY_STORAGE) || '';
  } catch {
    return '';
  }
}

export function setApiKey(key) {
  try {
    const clean = (key || '').trim();
    if (clean) localStorage.setItem(API_KEY_STORAGE, clean);
    else localStorage.removeItem(API_KEY_STORAGE);
  } catch {
    /* ignore storage errors */
  }
}

function buildHeaders(extra = {}) {
  const headers = { ...extra };
  const key = getApiKey();
  if (key) headers['X-API-Key'] = key;
  return headers;
}

function notifyAuthRequired(message) {
  window.dispatchEvent(
    new CustomEvent('vieneu:auth-required', {
      detail: { message }
    })
  );
}

function friendlyNetworkError(err) {
  if (err && err.name === 'AbortError') return err;

  const msg = String(err?.message || err || '');

  if (
    !navigator.onLine ||
    msg.includes('Failed to fetch') ||
    msg.includes('NetworkError') ||
    msg.includes('Load failed')
  ) {
    return new Error(
      'Mất kết nối mạng hoặc không thể liên lạc tới máy chủ VieNeu-TTS. Vui lòng kiểm tra kết nối và thử lại.'
    );
  }

  return err instanceof Error
    ? err
    : new Error(msg || 'Đã xảy ra lỗi không xác định.');
}

function formatDetailValue(detail, fallback) {
  if (!detail) return fallback;
  if (typeof detail === 'string') return detail;

  if (Array.isArray(detail)) {
    const parts = detail.map((item) => {
      if (typeof item === 'string') return item;

      if (item && typeof item === 'object') {
        const loc = Array.isArray(item.loc)
          ? item.loc.slice(1).join('.')
          : '';

        const msg =
          item.msg || item.message || JSON.stringify(item);

        return loc ? `${loc}: ${msg}` : msg;
      }

      return String(item);
    });

    return parts.filter(Boolean).join('; ') || fallback;
  }

  if (typeof detail === 'object') {
    if (typeof detail.message === 'string') return detail.message;
    if (typeof detail.error === 'string') return detail.error;

    try {
      return JSON.stringify(detail);
    } catch {
      return fallback;
    }
  }

  return String(detail);
}

// --- COMMON API REQUEST ---

async function apiFetch(url, options = {}) {
  let res;

  try {
    res = await fetch(url, {
      ...options,
      headers: buildHeaders(options.headers || {}),
    });
  } catch (err) {
    throw friendlyNetworkError(err);
  }

  // Missing, invalid or revoked API key
  if (res.status === 401) {
    notifyAuthRequired(
      'API Key bị thiếu, không hợp lệ hoặc đã bị thu hồi.'
    );

    throw new Error(
      'Vui lòng nhập API Key hợp lệ (401).'
    );
  }

  if (res.status === 429) {
    const data = await res.clone().json().catch(() => ({}));
    const retryAfterMs = getRetryAfterMs(res);
    const requestId = res.headers.get('X-Request-ID');

    const wait =
      ` Vui lòng thử lại sau ${Math.ceil(retryAfterMs / 1000)} giây.`;
    const requestReference = requestId
      ? ` Mã yêu cầu: ${requestId}.`
      : '';

    let code = 'queue_full';
    let message = 'Hàng đợi xử lý của máy chủ đang đầy (429).' + wait;

    if (data?.code === 'rate_limit_exceeded') {
      code = data.code;
      message = 'Bạn đã vượt giới hạn số lượt gọi API (429).' + wait;
    } else if (data?.code === 'character_quota_exceeded') {
      code = data.code;
      const period = data.period === 'daily'
        ? 'ngày'
        : data.period === 'monthly'
          ? 'tháng'
          : '';
      message =
        `Bạn đã vượt quota ký tự${period ? ` ${period}` : ''} (429).` +
        wait;
    }

    const error = new Error(message + requestReference);
    error.status = 429;
    error.code = code;
    if (data?.code === 'character_quota_exceeded') {
      error.period = data.period;
    }
    error.retryAfterMs = retryAfterMs;
    if (requestId) error.requestId = requestId;

    throw error;
  }

  if (res.status === 403 || res.status === 413) {
    const data = await res.clone().json().catch(() => ({}));
    const requestId = res.headers.get('X-Request-ID');

    if (res.status === 403 && data?.code === 'plan_restricted') {
      const error = new Error(
        'Gói hiện tại không cho phép thao tác này (403 plan_restricted).' +
        (requestId ? ` Mã yêu cầu: ${requestId}.` : '')
      );
      error.status = 403;
      error.code = data.code;
      if (requestId) error.requestId = requestId;
      throw error;
    }

    if (res.status === 413) {
      const detail = formatDetailValue(
        data?.detail,
        'Nội dung hoặc tệp vượt giới hạn cho phép.'
      );
      const error = new Error(
        `${detail} (413).` +
        (requestId ? ` Mã yêu cầu: ${requestId}.` : '')
      );
      error.status = 413;
      error.code = data?.code || 'payload_too_large';
      if (requestId) error.requestId = requestId;
      throw error;
    }
  }

  return res;
}
export function getRetryAfterMs(res) {
  const raw = res.headers.get('Retry-After');

  if (raw !== null && raw.trim() !== '') {
    const seconds = Number(raw);

    if (Number.isFinite(seconds) && seconds >= 0) {
      return Math.max(1000, seconds * 1000);
    }
  }

  return 5000;
}
async function readErrorDetail(res, fallback) {
  const defaultMsg = fallback || `Lỗi máy chủ (${res.status})`;
  const rawText = await res.text().catch(() => '');

  if (!rawText) return defaultMsg;

  try {
    const parsed = JSON.parse(rawText);

    if (parsed && typeof parsed === 'object') {
      if ('detail' in parsed) {
        return formatDetailValue(parsed.detail, defaultMsg);
      }

      if ('error' in parsed) {
        return formatDetailValue(parsed.error, defaultMsg);
      }

      if ('message' in parsed) {
        return formatDetailValue(parsed.message, defaultMsg);
      }
    }

    return rawText;
  } catch {
    return rawText;
  }
}

// --- SERVER STATUS ---

export async function fetchStatus(signal) {
  const res = await apiFetch('/api/status', { signal });

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không lấy được trạng thái máy chủ'
      )
    );
  }

  return res.json();
}

export function sleep(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }

    const timer = setTimeout(() => {
      cleanup();
      resolve();
    }, ms);

    const onAbort = () => {
      clearTimeout(timer);
      cleanup();
      reject(new DOMException('Aborted', 'AbortError'));
    };

    const cleanup = () =>
      signal?.removeEventListener('abort', onAbort);

    signal?.addEventListener(
      'abort',
      onAbort,
      { once: true }
    );
  });
}

// --- JAPANESE MODEL ---

export async function retryAfterJapaneseLoad(
  send,
  voice,
  signal
) {
  const response = await send();

  if (
    !voice?.startsWith('ja:') ||
    response.status !== 503
  ) {
    return response;
  }

  const retry = Number(
    response.headers.get('Retry-After')
  );

  if (!Number.isFinite(retry) || retry <= 0) {
    return response;
  }

  while (true) {
    await sleep(retry * 1000, signal);

    const { japanese, state, error } =
      await fetchStatus(signal);

    if (state === 'error') {
      throw new Error(
        error || 'Không nạp được mô hình.'
      );
    }

    if (japanese?.state === 'ready') {
      if (state === 'loading') continue;
      return send();
    }

    if (japanese?.state !== 'loading') {
      throw new Error(
        japanese?.error ||
        'Không thể tải mô hình tiếng Nhật. Hãy thử lại.'
      );
    }
  }
}

// --- VOICE & SPEECH APIs ---

export async function fetchVoices() {
  const res = await apiFetch('/api/voices');

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không tải được danh sách giọng'
      )
    );
  }

  const data = await res.json();
  return data.voices || [];
}

export async function requestSpeech({
  text,
  voice,
  stream,
  signal
}) {
  const send = () => apiFetch('/api/speech', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({
      text,
      voice,
      stream
    }),
    signal,
  });

  const res = await retryAfterJapaneseLoad(
    send,
    voice,
    signal
  );

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        `Tổng hợp giọng thất bại (${res.status})`
      )
    );
  }

  return res;
}

export async function cloneVoice(arg1, arg2) {
  const isObj =
    arg1 &&
    typeof arg1 === 'object' &&
    !('name' in arg1 && arg2 instanceof File);

  const name = isObj ? arg1.name : arg1;
  const file = isObj ? arg1.file : arg2;

  const form = new FormData();
  form.append('name', name);

  if (file) form.append('audio', file);

  const res = await apiFetch('/api/voices', {
    method: 'POST',
    body: form
  });

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        `Nhân bản giọng thất bại (${res.status})`
      )
    );
  }

  return res.json();
}

export async function renameVoice(voiceId, name) {
  const res = await apiFetch(
    `/api/voices/${encodeURIComponent(voiceId)}`,
    {
      method: 'PATCH',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ name }),
    }
  );

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Đổi tên giọng thất bại'
      )
    );
  }

  return res.json();
}

export async function deleteVoice(voiceId) {
  const res = await apiFetch(
    `/api/voices/${encodeURIComponent(voiceId)}`,
    {
      method: 'DELETE'
    }
  );

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Xóa giọng thất bại'
      )
    );
  }

  return res.json();
}

// --- BATCH / DOC / SRT APIs ---

export async function previewBatch({
  file,
  text,
  signal
}) {
  const form = new FormData();

  if (file) form.append('file', file);
  else form.append('text', text || '');

  const res = await apiFetch('/api/batch/preview', {
    method: 'POST',
    body: form,
    signal,
  });

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không thể phân tích nội dung tài liệu'
      )
    );
  }

  return res.json();
}

export async function startBatch({
  file,
  text,
  voice,
  output
}) {
  const form = new FormData();

  if (file) form.append('file', file);
  else form.append('text', text || '');

  if (voice) form.append('voice', voice);

  form.append('output', output || 'wav');

  const send = () => apiFetch('/api/batch', {
    method: 'POST',
    body: form,
  });

  const res = await retryAfterJapaneseLoad(
    send,
    voice
  );

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không thể bắt đầu tác vụ đọc tài liệu'
      )
    );
  }

  return res.json();
}

export async function fetchBatchStatus(jobId) {
  const res = await apiFetch(
    `/api/batch/${encodeURIComponent(jobId)}`
  );

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không kiểm tra được tiến độ tác vụ'
      )
    );
  }

  return res.json();
}

export async function cancelBatch(jobId) {
  const res = await apiFetch(
    `/api/batch/${encodeURIComponent(jobId)}`,
    {
      method: 'DELETE'
    }
  );

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không thể hủy tác vụ'
      )
    );
  }

  return res.json();
}

export async function fetchBatchResultBlob(jobId) {
  const res = await apiFetch(
    `/api/batch/${encodeURIComponent(jobId)}/result`
  );

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không tải được tệp kết quả'
      )
    );
  }

  return res.blob();
}

// --- SETTINGS & DESKTOP SHUTDOWN APIs ---

export async function fetchServerSettings() {
  const res = await apiFetch('/api/settings');

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không tải được cấu hình máy chủ'
      )
    );
  }

  return res.json();
}

export async function updateServerSettings(payload) {
  const res = await apiFetch('/api/settings', {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify(payload),
  });

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Lưu cấu hình thất bại'
      )
    );
  }

  return res.json();
}

export async function shutdownDesktopApp() {
  const res = await apiFetch('/api/shutdown', {
    method: 'POST'
  });

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        'Không thể tắt ứng dụng'
      )
    );
  }

  return res.json();
}

// --- SERVER ADMIN APIs ---

// Admin key is not stored in localStorage.
async function adminFetch(
  url,
  adminKey,
  options = {}
) {
  const key = (adminKey || '').trim();

  if (!key) {
    throw new Error('Vui lòng nhập Admin Key.');
  }

  let res;

  try {
    res = await fetch(url, {
      ...options,
      cache: 'no-store',
      headers: {
        ...(options.headers || {}),
        'X-Admin-Key': key,
      },
    });
  } catch (err) {
    throw friendlyNetworkError(err);
  }

  if (res.status === 403) {
    throw new Error(
      'Admin Key không hợp lệ hoặc quyền quản trị chưa được cấu hình (403).'
    );
  }

  if (!res.ok) {
    throw new Error(
      await readErrorDetail(
        res,
        `Yêu cầu quản trị thất bại (${res.status})`
      )
    );
  }

  return res.json();
}

// List API keys
export async function fetchAdminKeys(adminKey) {
  return adminFetch(
    '/api/admin/keys',
    adminKey
  );
}

// Create API key
export async function createAdminKey(
  adminKey,
  payload
) {
  return adminFetch(
    '/api/admin/keys',
    adminKey,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify(payload),
    }
  );
}

// Revoke API key
export async function revokeAdminKey(
  adminKey,
  clientId
) {
  return adminFetch(
    `/api/admin/keys/${encodeURIComponent(clientId)}/revoke`,
    adminKey,
    {
      method: 'POST'
    }
  );
}

// Fetch usage statistics
export async function fetchAdminUsage(adminKey, filters = {}) {
  const params = new URLSearchParams();
  if (filters.clientId) params.set('client_id', filters.clientId);
  if (filters.start) params.set('start', filters.start);
  if (filters.end) params.set('end', filters.end);
  const query = params.toString();

  return adminFetch(
    `/api/admin/usage${query ? `?${query}` : ''}`,
    adminKey
  );
}

// Rotate API key
export async function rotateAdminKey(adminKey, clientId) {
  return adminFetch(
    `/api/admin/keys/${encodeURIComponent(clientId)}/rotate`,
    adminKey,
    {
      method: 'POST',
    }
  );
}
