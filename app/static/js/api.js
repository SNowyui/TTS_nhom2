export async function fetchStatus() {
  const res = await fetch('/api/status');
  if (!res.ok) throw new Error(res.statusText);
  return res.json();
}

export async function fetchVoices() {
  const res = await fetch('/api/voices');
  if (!res.ok) throw new Error(res.statusText);
  return res.json();
}

export async function requestSpeech({ text, voice, stream = true, signal } = {}) {
  const res = await fetch('/api/speech', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, voice, stream }),
    signal,
  });
  if (!res.ok) throw new Error((await res.text()) || res.statusText);
  return res;
}

export async function cloneVoice(name, file) {
  const fd = new FormData();
  fd.append('name', name);
  fd.append('audio', file);
  const res = await fetch('/api/voices', { method: 'POST', body: fd });
  const body = await res.json();
  if (!res.ok) throw new Error(body.detail || res.statusText);
  return body;
}