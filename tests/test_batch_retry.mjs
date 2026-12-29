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
  requestSpeech,
  startBatch,
} = await import(apiUrl);

const adminCode = readFileSync(
  new URL('../app/static/js/admin.js', import.meta.url),
  'utf8'
).replace("'./api.js'", JSON.stringify(apiUrl));

const adminUrl =
  `data:text/javascript;base64,${Buffer.from(adminCode).toString('base64')}`;

const {
  buildSnippet,
  createPlanBadge,
  initAdminPanel,
  keyActionsDisabled,
} = await import(adminUrl);

const batchCode = readFileSync(
  new URL('../app/static/js/batch.js', import.meta.url),
  'utf8'
).replaceAll("'./api.js'", JSON.stringify(apiUrl));

const { fetchBatchGetWithRetry } = await import(
  `data:text/javascript;base64,${Buffer.from(batchCode).toString('base64')}`
);

const originalFetch = globalThis.fetch;
const originalDocument = globalThis.document;
const originalWindow = globalThis.window;
const originalHTMLElement = globalThis.HTMLElement;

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

  const failedResponse = (status, payload, headers = {}) =>
    new Response(JSON.stringify(payload), {
      status,
      headers: {
        'Content-Type': 'application/json',
        ...headers,
      },
    });

  const speechRequest = () => requestSpeech({
    text: 'hello',
    voice: 'vi:default',
    stream: false,
  });

  globalThis.fetch = async () => failedResponse(
    429,
    { code: 'rate_limit_exceeded' },
    { 'Retry-After': '2', 'X-Request-ID': 'req-rate' }
  );
  await assert.rejects(
    speechRequest,
    (err) =>
      err.status === 429 &&
      err.code === 'rate_limit_exceeded' &&
      err.retryAfterMs === 2000 &&
      err.requestId === 'req-rate'
  );
  console.log('[PASS] Rate-limit 429 carries retry and request metadata');

  for (const period of ['daily', 'monthly']) {
    globalThis.fetch = async () => failedResponse(
      429,
      { code: 'character_quota_exceeded', period },
      { 'Retry-After': '3' }
    );
    await assert.rejects(
      speechRequest,
      (err) =>
        err.status === 429 &&
        err.code === 'character_quota_exceeded' &&
        err.period === period &&
        err.message.includes('quota') &&
        !err.message.includes('Hàng đợi')
    );
  }
  console.log('[PASS] Daily and monthly quota 429 are classified separately');

  globalThis.fetch = async () => failedResponse(
    429,
    { detail: 'CPU request queue is full' },
    { 'Retry-After': '1' }
  );
  await assert.rejects(
    speechRequest,
    (err) =>
      err.status === 429 &&
      err.code === 'queue_full' &&
      err.retryAfterMs === 1000 &&
      err.message.includes('Hàng đợi')
  );
  console.log('[PASS] Uncoded queue-full 429 uses the fallback classification');

  globalThis.fetch = async () => failedResponse(
    403,
    { code: 'plan_restricted' },
    { 'X-Request-ID': 'req-plan' }
  );
  await assert.rejects(
    speechRequest,
    (err) =>
      err.status === 403 &&
      err.code === 'plan_restricted' &&
      err.requestId === 'req-plan' &&
      err.message.includes('plan_restricted')
  );
  console.log('[PASS] Plan-restricted 403 is classified');

  globalThis.fetch = async () => failedResponse(
    413,
    { detail: 'Batch exceeds the plan character limit' }
  );
  await assert.rejects(
    () => startBatch({ text: 'hello', voice: 'vi:default' }),
    (err) =>
      err.status === 413 &&
      err.code === 'payload_too_large' &&
      err.message.includes('Batch exceeds')
  );
  console.log('[PASS] Batch 413 is classified');

  class FakeElement {
    constructor(tagName = 'div') {
      this.tagName = tagName;
      this.children = [];
      this.listeners = {};
      this.dataset = {};
      this.style = {};
      this.value = '';
      this.hidden = false;
      this.disabled = false;
      this.open = false;
      this._textContent = '';
    }

    get textContent() {
      return this._textContent +
        this.children.map((child) => child.textContent).join('');
    }

    set textContent(value) {
      this._textContent = String(value);
      this.children = [];
    }

    append(...children) {
      this._textContent = '';
      this.children.push(...children);
    }

    appendChild(child) {
      this.append(child);
      return child;
    }

    replaceChildren(...children) {
      this._textContent = '';
      this.children = [...children];
    }

    addEventListener(name, listener) {
      this.listeners[name] = [
        ...(this.listeners[name] || []),
        listener,
      ];
    }

    click() {
      if (this.disabled) return;
      for (const listener of this.listeners.click || []) {
        listener({ target: this });
      }
    }

    querySelectorAll(selector) {
      const matches = [];
      const visit = (element) => {
        for (const child of element.children) {
          if (selector === 'button' && child.tagName === 'button') {
            matches.push(child);
          }
          visit(child);
        }
      };
      visit(this);
      return matches;
    }

    getClientRects() {
      return [{}];
    }

    close() {
      this.open = false;
    }

    showModal() {
      this.open = true;
    }
  }

  const ids = [
    'adminControlCard',
    'adminKeyInput',
    'adminManagePanel',
    'adminStatus',
    'adminLoadBtn',
    'adminLogoutBtn',
    'adminCreateBtn',
    'adminRefreshBtn',
    'adminUsageBtn',
    'adminClientId',
    'adminProject',
    'adminRPM',
    'adminDailyQuota',
    'adminMonthlyQuota',
    'adminKeyList',
    'adminUsageResult',
    'adminNewKeyBox',
    'adminNewKey',
    'adminCopyKeyBtn',
    'adminCloseKeyBtn',
    'adminSnippetLanguage',
    'adminSnippetCode',
    'adminCopySnippetBtn',
    'adminKeyDialogStatus',
  ];
  const elements = new Map(
    ids.map((id) => [id, new FakeElement()])
  );
  elements.get('adminManagePanel').hidden = true;
  elements.get('adminSnippetLanguage').value = 'curl';

  globalThis.document = {
    createElement: (tagName) => new FakeElement(tagName),
    getElementById: (id) => elements.get(id),
    querySelector: () => new FakeElement(),
  };
  globalThis.HTMLElement = FakeElement;
  globalThis.window = {
    location: { origin: 'https://tts.example' },
    confirm: () => false,
  };

  assert.equal(
    createPlanBadge({ client_id: 'legacy', plan_id: null }).textContent,
    'Legacy'
  );
  assert.equal(
    createPlanBadge({ client_id: 'new-key', plan_id: 'free' }).textContent,
    'Free'
  );
  assert.equal(
    createPlanBadge({ client_id: 'pro-key', plan_id: 'pro' }).textContent,
    'Pro'
  );
  assert.equal(
    createPlanBadge({ client_id: 'json-null', plan_id: null }).textContent,
    'Chưa xác định'
  );
  assert.equal(
    createPlanBadge({ client_id: 'json-missing' }).textContent,
    'Chưa xác định'
  );
  assert.equal(keyActionsDisabled({ client_id: 'legacy' }), true);
  assert.equal(keyActionsDisabled({ client_id: 'active-key' }), false);
  assert.match(
    buildSnippet('curl-bash', 'https://tts.example'),
    /curl --fail-with-body[\s\S]*VIENEU_API_KEY[\s\S]*speech\.wav/
  );
  assert.match(
    buildSnippet('curl', 'https://tts.example'),
    /curl\.exe/
  );

  const adminRecords = [
    {
      client_id: 'legacy',
      plan_id: null,
      daily_char_quota: null,
      monthly_char_quota: null,
    },
    {
      client_id: 'free-key',
      plan_id: 'free',
      daily_char_quota: 10,
      monthly_char_quota: 100,
    },
    {
      client_id: 'json-null',
      plan_id: null,
      daily_char_quota: null,
      monthly_char_quota: null,
    },
    {
      client_id: 'json-missing',
      daily_char_quota: null,
      monthly_char_quota: null,
    },
  ];
  const adminRequests = [];
  globalThis.fetch = async (url) => {
    adminRequests.push(String(url));
    if (url === '/api/health') {
      return new Response(JSON.stringify({ mode: 'server' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url === '/api/admin/keys') {
      return new Response(JSON.stringify({ keys: adminRecords }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (String(url).startsWith('/api/admin/usage?')) {
      return new Response(JSON.stringify({ total_chars: 3 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    throw new Error(`Unexpected admin request: ${url}`);
  };

  elements.get('adminKeyInput').value = 'admin';
  initAdminPanel(null);
  elements.get('adminLoadBtn').click();
  for (let index = 0; index < 10; index++) {
    await new Promise((resolve) => setTimeout(resolve, 0));
    if (!elements.get('adminManagePanel').hidden) break;
  }
  await new Promise((resolve) => setTimeout(resolve, 0));

  const keyList = elements.get('adminKeyList');
  const getRow = (clientId) => keyList.children.find(
    (row) => row.children[0].children[0].textContent === clientId
  );
  const legacyRow = getRow('legacy');
  const legacyButtons = legacyRow.children[1].children;
  assert.equal(legacyButtons.length, 2);
  assert.ok(legacyButtons.every((button) => button.disabled));

  const freeRow = getRow('free-key');
  const freeInfo = freeRow.children[0];
  const quotaTable = freeInfo.children.find(
    (element) => element.tagName === 'table'
  );
  const dailyCells = quotaTable.children[1].children[0].children;
  const monthlyCells = quotaTable.children[1].children[1].children;
  assert.equal(dailyCells[2].textContent, '3');
  assert.equal(dailyCells[3].textContent, '7');
  assert.equal(monthlyCells[2].textContent, '3');
  assert.equal(monthlyCells[3].textContent, '97');

  const freeButtons = freeRow.children[1].children;
  const mockUpgrade = freeButtons.find(
    (button) => button.textContent === 'Nâng cấp gói (mock)'
  );
  assert.ok(mockUpgrade);
  mockUpgrade.click();
  assert.match(
    elements.get('adminStatus').textContent,
    /Mock: API đổi gói chưa được backend hỗ trợ/
  );
  assert.ok(!adminRequests.some((url) => url.includes('/plan')));
  assert.equal(
    getRow('json-null').children[0].children[1].textContent,
    'Chưa xác định'
  );
  assert.equal(
    getRow('json-missing').children[0].children[1].textContent,
    'Chưa xác định'
  );
  console.log('[PASS] Admin renders badges, disables legacy controls, and shows remaining quota');
  console.log('[PASS] Bash cURL snippet and plan-change mock are available');

  console.log('\n[PASS] All JavaScript API and admin tests');

} finally {
  globalThis.fetch = originalFetch;
  if (originalDocument === undefined) delete globalThis.document;
  else globalThis.document = originalDocument;
  if (originalWindow === undefined) delete globalThis.window;
  else globalThis.window = originalWindow;
  if (originalHTMLElement === undefined) delete globalThis.HTMLElement;
  else globalThis.HTMLElement = originalHTMLElement;
}