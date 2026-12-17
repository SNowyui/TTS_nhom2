import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const apiCode = readFileSync(
  new URL('../app/static/js/api.js', import.meta.url),
  'utf8'
);

const apiUrl =
  `data:text/javascript;base64,${Buffer.from(apiCode).toString('base64')}`;

const {
  getRetryAfterMs,
  fetchStatus,
} = await import(apiUrl);

const batchCode = readFileSync(
  new URL('../app/static/js/batch.js', import.meta.url),
  'utf8'
).replaceAll("'./api.js'", JSON.stringify(apiUrl));

const { fetchBatchGetWithRetry } = await import(
  `data:text/javascript;base64,${Buffer.from(batchCode).toString('base64')}`
);

const originalFetch = globalThis.fetch;

try {
  // Test 1: Retry-After parsing.
  assert.equal(
    getRetryAfterMs(
      new Response(null, {
        status: 429,
        headers: { 'Retry-After': '2' },
      })
    ),
    2000
  );

  assert.equal(
    getRetryAfterMs(
      new Response(null, { status: 429 })
    ),
    5000
  );

  console.log('[PASS] Retry-After parsing and fallback');

  // Tests 2 and 3: Retry progress and result requests.
  for (const url of [
    '/api/batch/test-job',
    '/api/batch/test-job/result',
  ]) {
    const calls = [];
    const waits = [];

    globalThis.fetch = async (requestUrl, options) => {
      calls.push({
        url: requestUrl,
        method: options.method,
      });

      if (calls.length === 1) {
        return new Response('Rate limited', {
          status: 429,
          headers: { 'Retry-After': '1' },
        });
      }

      return new Response('OK', {
        status: 200,
      });
    };

    const start = performance.now();

    const response = await fetchBatchGetWithRetry(
      url,
      { method: 'GET' },
      15_000,
      new AbortController().signal,
      (ms) => waits.push(ms)
    );

    assert.equal(response.status, 200);
    assert.equal(calls.length, 2);
    assert.deepEqual(waits, [1000]);

    assert.ok(
      performance.now() - start >= 950
    );

    assert.deepEqual(calls, [
      { url, method: 'GET' },
      { url, method: 'GET' },
    ]);

    console.log(
      `[PASS] Retry preserves GET URL: ${url}`
    );
  }

  // Test 4: Do not retry unrelated errors.
  let errorCalls = 0;

  globalThis.fetch = async () => {
    errorCalls++;

    return new Response('Server error', {
      status: 500,
    });
  };

  const errorResponse = await fetchBatchGetWithRetry(
    '/api/batch/test-job',
    { method: 'GET' },
    15_000,
    new AbortController().signal
  );

  assert.equal(errorResponse.status, 500);
  assert.equal(errorCalls, 1);

  console.log('[PASS] HTTP 500 is not retried');

  // Test 5: Abort polling during Retry-After wait.
  const controller = new AbortController();
  let abortCalls = 0;

  globalThis.fetch = async () => {
    abortCalls++;

    return new Response('Rate limited', {
      status: 429,
      headers: { 'Retry-After': '5' },
    });
  };

  await assert.rejects(
    () => fetchBatchGetWithRetry(
      '/api/batch/test-job',
      { method: 'GET' },
      15_000,
      controller.signal,
      () => setTimeout(
        () => controller.abort(),
        20
      )
    ),
    { name: 'AbortError' }
  );

  assert.equal(abortCalls, 1);

  console.log('[PASS] Abort during retry wait');

  // Test 6: Status API exposes retry information.
  globalThis.fetch = async () => new Response(
    JSON.stringify({
      code: 'rate_limit_exceeded',
    }),
    {
      status: 429,
      headers: {
        'Content-Type': 'application/json',
        'Retry-After': '3',
      },
    }
  );

  await assert.rejects(
    () => fetchStatus(),
    (err) =>
      err.status === 429 &&
      err.retryAfterMs === 3000
  );

  console.log(
    '[PASS] Status API exposes retry information'
  );

  console.log('\n[PASS] All 6 batch retry tests');

} finally {
  globalThis.fetch = originalFetch;
}