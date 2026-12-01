// <filename-utils>
export function defaultWavName(d = new Date()) {
  const p = (n) => String(n).padStart(2, '0');
  return `vieneu-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}`
    + `-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.wav`;
}

export function cleanWavName(raw, fallback = defaultWavName()) {
  let n = String(raw || '')
    .replace(/[\\/:*?"<>|\u0000-\u001f]/g, '-')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/^[.\s]+/, '')
    .slice(0, 80)
    .replace(/[.\s]+$/, '');
  if (!n) n = fallback;
  if (!/\.wav$/i.test(n)) n += '.wav';
  return n;
}
// </filename-utils>