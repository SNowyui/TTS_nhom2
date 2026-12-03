const MAX_CHUNK_LEN = 220;

function normalizeNewlines(str) {
  return String(str || '').replace(/\r\n?/g, '\n').trim();
}

function splitLongSentence(text, maxLen = MAX_CHUNK_LEN) {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (!clean) return [];
  if (clean.length <= maxLen) return [clean];

  const parts = clean.split(/(?<=[.!?…;:])\s+/);
  const chunks = [];
  let current = '';

  for (const part of parts) {
    if (!part) continue;
    if (part.length > maxLen) {
      if (current) {
        chunks.push(current.trim());
        current = '';
      }
      const words = part.split(/\s+/);
      let sub = '';
      for (const w of words) {
        if ((sub + ' ' + w).trim().length > maxLen) {
          if (sub) chunks.push(sub.trim());
          sub = w;
        } else {
          sub = (sub + ' ' + w).trim();
        }
      }
      if (sub) chunks.push(sub.trim());
      continue;
    }

    if ((current + ' ' + part).trim().length > maxLen) {
      if (current) chunks.push(current.trim());
      current = part;
    } else {
      current = (current + ' ' + part).trim();
    }
  }

  if (current) chunks.push(current.trim());
  return chunks;
}

export function parseSrt(rawText) {
  const norm = normalizeNewlines(rawText);
  if (!norm) return [];

  const blocks = norm.split(/\n\s*\n+/);
  const items = [];

  for (const block of blocks) {
    const lines = block
      .split('\n')
      .map((l) => l.trim())
      .filter(Boolean);
    if (!lines.length) continue;

    let idx = 0;
    let timecode = '';
    if (/^\d+$/.test(lines[0])) idx = 1;
    if (lines[idx] && lines[idx].includes('-->')) {
      timecode = lines[idx];
      idx += 1;
    }

    const dialogue = lines.slice(idx).join(' ').trim();
    if (!dialogue) continue;

    const subChunks = splitLongSentence(dialogue);
    for (const text of subChunks) {
      items.push({
        id: items.length + 1,
        label: timecode ? `#${items.length + 1} (${timecode})` : `#${items.length + 1}`,
        text,
        status: 'pending', // pending | running | done | error | stopped
        error: '',
      });
    }
  }

  return items;
}

export function parsePlainText(rawText) {
  const norm = normalizeNewlines(rawText);
  if (!norm) return [];

  const paragraphs = norm.split(/\n+/);
  const items = [];

  for (const para of paragraphs) {
    const chunks = splitLongSentence(para);
    for (const text of chunks) {
      items.push({
        id: items.length + 1,
        label: `#${items.length + 1}`,
        text,
        status: 'pending',
        error: '',
      });
    }
  }

  return items;
}

export function parseBatchInput(rawText, fileName = '') {
  const text = String(rawText || '');
  const isSrtByName = /\.srt$/i.test(fileName);
  const looksLikeSrt = /\d+\s*\n\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{2}:\d{2}:\d{2}[,.]\d{3}/.test(text);
  return isSrtByName || looksLikeSrt ? parseSrt(text) : parsePlainText(text);
}

const STATUS_LABEL = {
  pending: 'Chờ',
  running: 'Đang đọc…',
  done: 'Xong',
  error: 'Lỗi',
  stopped: 'Đã dừng',
};

export function initBatch({
  getVoice,
  streamSpeech,
  stopPlayback,
  onUseInTts,
}) {
  const fileEl = document.getElementById('batchFile');
  const parseBtn = document.getElementById('batchParseBtn');
  const startBtn = document.getElementById('batchStartBtn');
  const stopBtn = document.getElementById('batchStopBtn');
  const metaEl = document.getElementById('batchMeta');
  const inputEl = document.getElementById('batchInput');
  const errEl = document.getElementById('batchErr');
  const listEl = document.getElementById('batchList');

  let items = [];
  let currentFileName = '';
  let running = false;
  let abortCtrl = null;

  function updateMeta() {
    if (!metaEl) return;
    const doneCount = items.filter((it) => it.status === 'done').length;
    metaEl.textContent = `${doneCount}/${items.length} done`;
  }

  function renderList() {
    updateMeta();
    if (!listEl) return;

    if (!items.length) {
      listEl.innerHTML = '<span class="hint">Chưa có đoạn nào. Hãy nhập hoặc tải file rồi bấm Parse / Split.</span>';
      return;
    }

    listEl.innerHTML = '';
    for (const item of items) {
      const row = document.createElement('div');
      row.className = 'row';
      row.style.justifyContent = 'space-between';
      row.style.alignItems = 'flex-start';
      row.style.gap = '12px';
      row.style.padding = '8px 0';
      row.style.borderBottom = '1px solid rgba(255,255,255,0.08)';

      const left = document.createElement('div');
      left.style.flex = '1';

      const head = document.createElement('div');
      head.className = 'meta';
      head.textContent = `${item.label} · ${STATUS_LABEL[item.status] || item.status}`;
      left.appendChild(head);

      const body = document.createElement('div');
      body.textContent = item.text;
      left.appendChild(body);

      if (item.error) {
        const err = document.createElement('div');
        err.className = 'err';
        err.textContent = item.error;
        left.appendChild(err);
      }

      const actions = document.createElement('div');
      actions.className = 'row';
      actions.style.gap = '6px';

      if (typeof onUseInTts === 'function') {
        const useBtn = document.createElement('button');
        useBtn.type = 'button';
        useBtn.className = 'ghost';
        useBtn.textContent = 'Use in TTS';
        useBtn.disabled = running;
        useBtn.addEventListener('click', () => onUseInTts(item.text));
        actions.appendChild(useBtn);
      }

      row.append(left, actions);
      listEl.appendChild(row);
    }
  }

  function handleParse() {
    if (errEl) errEl.textContent = '';
    items = parseBatchInput(inputEl?.value || '', currentFileName);
    if (!items.length && errEl) {
      errEl.textContent = 'Không tìm thấy nội dung hợp lệ để tách đoạn.';
    }
    renderList();
  }

  async function handleStart() {
    if (running) return;
    if (!items.length) handleParse();
    if (!items.length) return;

    running = true;
    startBtn && (startBtn.disabled = true);
    parseBtn && (parseBtn.disabled = true);
    stopBtn && (stopBtn.disabled = false);
    if (errEl) errEl.textContent = '';

    abortCtrl = new AbortController();
    const voice = typeof getVoice === 'function' ? getVoice() : undefined;

    try {
      for (const item of items) {
        if (abortCtrl.signal.aborted) {
          if (item.status === 'pending' || item.status === 'running') item.status = 'stopped';
          continue;
        }
        if (item.status === 'done') continue;

        item.status = 'running';
        item.error = '';
        renderList();

        try {
          await streamSpeech({
            text: item.text,
            voice,
            signal: abortCtrl.signal,
          });
          item.status = 'done';
        } catch (err) {
          if (err?.name === 'AbortError' || abortCtrl.signal.aborted) {
            item.status = 'stopped';
            break;
          }
          item.status = 'error';
          item.error = err?.message || String(err);
        }
        renderList();
      }
    } finally {
      running = false;
      abortCtrl = null;
      startBtn && (startBtn.disabled = false);
      parseBtn && (parseBtn.disabled = false);
      stopBtn && (stopBtn.disabled = true);
      renderList();
    }
  }

  function handleStop() {
    abortCtrl?.abort();
    stopPlayback?.();
  }

  fileEl?.addEventListener('change', async () => {
    const file = fileEl.files?.[0];
    if (!file) return;
    currentFileName = file.name;
    const content = await file.text();
    if (inputEl) inputEl.value = content;
    handleParse();
  });

  parseBtn?.addEventListener('click', handleParse);
  startBtn?.addEventListener('click', handleStart);
  stopBtn?.addEventListener('click', handleStop);

  renderList();
  return { parse: handleParse, stop: handleStop };
}