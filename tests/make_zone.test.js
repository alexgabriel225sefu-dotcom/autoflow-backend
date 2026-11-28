/**
 * Make.com routes: `zone` picks a host the server then calls, so it is an allowlist.
 *
 * Finding (F-3): /api/make/connect and /api/make/create took the user-supplied
 * `zone`, stripped a scheme and called `https://<zone>/...` with the caller's
 * API key, returning the upstream JSON. A signed-in user could aim the server at
 * any https host, including internal names that resolve privately, and read the
 * reply.
 *
 * Pinned here: only real Make.com zones are called, anything else is a 400 with
 * no outbound request, and a failure does not echo internal error text.
 *
 * Run: npm test
 */
'use strict';

process.env.APEX_NO_LISTEN = 'true';
process.env.JWT_SECRET = process.env.JWT_SECRET || 'test-jwt-secret-0123456789abcdef0123';
process.env.BOT_EMAIL_SECRET = process.env.BOT_EMAIL_SECRET || 'test-bot-email-secret-0123456789';

const test = require('node:test');
const assert = require('node:assert');
const http = require('node:http');
const crypto = require('node:crypto');

const outbound = [];
const realFetch = global.fetch;
let failWith = null;
global.fetch = async (url) => {
  outbound.push(String(url));
  if (failWith) throw failWith;
  return { ok: true, status: 200, text: async () => JSON.stringify({ id: 1, name: 'me', organizations: [], teams: [] }) };
};

const { app } = require('../server.js');

function token() {
  const payload = JSON.stringify({ id: 'u1', email: 'someone@example.test', exp: Date.now() + 60_000 });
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

async function post(path, body) {
  const res = await realFetch(base + path, {
    method: 'POST',
    headers: { 'content-type': 'application/json', authorization: `Bearer ${token()}` },
    body: JSON.stringify(body),
  });
  return { status: res.status, text: await res.text() };
}

const BAD_ZONES = [
  'attacker.example', 'internal.corp.local', '169.254.169.254', '127.0.0.1', 'localhost',
  'eu1.make.com@attacker.example', 'eu1.make.com.attacker.example', 'attacker.example/eu1.make.com',
  'eu1.make.com:8443', 'eu1.make.com/evil', 'eu1.make.com?x=1', 'eu1.make.com#x', 'eu1.make.com\\@evil.example',
  'make.com', 'evil.make.com', 'eu9.make.com', ' eu1.make.com', 'eu1.make.com\n.evil.example',
];

for (const zone of BAD_ZONES) {
  test(`connect refuses zone ${JSON.stringify(zone)} without any outbound request`, async () => {
    outbound.length = 0;
    const r = await post('/api/make/connect', { apiKey: 'k', zone });
    assert.strictEqual(r.status, 400, r.text);
    assert.deepStrictEqual(outbound, []);
  });
}

test('create refuses a zone outside the allowlist without any outbound request', async () => {
  outbound.length = 0;
  const r = await post('/api/make/create', { apiKey: 'k', zone: 'attacker.example', teamId: 1, blueprintFile: 'x.json' });
  assert.strictEqual(r.status, 400, r.text);
  assert.deepStrictEqual(outbound, []);
});

test('real Make.com zones still work, with or without a scheme, and the default is eu1', async () => {
  for (const [zone, host] of [
    [undefined, 'eu1.make.com'], ['eu2.make.com', 'eu2.make.com'], ['https://us1.make.com', 'us1.make.com'],
    ['us2.make.com', 'us2.make.com'], ['eu1.make.celonis.com', 'eu1.make.celonis.com'],
  ]) {
    outbound.length = 0;
    const r = await post('/api/make/connect', { apiKey: 'k', zone });
    assert.strictEqual(r.status, 200, `${zone}: ${r.text}`);
    assert.strictEqual(outbound[0], `https://${host}/api/v2/users/me`);
  }
});

test('a network failure does not echo internal error text', async () => {
  failWith = new Error('connect ECONNREFUSED 10.0.0.5:5432 INTERNAL-DETAIL');
  try {
    const r = await post('/api/make/connect', { apiKey: 'k', zone: 'eu1.make.com' });
    assert.strictEqual(r.status, 500);
    assert.ok(!r.text.includes('INTERNAL-DETAIL') && !r.text.includes('10.0.0.5'), r.text);
  } finally { failWith = null; }
});
