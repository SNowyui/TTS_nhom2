/**
 * Regression test for the PCM stream decoder.
 *
 * Reproduces the reported failure: a chunk whose byteLength is odd threw
 * "byte length of Int16Array should be a multiple of 2". Feeds the same bytes
 * through the fixed carry logic with adversarial chunk sizes.
 *
*   node scripts/test_stream_decode.mjs [url]
 */
const url = process.argv[2] || 'http://127.0.0.1:8797';

const res = await fetch(`${url}/api/speech`, {
  method: 'POST',
  headers: {
  'Content-Type': 'application/json',
  ...(process.env.VIENEU_API_KEY
    ? { 'X-API-Key': process.env.VIENEU_API_KEY }
    : {}),
  },
  body: JSON.stringify({ text: 'Kiểm tra luồng âm thanh.', voice: 'Mai Anh', stream: true }),
});
if (!res.ok) throw new Error(`HTTP ${res.status}: ${await res.text()}`);

const body = new Uint8Array(await res.arrayBuffer());
console.log(`payload: ${body.length} bytes, even=${body.length % 2 === 0}`);

// the fixed decoder, extracted verbatim from index.html
function decode(chunks) {
  let samples = 0;
  let carry = new Uint8Array(0);
  let chunksSeen = 0;
  for (const value of chunks) {
    const merged = new Uint8Array(carry.length + value.length);
    merged.set(carry);
    merged.set(value, carry.length);
    const even = merged.length & ~1;
    carry = merged.slice(even);
    if (!even) continue;
    const i16 = new Int16Array(merged.buffer, 0, even >> 1);
    samples += i16.length;
    chunksSeen++;
  }
  return { samples, chunksSeen, carry: carry.length };
}

function slice(size) {
  const out = [];
  for (let i = 0; i < body.length; i += size) out.push(body.subarray(i, i + size));
  return out;
}

// 1. the old code path must actually fail, or this test proves nothing
let oldThrew = null;
try {
  const odd = body.subarray(0, 4097); // odd length, as fetch can deliver
  new Int16Array(odd.buffer.slice(odd.byteOffset, odd.byteOffset + odd.byteLength));
} catch (e) {
  oldThrew = e.message;
}
console.log(`old code on odd chunk: ${oldThrew ? 'threw -> ' + oldThrew : 'did NOT throw'}`);

// 2. every chunking strategy must yield the same sample count
const expected = Math.floor(body.length / 2);
let failed = 0;
for (const size of [1, 2, 3, 7, 1023, 4096, 4097, body.length]) {
  const r = decode(slice(size));
  const ok = r.samples === expected && r.carry === body.length % 2;
  if (!ok) failed++;
  console.log(`chunk=${String(size).padStart(6)} -> samples=${r.samples} (want ${expected}) carry=${r.carry} ${ok ? 'ok' : 'FAIL'}`);
}

console.log(failed === 0 ? '[PASS] decoder survives odd chunk boundaries' : `[FAIL] ${failed} strategies wrong`);
process.exit(failed === 0 && oldThrew ? 0 : 1);
