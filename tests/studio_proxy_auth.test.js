/**
 * The HeyGen and Creatify proxies spend the owner's paid vendor credits.
 *
 * Finding (F-1): nine /api/heygen/* and /api/creatify/* routes answered anyone
 * on the internet, with no login and no rate limit, and the `:id` path segment
 * was pasted into the vendor URL. Nothing in this repository calls them.
 *
 * What is pinned here: every route refuses an anonymous caller and a signed-in
 * non-admin, makes no outbound request when it refuses, and an admin cannot
 * smuggle a path into the vendor URL through `:id`.
 *
 * Run: npm test
 */
'use strict';

process.env.APEX_NO_LISTEN = 'true';
process.env.JWT_SECRET = process.env.JWT_SECRET || 'test-jwt-secret-0123456789abcdef0123';
process.env.BOT_EMAIL_SECRET = process.env.BOT_EMAIL_SECRET || 'test-bot-email-secret-0123456789';
process.env.ADMIN_EMAIL = 'owner@example.test';
process.env.ADMIN_CODE = 'TESTCODE';
process.env.HEYGEN_API_KEY = 'test-heygen-key';
process.env.CREATIFY_API_ID = 'test-creatify-id';
process.env.CREATIFY_API_KEY = 'test-creatify-key';

const test = require('node:test');
const assert = require('node:assert');
const http = require('node:http');
const crypto = require('node:crypto');

const outbound = [];
const realFetch = global.fetch;
global.fetch = async (url) => {
  outbound.push(String(url));
  return { ok: true, status: 200, json: async () => ({ data: { video_id: 'v1' } }) };
};

const { app } = require('../server.js');

function token(email) {
  const payload = JSON.stringify({ id: 'u1', email, exp: Date.now() + 60_000 });
  const sig = crypto.createHmac('sha256', process.env.JWT_SECRET).update(payload).digest('hex').slice(0, 32);
  return Buffer.from(payload).toString('base64') + '.' + sig;
}

let server, base;
test.before(async () => {
  server = http.createServer(app);
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  base = `http://127.0.0.1:${server.address().port}`;
});
test.after(() => { server.close(); global.fetch = realFetch; });

// The app trusts one proxy hop, so X-Forwarded-For picks the client address the
// rate limiter sees. A fresh address per test keeps the tests independent; the
// burst test deliberately reuses one.
let nextClient = 1;
const freshClient = () => `10.0.${Math.floor(nextClient / 250)}.${(nextClient++ % 250) + 1}`;

async function call(method, path, bearer, client = freshClient()) {
  const res = await realFetch(base + path, {
    method,
    headers: {
      'content-type': 'application/json',
      'x-forwarded-for': client,
      ...(bearer ? { authorization: `Bearer ${bearer}` } : {}),
    },
    body: method === 'POST' ? JSON.stringify({ script: 'a script that is long enough', image_b64: 'AAAA' }) : undefined,
  });
  return res.status;
}

const ROUTES = [
  ['GET', '/api/creatify/avatars'],
  ['POST', '/api/creatify/create'],
  ['POST', '/api/creatify/render/abc123'],
  ['GET', '/api/creatify/status/abc123'],
  ['GET', '/api/heygen/avatars'],
  ['GET', '/api/heygen/voices'],
  ['POST', '/api/heygen/generate'],
  ['GET', '/api/heygen/status/abc123'],
  ['POST', '/api/heygen/photo-generate'],
];

for (const [method, path] of ROUTES) {
  test(`${method} ${path} refuses an anonymous caller`, async () => {
    outbound.length = 0;
    assert.strictEqual(await call(method, path), 401);
    assert.deepStrictEqual(outbound, [], 'no vendor request may be made for a refused caller');
  });

  test(`${method} ${path} refuses a signed-in non-admin`, async () => {
    outbound.length = 0;
    assert.strictEqual(await call(method, path, token('someone@example.test')), 403);
    assert.deepStrictEqual(outbound, [], 'no vendor request may be made for a refused caller');
  });
}

test('the admin still reaches the vendor', async () => {
  outbound.length = 0;
  assert.strictEqual(await call('GET', '/api/heygen/status/abc123', token('owner@example.test')), 200);
  assert.strictEqual(outbound.length, 1);
  assert.match(outbound[0], /video_id=abc123$/);
});

test('an :id that is not a plain identifier never reaches the vendor URL', async () => {
  const admin = token('owner@example.test');
  for (const bad of ['..%2F..%2Fv2%2Fvideos', 'a%26video_id%3Dother', 'x%3Fy', 'a'.repeat(200)]) {
    for (const [method, prefix] of [
      ['GET', '/api/heygen/status/'], ['GET', '/api/creatify/status/'], ['POST', '/api/creatify/render/'],
    ]) {
      outbound.length = 0;
      assert.strictEqual(await call(method, prefix + bad, admin), 400, `${prefix}${bad}`);
      assert.deepStrictEqual(outbound, []);
    }
  }
});

test('a burst from one client is rate limited', async () => {
  const admin = token('owner@example.test');
  const seen = new Set();
  const client = '203.0.113.7';
  for (let i = 0; i < 60; i++) seen.add(await call('GET', '/api/heygen/voices', admin, client));
  assert.ok(seen.has(429), `expected a 429 after a burst, saw ${[...seen]}`);
});
