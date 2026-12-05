/**
 * TikTok OAuth connect: the callback must only accept a flow this server started.
 *
 * Finding (F-2): /auth/tiktok/start generated a `state` and threw it away, and
 * /auth/tiktok/callback never looked at it, so anyone could walk their own
 * TikTok account through the flow (or hand a victim a link carrying their code)
 * and have the token stored in social_accounts. The posting route uses the most
 * recently connected account, so that is control over where posts go.
 *
 * Pinned here: /start needs the owner secret (header only, never the URL), the
 * issued `state` is single-use and expires, and the callback makes no request
 * to TikTok and echoes no vendor text unless the state is one it issued.
 *
 * Run: npm test
 */
'use strict';

process.env.APEX_NO_LISTEN = 'true';
process.env.JWT_SECRET = process.env.JWT_SECRET || 'test-jwt-secret-0123456789abcdef0123';
process.env.BOT_EMAIL_SECRET = 'test-bot-email-secret-0123456789';
process.env.TIKTOK_CLIENT_KEY = 'ck_test';
process.env.TIKTOK_CLIENT_SECRET = 'cs_test';
process.env.TIKTOK_REDIRECT_URI = 'https://example.test/auth/tiktok/callback';

const test = require('node:test');
const assert = require('node:assert');
const http = require('node:http');

const outbound = [];
const realFetch = global.fetch;
let tiktokReply = { open_id: 'oid', access_token: 'at', expires_in: 3600 };
global.fetch = async (url) => {
  outbound.push(String(url));
  return { ok: true, status: 200, json: async () => tiktokReply };
};

const { app } = require('../server.js');

let server, base;
test.before(async () => {
  server = http.createServer(app);
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  base = `http://127.0.0.1:${server.address().port}`;
});
test.after(() => { server.close(); global.fetch = realFetch; });

let n = 1;
const client = () => `10.1.${Math.floor(n / 250)}.${(n++ % 250) + 1}`;
const OWNER = { 'x-owner-secret': process.env.BOT_EMAIL_SECRET };

async function get(path, headers = {}) {
  const res = await realFetch(base + path, { headers: { 'x-forwarded-for': client(), ...headers }, redirect: 'manual' });
  return { status: res.status, text: await res.text() };
}
async function start() {
  const r = await get('/auth/tiktok/start', OWNER);
  assert.strictEqual(r.status, 200);
  const url = new URL(JSON.parse(r.text).url);
  return url.searchParams.get('state');
}

test('/start refuses a caller without the owner secret', async () => {
  assert.strictEqual((await get('/auth/tiktok/start')).status, 403);
  assert.strictEqual((await get('/auth/tiktok/start', { 'x-owner-secret': 'wrong' })).status, 403);
});

test('/start does not accept the owner secret in the URL', async () => {
  const r = await get(`/auth/tiktok/start?secret=${process.env.BOT_EMAIL_SECRET}`);
  assert.strictEqual(r.status, 403);
});

test('/start with the owner secret returns the TikTok URL carrying a fresh state', async () => {
  const a = await start();
  const b = await start();
  assert.match(a, /^[0-9a-f]{32}$/);
  assert.notStrictEqual(a, b);
});

test('the callback refuses a missing state and makes no request to TikTok', async () => {
  outbound.length = 0;
  const r = await get('/auth/tiktok/callback?code=abc');
  assert.strictEqual(r.status, 400);
  assert.deepStrictEqual(outbound, []);
});

test('the callback refuses a state this server never issued', async () => {
  outbound.length = 0;
  for (const s of ['deadbeef', 'x'.repeat(32), '0'.repeat(32), '']) {
    const r = await get(`/auth/tiktok/callback?code=abc&state=${s}`);
    assert.strictEqual(r.status, 400, `state=${s}`);
  }
  assert.deepStrictEqual(outbound, []);
});

test('an issued state works once, and only once', async () => {
  const state = await start();
  outbound.length = 0;
  const first = await get(`/auth/tiktok/callback?code=abc&state=${state}`);
  assert.strictEqual(first.status, 200);
  assert.strictEqual(outbound.length, 1);
  assert.match(outbound[0], /open\.tiktokapis\.com/);
  outbound.length = 0;
  const replay = await get(`/auth/tiktok/callback?code=abc&state=${state}`);
  assert.strictEqual(replay.status, 400);
  assert.deepStrictEqual(outbound, []);
});

test('a state expires after ten minutes', async () => {
  const state = await start();
  const realNow = Date.now;
  Date.now = () => realNow() + 11 * 60 * 1000;
  try {
    outbound.length = 0;
    const r = await get(`/auth/tiktok/callback?code=abc&state=${state}`);
    assert.strictEqual(r.status, 400);
    assert.deepStrictEqual(outbound, []);
  } finally { Date.now = realNow; }
});

test('a TikTok error is not echoed back to the browser', async () => {
  const state = await start();
  tiktokReply = { error: 'invalid_grant', error_description: 'INTERNAL-DETAIL-client_secret_mismatch' };
  try {
    const r = await get(`/auth/tiktok/callback?code=abc&state=${state}`);
    assert.ok(r.status >= 400);
    assert.ok(!r.text.includes('INTERNAL-DETAIL'), r.text);
  } finally { tiktokReply = { open_id: 'oid', access_token: 'at', expires_in: 3600 }; }
});
