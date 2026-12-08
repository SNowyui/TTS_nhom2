const PREVIEW_SAMPLE = 'Xin chào, đây là bản nghe thử giọng đọc từ VieNeu TTS.';

function normalizeVoice(item, index) {
  if (typeof item === 'string') {
    return { id: item, name: item, meta: `Voice #${index + 1}` };
  }
  const id = item.id ?? item.voice_id ?? item.name ?? String(index);
  const name = item.name ?? item.label ?? item.title ?? id;
  const metaParts = [];
  if (item.region || item.accent) metaParts.push(item.region || item.accent);
  if (item.style || item.gender) metaParts.push(item.style || item.gender);
  if (item.cloned || item.is_cloned || item.type === 'cloned') metaParts.push('Cloned');
  return {
    id: String(id),
    name: String(name),
    meta: metaParts.join(' · ') || 'Preset / Custom',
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

      if (typeof onPreviewVoice === 'function') {
        const previewBtn = document.createElement('button');
        previewBtn.type = 'button';
        previewBtn.className = 'ghost';
        previewBtn.textContent = 'Nghe thử';
        previewBtn.addEventListener('click', () => onPreviewVoice(v.id, PREVIEW_SAMPLE));
        actions.appendChild(previewBtn);
      }

      const selectBtn = document.createElement('button');
      selectBtn.type = 'button';
      selectBtn.textContent = 'Dùng giọng này';
      selectBtn.addEventListener('click', () => {
        if (typeof onSelectVoice === 'function') onSelectVoice(v.id);
      });
      actions.appendChild(selectBtn);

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

  cloneBtn?.addEventListener('click', async () => {
    const voiceName = (nameEl?.value || '').trim();
    const file = fileEl?.files?.[0];
    if (!voiceName || !file) {
      if (msgEl) msgEl.textContent = 'Nhập tên giọng và chọn file audio (3–8s).';
      return;
    }

    cloneBtn.disabled = true;
    if (msgEl) msgEl.textContent = 'Đang clone giọng…';
    try {
      await cloneVoice(voiceName, file);
      if (nameEl) nameEl.value = '';
      if (fileEl) fileEl.value = '';
      if (msgEl) msgEl.textContent = `Đã thêm giọng "${voiceName}".`;
      await refresh();
    } catch (err) {
      if (msgEl) msgEl.textContent = `Lỗi clone giọng: ${err.message || err}`;
    } finally {
      cloneBtn.disabled = false;
    }
  });

  return { refresh, render, setVoices };
}