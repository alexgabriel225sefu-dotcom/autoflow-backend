/**
 * Low-severity findings from the Codex Security scan: F-6, F-7, F-8.
 *
 * F-6  GET /webhooks/meta accepted `undefined === undefined` when the verify
 *      token was not configured and reflected the challenge as HTML.
 * F-7  The legacy access-code login had only a per-IP limiter (a distributed
 *      guesser was unthrottled per account) and compared the admin code with ===.
 * F-8  The public automation webhook mailed AI text to any address in the
 *      request body, with that text interpolated into HTML unescaped, and the
 *      callback URL was checked before a second DNS lookup made by fetch().
 *
 * Run: npm test
 */
'use strict';

process.env.APEX_NO_LISTEN = 'true';
process.env.JWT_SECRET = process.env.JWT_SECRET || 'test-jwt-secret-0123456789abcdef0123';
process.env.BOT_EMAIL_SECRET = process.env.BOT_EMAIL_SECRET || 'test-bot-email-secret-0123456789';
process.env.ADMIN_EMAIL = 'owner@example.test';
process.env.ADMIN_CODE = 'GOODCODE';
delete process.env.META_WEBHOOK_VERIFY_TOKEN;

const test = require('node:test');
const assert = require('node:assert');
const http = require('node:http');

const { app, _internal } = require('../server.js');

let server, base;
test.before(async () => {
  server = http.createServer(app);
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  base = `http://127.0.0.1:${server.address().port}`;
});
test.after(() => server.close());

let n = 1;
const client = () => `10.2.${Math.floor(n / 250)}.${(n++ % 250) + 1}`;
async function req(method, path, { body, ip = client(), headers = {} } = {}) {
  const res = await fetch(base + path, {
    method,
    headers: { 'x-forwarded-for': ip, 'content-type': 'application/json', ...headers },
    body: body ? JSON.stringify(body) : undefined,
  });
  return { status: res.status, type: res.headers.get('content-type') || '', text: await res.text() };
}

// ── F-6 ────────────────────────────────────────────────────────────────
test('F-6: with no verify token configured the handshake is refused, even with no token sent', async () => {
  const r = await req('GET', '/webhooks/meta?hub.mode=subscribe&hub.challenge=12345');
  assert.strictEqual(r.status, 403);
  assert.ok(!r.text.includes('12345'));
});

test('F-6: a wrong token is refused, the right one echoes the challenge as plain text', async () => {
  process.env.META_WEBHOOK_VERIFY_TOKEN = 'a-long-verify-token-value';
  try {
    const bad = await req('GET', '/webhooks/meta?hub.mode=subscribe&hub.verify_token=nope&hub.challenge=12345');
    assert.strictEqual(bad.status, 403);
    const ok = await req('GET', '/webhooks/meta?hub.mode=subscribe&hub.verify_token=a-long-verify-token-value&hub.challenge=12345');
    assert.strictEqual(ok.status, 200);
    assert.strictEqual(ok.text, '12345');
    assert.match(ok.type, /^text\/plain/);
  } finally { delete process.env.META_WEBHOOK_VERIFY_TOKEN; }
});

test('F-6: a challenge that is not a plain token is refused rather than reflected', async () => {
  process.env.META_WEBHOOK_VERIFY_TOKEN = 'a-long-verify-token-value';
  try {
    const r = await req('GET', '/webhooks/meta?hub.mode=subscribe&hub.verify_token=a-long-verify-token-value&hub.challenge=' + encodeURIComponent('<script>alert(1)</script>'));
    assert.strictEqual(r.status, 400);
    assert.ok(!r.text.includes('<script>'));
  } finally { delete process.env.META_WEBHOOK_VERIFY_TOKEN; }
});

// ── F-7 ────────────────────────────────────────────────────────────────
const login = (email, code, ip) => req('POST', '/api/auth/login', { body: { email, code }, ip });

test('F-7: the admin login still works with the right code', async () => {
  const r = await login('owner@example.test', 'goodcode', '198.51.100.1');
  assert.strictEqual(r.status, 200, r.text);
});

test('F-7: one account is throttled across many IPs, and the right code is refused while locked', async () => {
  const email = 'victim@example.test';
  let last;
  for (let i = 0; i < 12; i++) last = await login(email, 'WRONG' + i, `203.0.113.${i + 1}`);
  assert.strictEqual(last.status, 429, `expected a 429 after repeated failures, got ${last.status}`);
  const locked = await login('owner@example.test', 'GOODCODE', '203.0.113.200');
  assert.strictEqual(locked.status, 200, 'a different account is not affected');
});

test('F-7: failures on the admin account lock it for everyone, including the right code', async () => {
  for (let i = 0; i < 12; i++) await login('owner@example.test', 'WRONG' + i, `192.0.2.${i + 1}`);
  const r = await login('owner@example.test', 'GOODCODE', '192.0.2.100');
  assert.strictEqual(r.status, 429);
});

test('F-7: non-string email or code is a 400, not a crash', async () => {
  for (const body of [{ email: { a: 1 }, code: 'x' }, { email: 'a@b.test', code: ['x'] }, { email: 5, code: 5 }]) {
    const r = await req('POST', '/api/auth/login', { body });
    assert.strictEqual(r.status, 400, JSON.stringify(body));
  }
});

test('F-7: new access codes carry at least 64 bits', async () => {
  assert.ok(_internal._newAccessCode().length >= 16, 'at least 16 hex characters');
  assert.notStrictEqual(_internal._newAccessCode(), _internal._newAccessCode());
});

// ── F-8 ────────────────────────────────────────────────────────────────
test('F-8: AI text is HTML-escaped before it goes into the email body', () => {
  const html = _internal._renderReplyHtml('<img src=x onerror=alert(1)>\n<b>hi</b> & "q"');
  assert.ok(!html.includes('<img'), html);
  assert.ok(!html.includes('<b>'), html);
  assert.match(html, /&lt;img/);
  assert.match(html, /&amp;/);
  assert.match(html, /<br>/, 'line breaks are kept');
});

test('F-8: only one plain address is accepted as a recipient', () => {
  const ok = _internal._plainEmailAddress;
  assert.strictEqual(ok('a@example.test'), 'a@example.test');
  assert.strictEqual(ok('  A@Example.test '), 'a@example.test');
  for (const bad of ['', 'x', 'a@b', 'a@example.test, b@example.test', 'a@example.test;b@example.test',
                     'a@example.test\nBcc: c@example.test', '<a@example.test>', 'a b@example.test',
                     'a@example.test'.padEnd(300, 'x'), null, undefined, {}, ['a@example.test']]) {
    assert.strictEqual(ok(bad), null, JSON.stringify(bad));
  }
});

test('F-8: a webhook cannot be used to mail the same person repeatedly or to flood', () => {
  const allow = _internal._emailRelayAllowed;
  const t0 = 1_000_000;
  assert.strictEqual(allow('wh1', 'a@example.test', t0), true);
  assert.strictEqual(allow('wh1', 'a@example.test', t0 + 1000), false, 'same recipient within 10 minutes');
  assert.strictEqual(allow('wh1', 'a@example.test', t0 + 11 * 60 * 1000), true, 'allowed again later');
  let sent = 0;
  for (let i = 0; i < 100; i++) if (allow('wh2', `u${i}@example.test`, t0)) sent++;
  assert.ok(sent <= 30, `at most 30 distinct recipients per webhook per hour, sent ${sent}`);
});

test('F-8: the callback connection validates the address it actually connects to', async () => {
  const lookup = _internal._publicOnlyLookup;
  const run = (host) => new Promise((resolve) => lookup(host, {}, (err, addr) => resolve({ err, addr })));
  for (const host of ['localhost', '127.0.0.1', '169.254.169.254', '10.0.0.5', '::1']) {
    const r = await run(host);
    assert.ok(r.err, `${host} must be refused`);
  }
});
