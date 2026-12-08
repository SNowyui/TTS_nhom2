import { getApiKey } from './api.js';

const MAX_FILE_BYTES = 10 * 1024 * 1024; // 10 MB

function authHeaders(extra = {}) {
  const headers = { ...extra };
  const key = getApiKey?.();
  if (key) headers['X-API-Key'] = key;
  return headers;
}

function splitLocalText(rawText) {
  const cleaned = String(rawText || '')
    .replace(/\r\n/g, '\n')
    .replace(/^\d+\s*$/gm, '')
    .replace(/\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{2}:\d{2}:\d{2}[,.]\d{3}.*$/gm, '')
    .trim();

  if (!cleaned) return [];
  return cleaned
    .split(/\n\s*\n+/)
    .map((p) => p.replace(/\s*\n+\s*/g, ' ').trim())
    .filter(Boolean);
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

function sleep(ms, signal) {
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

export function initBatch({ getVoices, getSelectedVoice, isModelReady }) {
  const dropzone = document.getElementById('batchDropzone');
  const fileInput = document.getElementById('batchFile');
  const fileLabel = document.getElementById('batchFileLabel');
  const clearBtn = document.getElementById('batchClearBtn');
  const inputEl = document.getElementById('batchInput');
  const voiceSelect = document.getElementById('batchVoice');
  const wavBtn = document.getElementById('batchWavBtn');
  const zipBtn = document.getElementById('batchZipBtn');
  const cancelBtn = document.getElementById('batchCancelBtn');
  const progressWrap = document.getElementById('batchProgressWrap');
  const progressLabel = document.getElementById('batchProgressLabel');
  const progressPct = document.getElementById('batchProgressPct');
  const progressFill = document.getElementById('batchProgressFill');
  const downloadLink = document.getElementById('batchDownloadLink');
  const statusEl = document.getElementById('batchStatus');
  const summaryEl = document.getElementById('batchSummary');
  const listEl = document.getElementById('batchList');

  let segments = [];
  let selectedFile = null;
  let running = false;
  let activeJobId = null;
  let abortController = null;
  let previewTimer = null;

  function setStatus(msg) {
    if (statusEl) statusEl.textContent = msg;
  }

  function setProgress(pct, label = '') {
    const safePct = Math.max(0, Math.min(100, Math.round(pct)));
    progressWrap?.classList.toggle('visible', running || safePct > 0);
    if (progressPct) progressPct.textContent = `${safePct}%`;
    if (progressFill) progressFill.style.width = `${safePct}%`;
    if (label && progressLabel) progressLabel.textContent = label;
  }

  function renderSegments(nextSegments) {
    segments = Array.isArray(nextSegments) ? nextSegments : [];
    if (summaryEl) summaryEl.textContent = `${segments.length} đoạn`;
    if (!listEl) return;
    listEl.innerHTML = '';
    if (!segments.length) return;

    for (const seg of segments) {
      const li = document.createElement('li');
      li.textContent =
        typeof seg === 'string'
          ? seg
          : (seg?.text || seg?.content || seg?.line || JSON.stringify(seg));
      listEl.appendChild(li);
    }
    syncActionButtons();
  }

  function syncActionButtons() {
    const ready = Boolean(isModelReady?.());
    const hasContent =
      Boolean(selectedFile) || Boolean(inputEl?.value.trim()) || segments.length > 0;
    const hasVoice = Boolean(voiceSelect?.value || getSelectedVoice?.());

    if (wavBtn) wavBtn.disabled = !ready || !hasContent || !hasVoice || running;
    if (zipBtn) zipBtn.disabled = !ready || !hasContent || !hasVoice || running;
    if (cancelBtn) cancelBtn.disabled = !running;
    if (clearBtn) clearBtn.disabled = running;
  }

  function populateVoices(voices, preferredId = '') {
    if (!voiceSelect) return;
    const prev = voiceSelect.value;
    voiceSelect.innerHTML = '';

    if (!voices?.length) {
      const opt = document.createElement('option');
      opt.textContent = 'Không có giọng khả dụng';
      voiceSelect.appendChild(opt);
      voiceSelect.disabled = true;
      syncActionButtons();
      return;
    }

    for (const v of voices) {
      const opt = document.createElement('option');
      opt.value = v.id;
      opt.textContent = v.name || v.label || v.id;
      voiceSelect.appendChild(opt);
    }

    const fallback = getVoices?.()?.[0]?.id || '';
    const target = [prev, preferredId, fallback].find(
      (id) => id && voices.some((v) => v.id === id)
    );
    if (target) voiceSelect.value = target;
    voiceSelect.disabled = false;
    syncActionButtons();
  }

  async function requestPreview() {
    const text = inputEl?.value || '';

    if (selectedFile) {
      try {
        const form = new FormData();
        form.append('file', selectedFile);
        const res = await fetch('/api/batch/preview', {
          method: 'POST',
          headers: authHeaders(),
          body: form,
        });
        if (res.ok) {
          const data = await res.json();
          const list = data.segments || data.chunks || data.items || data.lines || [];
          renderSegments(list);
          setStatus(`Đã tách ${segments.length} đoạn từ tệp "${selectedFile.name}".`);
          return;
        }
      } catch {
        // Fallback đọc cục bộ nếu cần
      }

      if (/\.(txt|srt)$/i.test(selectedFile.name)) {
        const raw = await selectedFile.text();
        if (inputEl && !text.trim()) inputEl.value = raw;
        renderSegments(splitLocalText(raw));
        setStatus(`Đã xem trước ${segments.length} đoạn từ "${selectedFile.name}".`);
      } else {
        renderSegments([]);
        setStatus(`Đã chọn tệp "${selectedFile.name}". Nhấn Tạo & Tải để xử lý.`);
      }
      return;
    }

    if (!text.trim()) {
      renderSegments([]);
      setStatus('Nhập văn bản hoặc chọn tệp để xem trước các đoạn.');
      return;
    }

    try {
      const form = new FormData();
      form.append('text', text);
      const res = await fetch('/api/batch/preview', {
        method: 'POST',
        headers: authHeaders(),
        body: form,
      });
      if (res.ok) {
        const data = await res.json();
        const list = data.segments || data.chunks || data.items || data.lines || [];
        renderSegments(list);
        setStatus(`Đã tách ${segments.length} đoạn.`);
        return;
      }
    } catch {
      // Fallback tách đoạn cục bộ
    }

    renderSegments(splitLocalText(text));
    setStatus(`Đã tách ${segments.length} đoạn.`);
  }

  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(requestPreview, 250);
  }

  function handleSelectedFile(file) {
    if (!file) return;
    if (file.size > MAX_FILE_BYTES) {
      setStatus('Tệp vượt quá giới hạn 10 MB.');
      if (fileInput) fileInput.value = '';
      return;
    }
    if (!/\.(txt|srt|docx)$/i.test(file.name)) {
      setStatus('Chỉ hỗ trợ tệp .txt, .srt hoặc .docx.');
      if (fileInput) fileInput.value = '';
      return;
    }

    selectedFile = file;
    if (fileLabel) fileLabel.textContent = `Đã chọn: ${file.name}`;
    if (downloadLink) downloadLink.hidden = true;
    syncActionButtons();
    requestPreview();
  }

  dropzone?.addEventListener('click', (e) => {
    if (running) return;
    if (e.target !== fileInput) {
      fileInput?.click();
    }
  });

  dropzone?.addEventListener('keydown', (e) => {
    if (running) return;
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      fileInput?.click();
    }
  });

  fileInput?.addEventListener('change', () => {
    const file = fileInput.files?.[0];
    if (file) handleSelectedFile(file);
  });

  dropzone?.addEventListener('dragover', (e) => {
    e.preventDefault();
    if (!running) dropzone.classList.add('dragover');
  });

  dropzone?.addEventListener('dragleave', () => {
    dropzone.classList.remove('dragover');
  });

  dropzone?.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('dragover');
    if (running) return;
    const file = e.dataTransfer?.files?.[0];
    if (file && fileInput) {
      const dt = new DataTransfer();
      dt.items.add(file);
      fileInput.files = dt.files;
    }
    if (file) handleSelectedFile(file);
  });

  inputEl?.addEventListener('input', () => {
    if (!inputEl.value.trim()) {
      selectedFile = null;
      if (fileInput) fileInput.value = '';
      if (fileLabel) {
        fileLabel.textContent = 'Kéo thả tệp .txt, .srt, .docx vào đây hoặc bấm để chọn';
      }
    }
    syncActionButtons();
    schedulePreview();
  });

  clearBtn?.addEventListener('click', () => {
    if (running) return;
    selectedFile = null;
    if (fileInput) fileInput.value = '';
    if (inputEl) inputEl.value = '';
    if (fileLabel) {
      fileLabel.textContent = 'Kéo thả tệp .txt, .srt, .docx vào đây hoặc bấm để chọn';
    }
    if (downloadLink) downloadLink.hidden = true;
    setProgress(0, 'Đang chuẩn bị…');
    renderSegments([]);
    setStatus('Nhập văn bản hoặc chọn tệp để xem trước các đoạn.');
    syncActionButtons();
  });

  async function pollJobUntilDone(jobId, signal) {
    while (true) {
      const res = await fetch(`/api/batch/${encodeURIComponent(jobId)}`, {
        method: 'GET',
        headers: authHeaders(),
        signal,
      });
      if (!res.ok) {
        throw new Error(await extractErrorMessage(res));
      }

      const info = await res.json();
      const state = String(info?.status || info?.state || '').toLowerCase();
      const done = Number(info?.done ?? info?.completed ?? info?.processed ?? 0);
      const total = Number(info?.total ?? info?.count ?? segments.length ?? 0);

      let pct = Number(info?.progress);
      if (!Number.isFinite(pct)) {
        pct = total > 0 ? Math.min(95, Math.round((done / total) * 95)) : 35;
      }

      const label =
        total > 0
          ? `Đang tổng hợp (${Math.min(done, total)}/${total} đoạn)…`
          : 'Đang tổng hợp tài liệu…';
      setProgress(pct, label);

      if (['completed', 'done', 'finished', 'ready', 'succeeded'].includes(state)) {
        return info;
      }
      if (['failed', 'error', 'cancelled', 'canceled'].includes(state)) {
        throw new Error(info?.error || info?.detail || `Tác vụ kết thúc với trạng thái: ${state}`);
      }

      await sleep(500, signal);
    }
  }

  async function runBatch(outputMode = 'wav') {
    if (running || !isModelReady?.()) return;
    const voice = voiceSelect?.value || getSelectedVoice?.() || '';
    const text = inputEl?.value.trim() || '';
    if (!selectedFile && !text && !segments.length) return;

    running = true;
    activeJobId = null;
    abortController = new AbortController();
    if (downloadLink) downloadLink.hidden = true;
    syncActionButtons();

    setProgress(
      10,
      outputMode === 'zip' ? 'Đang khởi tạo tác vụ ZIP…' : 'Đang khởi tạo tác vụ WAV ghép…'
    );
    setStatus('Đang gửi yêu cầu xử lý tài liệu…');

    try {
      const formData = new FormData();
      if (voice) formData.append('voice', voice);
      formData.append('output', outputMode);
      if (selectedFile) {
        formData.append('file', selectedFile);
      } else {
        formData.append('text', text);
      }

      const createRes = await fetch('/api/batch', {
        method: 'POST',
        headers: authHeaders(),
        body: formData,
        signal: abortController.signal,
      });

      if (!createRes.ok) {
        throw new Error(await extractErrorMessage(createRes));
      }

      const created = await createRes.json();
      const jobId = created?.id || created?.job_id;
      if (!jobId) {
        throw new Error('Máy chủ không trả về mã tác vụ (job_id).');
      }
      activeJobId = String(jobId);

      await pollJobUntilDone(activeJobId, abortController.signal);

      setProgress(96, 'Đang tải tệp kết quả…');
      const resultRes = await fetch(
        `/api/batch/${encodeURIComponent(activeJobId)}/result`,
        {
          method: 'GET',
          headers: authHeaders(),
          signal: abortController.signal,
        }
      );

      if (!resultRes.ok) {
        throw new Error(await extractErrorMessage(resultRes));
      }

      const blob = await resultRes.blob();
      const ext = outputMode === 'zip' ? 'zip' : 'wav';
      const baseName = (selectedFile?.name || 'vieneu-batch').replace(/\.[^/.]+$/, '');
      const filename = `${baseName}.${ext}`;
      const url = URL.createObjectURL(blob);

      if (downloadLink) {
        downloadLink.href = url;
        downloadLink.download = filename;
        downloadLink.hidden = false;
      }

      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();

      setProgress(100, 'Hoàn tất');
      setStatus(`Đã tạo xong ${filename}.`);
    } catch (err) {
      if (err?.name === 'AbortError') {
        if (activeJobId) {
          fetch(`/api/batch/${encodeURIComponent(activeJobId)}`, {
            method: 'DELETE',
            headers: authHeaders(),
          }).catch(() => {});
        }
        setProgress(0, 'Đã hủy');
        setStatus('Đã hủy tác vụ.');
      } else {
        setProgress(0, 'Lỗi xử lý');
        setStatus(err?.message || 'Không thể xử lý tài liệu.');
      }
    } finally {
      running = false;
      activeJobId = null;
      abortController = null;
      syncActionButtons();
    }
  }

  wavBtn?.addEventListener('click', () => runBatch('wav'));
  zipBtn?.addEventListener('click', () => runBatch('zip'));
  cancelBtn?.addEventListener('click', () => {
    if (running && abortController) abortController.abort();
  });

  setProgress(0, 'Đang chuẩn bị…');
  syncActionButtons();

  return {
    populateVoices,
    syncActionButtons,
    startDefault: () => runBatch('wav'),
    isRunning: () => running,
    cancel: () => {
      if (running && abortController) abortController.abort();
    },
  };
}