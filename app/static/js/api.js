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
  window.dispatchEvent(new CustomEvent('vieneu:auth-required', { detail: { message } }));
}

function friendlyNetworkError(err) {
  if (err && err.name === 'AbortError') return err;
  const msg = String(err?.message || err || '');
  if (!navigator.onLine || msg.includes('Failed to fetch') || msg.includes('NetworkError') || msg.includes('Load failed')) {
    return new Error('Mất kết nối mạng hoặc không thể liên lạc tới máy chủ VieNeu-TTS. Vui lòng kiểm tra kết nối và thử lại.');
  }
  return err instanceof Error ? err : new Error(msg || 'Đã xảy ra lỗi không xác định.');
}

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

  if (res.status === 401) {
    notifyAuthRequired('Thiếu hoặc sai mã X-API-Key.');
    throw new Error('Máy chủ yêu cầu X-API-Key hợp lệ (401).');
  }
  if (res.status === 429) {
    throw new Error('Hàng đợi xử lý CPU đang đầy, vui lòng đợi vài giây rồi thử lại (429).');
  }
  return res;
}

async function readErrorDetail(res, fallback) {
  const detail = await res.json().catch(() => null);
  return (detail && detail.detail) || fallback || `Lỗi máy chủ (${res.status})`;
}

export async function fetchStatus(signal) {
  const res = await apiFetch('/api/status', { signal });
  if (!res.ok) throw new Error(await readErrorDetail(res, 'Không lấy được trạng thái máy chủ'));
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
    const cleanup = () => signal?.removeEventListener('abort', onAbort);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

export async function retryAfterJapaneseLoad(send, voice, signal) {
  const response = await send();
  const retry = Number(response.headers.get('Retry-After'));
  if (!voice?.startsWith('ja:') || response.status !== 503 || !(retry > 0)) return response;

  while (true) {
    await sleep(retry * 1000, signal);
    const { japanese } = await fetchStatus(signal);
    if (japanese?.state === 'ready') return send();
    if (japanese?.state !== 'loading') {
      throw new Error(japanese?.error || 'Không thể tải mô hình tiếng Nhật. Hãy thử lại.');
    }
  }
}

export async function fetchVoices() {
  const res = await apiFetch('/api/voices');
  if (!res.ok) throw new Error(await readErrorDetail(res, 'Không tải được danh sách giọng'));
  const data = await res.json();
  return data.voices || [];
}

export async function requestSpeech({ text, voice, stream, signal }) {
  const send = () => apiFetch('/api/speech', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, voice, stream }),
    signal,
  });
  const res = await retryAfterJapaneseLoad(send, voice, signal);
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `Tổng hợp giọng thất bại (${res.status})`));
  }
  return res;
}

export async function cloneVoice({ name, file }) {
  const form = new FormData();
  form.append('name', name);
  form.append('audio', file);
  const res = await apiFetch('/api/voices', { method: 'POST', body: form });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, `Nhân bản giọng thất bại (${res.status})`));
  }
  return res.json();
}

export async function renameVoice(voiceId, name) {
  const res = await apiFetch(`/api/voices/${encodeURIComponent(voiceId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  if (!res.ok) throw new Error(await readErrorDetail(res, 'Đổi tên giọng thất bại'));
  return res.json();
}

export async function deleteVoice(voiceId) {
  const res = await apiFetch(`/api/voices/${encodeURIComponent(voiceId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error(await readErrorDetail(res, 'Xóa giọng thất bại'));
  return res.json();
}

// --- BATCH / DOC / SRT APIs ---

export async function previewBatch({ file, text, signal }) {
  const form = new FormData();
  if (file) form.append('file', file);
  else form.append('text', text || '');

  const res = await apiFetch('/api/batch/preview', {
    method: 'POST',
    body: form,
    signal,
  });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, 'Không thể phân tích nội dung tài liệu'));
  }
  return res.json();
}

export async function startBatch({ file, text, voice, output }) {
  const form = new FormData();
  if (file) form.append('file', file);
  else form.append('text', text || '');
  if (voice) form.append('voice', voice);
  form.append('output', output || 'wav');

  const send = () => apiFetch('/api/batch', {
    method: 'POST',
    body: form,
  });
  const res = await retryAfterJapaneseLoad(send, voice);
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, 'Không thể bắt đầu tác vụ đọc tài liệu'));
  }
  return res.json();
}

export async function fetchBatchStatus(jobId) {
  const res = await apiFetch(`/api/batch/${encodeURIComponent(jobId)}`);
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, 'Không kiểm tra được tiến độ tác vụ'));
  }
  return res.json();
}

export async function cancelBatch(jobId) {
  const res = await apiFetch(`/api/batch/${encodeURIComponent(jobId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, 'Không thể hủy tác vụ'));
  }
  return res.json();
}

export async function fetchBatchResultBlob(jobId) {
  const res = await apiFetch(`/api/batch/${encodeURIComponent(jobId)}/result`);
  if (!res.ok) {
    throw new Error(await readErrorDetail(res, 'Không tải được tệp kết quả'));
  }
  return res.blob();
}

// --- SETTINGS & DESKTOP SHUTDOWN APIs ---

export async function fetchServerSettings() {
  const res = await apiFetch('/api/settings');
  if (!res.ok) throw new Error(await readErrorDetail(res, 'Không tải được cấu hình máy chủ'));
  return res.json();
}

export async function updateServerSettings(payload) {
  const res = await apiFetch('/api/settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await readErrorDetail(res, 'Lưu cấu hình thất bại'));
  return res.json();
}

export async function shutdownDesktopApp() {
  const res = await apiFetch('/api/shutdown', { method: 'POST' });
  if (!res.ok) throw new Error(await readErrorDetail(res, 'Không thể tắt ứng dụng'));
  return res.json();
}
