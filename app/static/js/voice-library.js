import { getApiKey } from './api.js';

const PREVIEW_SAMPLE = 'Xin chào, đây là bản nghe thử giọng đọc từ VieNeu TTS.';

function authHeaders(extra = {}) {
  const headers = { ...extra };
  const key = getApiKey?.();
  if (key) headers['X-API-Key'] = key;
  return headers;
}

async function extractErrorMessage(res) {
  const raw = await res.text().catch(() => '');
  if (!raw) return `Lỗi máy chủ (${res.status})`;
  try {
    const parsed = JSON.parse(raw);
    if (typeof parsed?.detail === 'string') return parsed.detail;
    if (Array.isArray(parsed?.detail)) {
      return parsed.detail.map((item) => item?.msg || JSON.stringify(item)).join('; ');
    }
    return parsed?.message || raw;
  } catch {
    return raw;
  }
}

async function requestVoiceMutation(url, method, body = null) {
  const headers = authHeaders(body ? { 'Content-Type': 'application/json' } : {});
  const res = await fetch(url, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });

  if (res.status === 401) {
    const msg = await extractErrorMessage(res);
    window.dispatchEvent(
      new CustomEvent('vieneu:auth-required', {
        detail: { message: msg || 'API Key không hợp lệ hoặc bị thiếu (401).' },
      })
    );
    throw new Error(msg || 'Yêu cầu xác thực API Key (401).');
  }

  if (!res.ok) {
    throw new Error(await extractErrorMessage(res));
  }

  const contentType = res.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    return res.json().catch(() => ({}));
  }
  return {};
}

function normalizeVoice(item, index) {
  if (typeof item === 'string') {
    return {
      id: item,
      name: item,
      meta: `Voice #${index + 1} · Preset`,
      isCustom: false,
    };
  }
  const id = item.id ?? item.voice_id ?? item.name ?? String(index);
  const name = item.name ?? item.label ?? item.title ?? id;
  const isCustom = Boolean(item.is_custom ?? item.cloned ?? item.is_cloned ?? item.type === 'cloned');

  const metaParts = [];
  if (item.region || item.accent) metaParts.push(item.region || item.accent);
  if (item.style || item.gender) metaParts.push(item.style || item.gender);
  metaParts.push(isCustom ? 'Custom' : 'Preset');

  return {
    id: String(id),
    name: String(name),
    meta: metaParts.join(' · '),
    isCustom,
  };
}

export function initVoiceLibrary({
  fetchVoices,
  cloneVoice,
  onSelectVoice,
  onVoicesUpdated,
  onPreviewVoice,
}) {
  const listEl = document.getElementById('voiceLibraryList');
  const searchEl = document.getElementById('voiceSearch');
  const refreshBtn = document.getElementById('refreshVoicesBtn');
  const nameEl = document.getElementById('libCloneName');
  const fileEl = document.getElementById('libCloneFile');
  const cloneBtn = document.getElementById('libCloneBtn');
  const msgEl = document.getElementById('libCloneMsg');

  let voices = [];
  let busyId = null;

  function setActionMessage(msg) {
    if (msgEl) msgEl.textContent = msg;
  }

  async function handleRenameVoice(voice) {
    if (!voice?.isCustom || busyId) return;
    const nextName = window.prompt('Nhập tên mới cho giọng tùy chỉnh:', voice.name);
    if (nextName === null) return;
    const trimmed = nextName.trim();
    if (!trimmed || trimmed === voice.name) return;

    busyId = voice.id;
    render();
    setActionMessage(`Đang đổi tên giọng "${voice.name}"…`);
    try {
      await requestVoiceMutation(`/api/voices/${encodeURIComponent(voice.id)}`, 'PATCH', {
        name: trimmed,
      });
      setActionMessage(`Đã đổi tên giọng thành "${trimmed}".`);
      await refresh();
    } catch (err) {
      setActionMessage(`Lỗi đổi tên giọng: ${err.message || err}`);
    } finally {
      busyId = null;
      render();
    }
  }

  async function handleDeleteVoice(voice) {
    if (!voice?.isCustom || busyId) return;
    const confirmed = window.confirm(`Bạn có chắc muốn xóa giọng "${voice.name}" không?`);
    if (!confirmed) return;

    busyId = voice.id;
    render();
    setActionMessage(`Đang xóa giọng "${voice.name}"…`);
    try {
      await requestVoiceMutation(`/api/voices/${encodeURIComponent(voice.id)}`, 'DELETE');
      setActionMessage(`Đã xóa giọng "${voice.name}".`);
      await refresh();
    } catch (err) {
      setActionMessage(`Lỗi xóa giọng: ${err.message || err}`);
    } finally {
      busyId = null;
      render();
    }
  }

  function render() {
    if (!listEl) return;
    const q = (searchEl?.value || '').trim().toLowerCase();
    const filtered = q
      ? voices.filter(
          (v) => v.name.toLowerCase().includes(q) || v.meta.toLowerCase().includes(q)
        )
      : voices;

    if (!filtered.length) {
      listEl.innerHTML = '<span class="hint">Không tìm thấy giọng phù hợp.</span>';
      return;
    }

    listEl.innerHTML = '';
    for (const v of filtered) {
      const item = document.createElement('div');
      item.className = 'row';
      item.style.justifyContent = 'space-between';
      item.style.padding = '8px 0';
      item.style.borderBottom = '1px solid rgba(255,255,255,0.08)';

      const info = document.createElement('div');
      const title = document.createElement('div');
      title.textContent = v.name;
      const sub = document.createElement('div');
      sub.className = 'hint';
      sub.textContent = v.meta;
      info.append(title, sub);

      const actions = document.createElement('div');
      actions.className = 'row';
      actions.style.gap = '8px';

      const isRowBusy = busyId === v.id;

      if (typeof onPreviewVoice === 'function') {
        const previewBtn = document.createElement('button');
        previewBtn.type = 'button';
        previewBtn.className = 'ghost';
        previewBtn.textContent = 'Nghe thử';
        previewBtn.disabled = Boolean(busyId);
        previewBtn.addEventListener('click', () => onPreviewVoice(v.id, PREVIEW_SAMPLE));
        actions.appendChild(previewBtn);
      }

      const selectBtn = document.createElement('button');
      selectBtn.type = 'button';
      selectBtn.textContent = 'Dùng giọng này';
      selectBtn.disabled = Boolean(busyId);
      selectBtn.addEventListener('click', () => {
        if (typeof onSelectVoice === 'function') onSelectVoice(v.id);
      });
      actions.appendChild(selectBtn);

      if (v.isCustom) {
        const renameBtn = document.createElement('button');
        renameBtn.type = 'button';
        renameBtn.className = 'ghost';
        renameBtn.textContent = isRowBusy ? 'Đang lưu…' : 'Đổi tên';
        renameBtn.disabled = Boolean(busyId);
        renameBtn.addEventListener('click', () => handleRenameVoice(v));
        actions.appendChild(renameBtn);

        const deleteBtn = document.createElement('button');
        deleteBtn.type = 'button';
        deleteBtn.className = 'ghost';
        deleteBtn.textContent = isRowBusy ? 'Đang xóa…' : 'Xóa';
        deleteBtn.disabled = Boolean(busyId);
        deleteBtn.addEventListener('click', () => handleDeleteVoice(v));
        actions.appendChild(deleteBtn);
      }

      item.append(info, actions);
      listEl.appendChild(item);
    }
  }

  function setVoices(nextVoices) {
    const rawList = Array.isArray(nextVoices) ? nextVoices : (nextVoices?.voices || []);
    voices = rawList.map(normalizeVoice);
    render();
  }

  async function refresh() {
    if (!listEl) return;
    listEl.innerHTML = '<span class="hint">Đang tải danh sách giọng…</span>';
    try {
      const data = await fetchVoices();
      const rawList = Array.isArray(data) ? data : (data?.voices || []);
      voices = rawList.map(normalizeVoice);
      render();
      if (typeof onVoicesUpdated === 'function') onVoicesUpdated(voices);
    } catch (err) {
      listEl.innerHTML = `<span class="err">Lỗi tải danh sách giọng: ${err.message || err}</span>`;
    }
  }

  searchEl?.addEventListener('input', render);
  refreshBtn?.addEventListener('click', refresh);

  const clearCloneMsg = () => {
    if (msgEl) msgEl.textContent = '';
  };
  nameEl?.addEventListener('input', clearCloneMsg);
  fileEl?.addEventListener('change', clearCloneMsg);

  if (cloneBtn && typeof cloneVoice === 'function') {
    cloneBtn.addEventListener('click', async () => {
      const voiceName = (nameEl?.value || '').trim();
      const file = fileEl?.files?.[0];
      if (!voiceName || !file) {
        setActionMessage('Nhập tên giọng và chọn file audio (3–8s).');
        return;
      }

      cloneBtn.disabled = true;
      setActionMessage('Đang clone giọng…');
      try {
        await cloneVoice(voiceName, file);
        if (nameEl) nameEl.value = '';
        if (fileEl) fileEl.value = '';
        setActionMessage(`Đã thêm giọng "${voiceName}".`);
        await refresh();
      } catch (err) {
        setActionMessage(`Lỗi clone giọng: ${err.message || err}`);
      } finally {
        cloneBtn.disabled = false;
      }
    });
  }

  return { refresh, render, setVoices };
}