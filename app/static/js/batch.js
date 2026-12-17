import {
  getApiKey,
  getRetryAfterMs,
  retryAfterJapaneseLoad,
  sleep,
} from './api.js';

const MAX_FILE_BYTES = 10 * 1024 * 1024;
const CREATE_TIMEOUT_MS = 30_000;
const COMPLETE_HIDE_MS = 1500;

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

    if (typeof parsed?.detail === 'string') {
      return parsed.detail;
    }

    if (Array.isArray(parsed?.detail)) {
      return parsed.detail
        .map((item) => item?.msg || JSON.stringify(item))
        .join('; ');
    }

    return parsed?.message || raw;
  } catch {
    return raw;
  }
}

async function ensureAuthorized(res) {
  if (res.status === 401) {
    const msg = await extractErrorMessage(res);

    window.dispatchEvent(
      new CustomEvent('vieneu:auth-required', {
        detail: {
          message:
            msg || 'API Key không hợp lệ hoặc bị thiếu (401).',
        },
      })
    );

    throw new Error(msg || 'Yêu cầu xác thực API Key (401).');
  }

  return res;
}

async function fetchWithTimeout(
  url,
  options,
  timeoutMs,
  parentSignal
) {
  if (parentSignal?.aborted) {
    throw new DOMException('Aborted', 'AbortError');
  }

  const controller = new AbortController();
  let timedOut = false;

  const onParentAbort = () => controller.abort();

  parentSignal?.addEventListener(
    'abort',
    onParentAbort,
    { once: true }
  );

  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    const res = await fetch(url, {
      ...options,
      signal: controller.signal,
    });

    return await ensureAuthorized(res);
  } catch (err) {
    if (timedOut) {
      throw new Error(
        'Máy chủ phản hồi quá lâu khi tạo tác vụ batch.'
      );
    }

    throw err;
  } finally {
    clearTimeout(timer);
    parentSignal?.removeEventListener(
      'abort',
      onParentAbort
    );
  }
}

// Retry GET requests without losing the current job ID.
export async function fetchBatchGetWithRetry(
  url,
  options,
  timeoutMs,
  signal,
  onWait = () => {}
) {
  while (true) {
    if (signal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }

    const res = await fetchWithTimeout(
      url,
      options,
      timeoutMs,
      signal
    );

    if (res.status !== 429) {
      return res;
    }

    const waitMs = getRetryAfterMs(res);

    await res.text().catch(() => '');

    onWait(waitMs);

    await sleep(waitMs, signal);
  }
}

export function initBatch({
  getVoices,
  getSelectedVoice,
  isModelReady,
}) {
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

  if (downloadLink) downloadLink.hidden = true;

  let segments = [];
  let selectedFile = null;
  let running = false;
  let activeJobId = null;
  let abortController = null;
  let previewTimer = null;
  let hideProgressTimer = null;
  let activeDownloadUrl = null;

  function revokeActiveDownloadUrl() {
    if (activeDownloadUrl) {
      URL.revokeObjectURL(activeDownloadUrl);
      activeDownloadUrl = null;
    }

    if (downloadLink) {
      downloadLink.hidden = true;
      downloadLink.removeAttribute('href');
    }
  }

  function clearHideProgressTimer() {
    if (hideProgressTimer) {
      clearTimeout(hideProgressTimer);
      hideProgressTimer = null;
    }
  }

  function setStatus(msg, variant = 'normal') {
    if (!statusEl) return;

    statusEl.textContent = msg;

    if (variant === 'success') {
      statusEl.style.display = 'inline-flex';
      statusEl.style.alignItems = 'center';
      statusEl.style.gap = '6px';
      statusEl.style.marginTop = '8px';
      statusEl.style.padding = '7px 12px';
      statusEl.style.borderRadius = '8px';
      statusEl.style.fontSize = '14px';
      statusEl.style.fontWeight = '600';
      statusEl.style.color = '#6ee7b7';
      statusEl.style.background = 'rgba(16, 185, 129, 0.14)';
      statusEl.style.border = '1px solid rgba(52, 211, 153, 0.45)';
    } else if (variant === 'error') {
      statusEl.style.display = 'inline-flex';
      statusEl.style.alignItems = 'center';
      statusEl.style.marginTop = '8px';
      statusEl.style.padding = '7px 12px';
      statusEl.style.borderRadius = '8px';
      statusEl.style.fontSize = '13.5px';
      statusEl.style.fontWeight = '600';
      statusEl.style.color = '#fca5a5';
      statusEl.style.background = 'rgba(239, 68, 68, 0.14)';
      statusEl.style.border = '1px solid rgba(248, 113, 113, 0.4)';
    } else {
      statusEl.style.display = '';
      statusEl.style.alignItems = '';
      statusEl.style.gap = '';
      statusEl.style.marginTop = '';
      statusEl.style.padding = '';
      statusEl.style.borderRadius = '';
      statusEl.style.fontSize = '';
      statusEl.style.fontWeight = '';
      statusEl.style.color = '';
      statusEl.style.background = '';
      statusEl.style.border = '';
    }
  }

  function setProgress(pct, label = '', show = null) {
    const safePct = Math.max(
      0,
      Math.min(100, Math.round(pct))
    );

    const visible =
      show !== null
        ? Boolean(show)
        : (running || safePct > 0);

    progressWrap?.classList.toggle('visible', visible);

    if (progressPct) {
      progressPct.textContent = `${safePct}%`;
    }

    if (progressFill) {
      progressFill.style.width = `${safePct}%`;
    }

    if (label && progressLabel) {
      progressLabel.textContent = label;
    }
  }

  function renderSegments(nextSegments) {
    segments = Array.isArray(nextSegments)
      ? nextSegments
      : [];

    if (summaryEl) {
      summaryEl.textContent = `${segments.length} đoạn`;
    }

    if (!listEl) return;

    listEl.innerHTML = '';

    if (!segments.length) return;

    for (const seg of segments) {
      const li = document.createElement('li');

      li.textContent =
        typeof seg === 'string'
          ? seg
          : (
              seg?.text ||
              seg?.content ||
              seg?.line ||
              JSON.stringify(seg)
            );

      listEl.appendChild(li);
    }

    syncActionButtons();
  }

  function syncActionButtons() {
    const ready = Boolean(isModelReady?.());

    const hasContent =
      Boolean(selectedFile) ||
      Boolean(inputEl?.value.trim()) ||
      segments.length > 0;

    const hasVoice = Boolean(
      voiceSelect?.value || getSelectedVoice?.()
    );

    if (wavBtn) {
      wavBtn.disabled =
        !ready || !hasContent || !hasVoice || running;
    }

    if (zipBtn) {
      zipBtn.disabled =
        !ready || !hasContent || !hasVoice || running;
    }

    if (cancelBtn) cancelBtn.disabled = !running;
    if (clearBtn) clearBtn.disabled = running;
  }

  function populateVoices(
    voices,
    preferredId = '',
    previousDefault
  ) {
    if (!voiceSelect) return;

    const prev =
      voiceSelect.value === previousDefault
        ? ''
        : voiceSelect.value;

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

        const rawRes = await fetch('/api/batch/preview', {
          method: 'POST',
          headers: authHeaders(),
          body: form,
        });

        const res = await ensureAuthorized(rawRes);

        if (res.ok) {
          const data = await res.json();

          const list =
            data.segments ||
            data.chunks ||
            data.items ||
            data.lines ||
            [];

          renderSegments(list);

          setStatus(
            `Đã tách ${segments.length} đoạn từ tệp "${selectedFile.name}".`
          );

          return;
        }
      } catch (err) {
        if (err?.message?.includes('401')) return;
      }

      if (/\.(txt|srt)$/i.test(selectedFile.name)) {
        const raw = await selectedFile.text();

        if (inputEl && !text.trim()) {
          inputEl.value = raw;
        }

        renderSegments(splitLocalText(raw));

        setStatus(
          `Đã xem trước ${segments.length} đoạn từ "${selectedFile.name}".`
        );
      } else {
        renderSegments([]);

        setStatus(
          `Đã chọn tệp "${selectedFile.name}". Nhấn Tạo & Tải để xử lý.`
        );
      }

      return;
    }

    if (!text.trim()) {
      renderSegments([]);

      setStatus(
        'Nhập văn bản hoặc chọn tệp để xem trước các đoạn.'
      );

      return;
    }

    try {
      const form = new FormData();

      form.append('text', text);

      const rawRes = await fetch('/api/batch/preview', {
        method: 'POST',
        headers: authHeaders(),
        body: form,
      });

      const res = await ensureAuthorized(rawRes);

      if (res.ok) {
        const data = await res.json();

        const list =
          data.segments ||
          data.chunks ||
          data.items ||
          data.lines ||
          [];

        renderSegments(list);

        setStatus(`Đã tách ${segments.length} đoạn.`);

        return;
      }
    } catch (err) {
      if (err?.message?.includes('401')) return;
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
      setStatus('Tệp vượt quá giới hạn 10 MB.', 'error');

      if (fileInput) fileInput.value = '';

      return;
    }

    if (!/\.(txt|srt|docx)$/i.test(file.name)) {
      setStatus(
        'Chỉ hỗ trợ tệp .txt, .srt hoặc .docx.',
        'error'
      );

      if (fileInput) fileInput.value = '';

      return;
    }

    clearHideProgressTimer();
    revokeActiveDownloadUrl();

    selectedFile = file;

    if (fileLabel) {
      fileLabel.textContent = `Đã chọn: ${file.name}`;
    }

    setProgress(0, 'Đang chuẩn bị…', false);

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

    if (!running) {
      dropzone.classList.add('dragover');
    }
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
    if (selectedFile) {
      selectedFile = null;

      if (fileInput) fileInput.value = '';

      if (fileLabel) {
        fileLabel.textContent =
          'Kéo thả tệp .txt, .srt, .docx vào đây hoặc bấm để chọn';
      }
    }

    syncActionButtons();
    schedulePreview();
  });

  clearBtn?.addEventListener('click', () => {
    if (running) return;

    clearHideProgressTimer();
    revokeActiveDownloadUrl();

    selectedFile = null;

    if (fileInput) fileInput.value = '';
    if (inputEl) inputEl.value = '';

    if (fileLabel) {
      fileLabel.textContent =
        'Kéo thả tệp .txt, .srt, .docx vào đây hoặc bấm để chọn';
    }

    setProgress(0, 'Đang chuẩn bị…', false);

    renderSegments([]);

    setStatus(
      'Nhập văn bản hoặc chọn tệp để xem trước các đoạn.'
    );

    syncActionButtons();
  });

  // Display the temporary rate-limit wait without
  // clearing the current batch job.
  function showBatchRateLimit(waitMs) {
    setStatus(
      `Đang tạm chờ giới hạn API. ` +
      `Sẽ tiếp tục sau ${Math.ceil(waitMs / 1000)} giây.`
    );
  }

  async function pollJobUntilDone(jobId, signal) {
    while (true) {
      const res = await fetchBatchGetWithRetry(
        `/api/batch/${encodeURIComponent(jobId)}`,
        {
          method: 'GET',
          headers: authHeaders(),
        },
        15_000,
        signal,
        showBatchRateLimit
      );

      if (!res.ok) {
        throw new Error(await extractErrorMessage(res));
      }

      const info = await res.json();

      const state = String(
        info?.status || info?.state || ''
      ).toLowerCase();

      const done = Number(
        info?.done ??
        info?.completed ??
        info?.processed ??
        0
      );

      const total = Number(
        info?.total ??
        info?.count ??
        segments.length ??
        0
      );

      let pct = Number(info?.progress);

      if (!Number.isFinite(pct)) {
        pct =
          total > 0
            ? Math.min(95, Math.round((done / total) * 95))
            : 35;
      }

      const label =
        total > 0
          ? `Đang tổng hợp (${Math.min(done, total)}/${total} đoạn)…`
          : 'Đang tổng hợp tài liệu…';

      setProgress(pct, label, true);

      if (
        [
          'completed',
          'done',
          'finished',
          'ready',
          'succeeded',
        ].includes(state)
      ) {
        return info;
      }

      if (
        [
          'failed',
          'error',
          'cancelled',
          'canceled',
        ].includes(state)
      ) {
        throw new Error(
          info?.error ||
          info?.detail ||
          `Tác vụ kết thúc với trạng thái: ${state}`
        );
      }

      // Reduce the normal polling frequency.
      await sleep(3000, signal);
    }
  }

  async function runBatch(outputMode = 'wav') {
    if (running || !isModelReady?.()) return;

    const voice =
      voiceSelect?.value ||
      getSelectedVoice?.() ||
      '';

    const text = inputEl?.value.trim() || '';

    if (!selectedFile && !text && !segments.length) {
      return;
    }

    clearHideProgressTimer();
    revokeActiveDownloadUrl();

    running = true;
    activeJobId = null;
    abortController = new AbortController();

    syncActionButtons();

    setProgress(
      10,
      outputMode === 'zip'
        ? 'Đang khởi tạo tác vụ ZIP…'
        : 'Đang khởi tạo tác vụ WAV ghép…',
      true
    );

    setStatus('Đang gửi yêu cầu xử lý tài liệu…');

    try {
      const formData = new FormData();

      if (voice) {
        formData.append('voice', voice);
      }

      formData.append('output', outputMode);

      if (selectedFile) {
        formData.append('file', selectedFile);
      } else {
        formData.append('text', text);
      }

      // Do not automatically retry POST on HTTP 429.
      // This avoids accidentally creating duplicate jobs.
      const send = () => fetchWithTimeout(
        '/api/batch',
        {
          method: 'POST',
          headers: authHeaders(),
          body: formData,
        },
        CREATE_TIMEOUT_MS,
        abortController.signal
      );

      const createRes = await retryAfterJapaneseLoad(
        send,
        voice,
        abortController.signal
      );

      if (!createRes.ok) {
        throw new Error(
          await extractErrorMessage(createRes)
        );
      }

      const created = await createRes.json();

      const jobId = created?.id || created?.job_id;

      if (!jobId) {
        throw new Error(
          'Máy chủ không trả về mã tác vụ (job_id).'
        );
      }

      activeJobId = String(jobId);

      await pollJobUntilDone(
        activeJobId,
        abortController.signal
      );

      setProgress(
        96,
        'Đang tải tệp kết quả…',
        true
      );

      // Retry the result download if rate limited.
      const resultRes = await fetchBatchGetWithRetry(
        `/api/batch/${encodeURIComponent(activeJobId)}/result`,
        {
          method: 'GET',
          headers: authHeaders(),
        },
        60_000,
        abortController.signal,
        showBatchRateLimit
      );

      if (!resultRes.ok) {
        throw new Error(
          await extractErrorMessage(resultRes)
        );
      }

      const blob = await resultRes.blob();

      const ext = outputMode === 'zip' ? 'zip' : 'wav';

      const baseName = (
        selectedFile?.name || 'vieneu-batch'
      ).replace(/\.[^/.]+$/, '');

      const filename = `${baseName}.${ext}`;

      const url = URL.createObjectURL(blob);

      activeDownloadUrl = url;

      const a = document.createElement('a');

      a.href = url;
      a.download = filename;
      a.rel = 'noopener';

      document.body.appendChild(a);

      a.click();
      a.remove();

      setProgress(100, 'Hoàn tất', true);

      setStatus(
        `✓ Đã tạo xong và tải về ${filename}`,
        'success'
      );

      hideProgressTimer = setTimeout(() => {
        if (!running) {
          setProgress(0, 'Đang chuẩn bị…', false);
        }
      }, COMPLETE_HIDE_MS);

    } catch (err) {
      revokeActiveDownloadUrl();

      if (err?.name === 'AbortError') {
        if (activeJobId) {
          fetch(
            `/api/batch/${encodeURIComponent(activeJobId)}`,
            {
              method: 'DELETE',
              headers: authHeaders(),
            }
          ).catch(() => {});
        }

        setProgress(0, 'Đã hủy', false);

        setStatus('Đã hủy tác vụ.');
      } else {
        setProgress(0, 'Lỗi xử lý', false);

        setStatus(
          err?.message || 'Không thể xử lý tài liệu.',
          'error'
        );
      }
    } finally {
      running = false;
      activeJobId = null;
      abortController = null;

      syncActionButtons();
    }
  }

  wavBtn?.addEventListener(
    'click',
    () => runBatch('wav')
  );

  zipBtn?.addEventListener(
    'click',
    () => runBatch('zip')
  );

  cancelBtn?.addEventListener('click', () => {
    if (running && abortController) {
      abortController.abort();
    }
  });

  setProgress(0, 'Đang chuẩn bị…', false);

  syncActionButtons();

  return {
    populateVoices,
    syncActionButtons,

    startDefault: () => runBatch('wav'),

    isRunning: () => running,

    cancel: () => {
      if (running && abortController) {
        abortController.abort();
      }
    },
  };
}