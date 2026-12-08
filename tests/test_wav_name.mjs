/**
 * Tests for the WAV file-name helpers used by the modular TTS interface.
 *
 *   node tests/test_wav_name.mjs
 */
import { readFileSync } from 'node:fs';

const code = readFileSync(new URL('../app/static/js/filename.js', import.meta.url), 'utf8');
const { defaultWavName, cleanWavName } = await import(
  `data:text/javascript;base64,${Buffer.from(code).toString('base64')}`
);

const cases = [];
const check = (label, got, want) => {
  const ok = typeof want === 'function' ? want(got) : got === want;
  cases.push({ label, got, ok });
};

check('default name format', defaultWavName(new Date(2026, 9, 22, 12, 5, 9)), 'vieneu-20261022-120509.wav');
check('empty -> generated', cleanWavName(''), (v) => /^vieneu-\d{8}-\d{6}\.wav$/.test(v));
check('blank -> generated', cleanWavName('   '), (v) => /^vieneu-\d{8}-\d{6}\.wav$/.test(v));
check('null -> generated', cleanWavName(null), (v) => /^vieneu-\d{8}-\d{6}\.wav$/.test(v));
check('plain name gets .wav', cleanWavName('Bài hát hay'), 'Bài hát hay.wav');
check('existing .wav kept', cleanWavName('truyen-01.wav'), 'truyen-01.wav');
check('uppercase .WAV kept', cleanWavName('truyen.WAV'), 'truyen.WAV');
check('illegal chars replaced', cleanWavName('a/b:c*?"<>|d'), (v) => !/[\\/:*?"<>|]/.test(v) && v.endsWith('.wav'));
check('leading dots stripped', cleanWavName('...hidden'), 'hidden.wav');
check('trailing dot stripped', cleanWavName('name...'), 'name.wav');
check('inner spaces collapsed', cleanWavName('a    b'), 'a b.wav');
check('long name truncated', cleanWavName('x'.repeat(200)), (v) => v.length <= 84 && v.endsWith('.wav'));
check('unicode preserved', cleanWavName('Đọc truyện đêm khuya'), 'Đọc truyện đêm khuya.wav');

let failed = 0;
for (const c of cases) {
  if (!c.ok) failed++;
  console.log(`${c.ok ? 'ok  ' : 'FAIL'} ${c.label.padEnd(24)} -> ${JSON.stringify(c.got)}`);
}
console.log(failed === 0 ? `[PASS] ${cases.length} filename cases` : `[FAIL] ${failed}/${cases.length}`);
process.exit(failed === 0 ? 0 : 1);
