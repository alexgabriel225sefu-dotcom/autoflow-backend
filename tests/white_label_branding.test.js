/**
 * White-label tenant branding: host resolution, ?brand= preview override,
 * safe fallback to the default Apex4Traders branding, and rejection of
 * invalid/XSS-unsafe colors and URLs.
 *
 * Run: npm test
 */
'use strict';

process.env.APEX_NO_LISTEN = 'true';
process.env.JWT_SECRET = process.env.JWT_SECRET || 'test-jwt-secret-0123456789abcdef0123';
process.env.BOT_EMAIL_SECRET = process.env.BOT_EMAIL_SECRET || 'test-bot-email-secret-0123456789';
delete process.env.WHITE_LABEL_TENANT_OVERRIDES;

const test = require('node:test');
const assert = require('node:assert');
const http = require('node:http');

const { resolveBranding, sanitizeBranding, DEFAULT_TENANT } = require('../config/branding');
const { app } = require('../server.js');

let server, base;
test.before(async () => {
  server = http.createServer(app);
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  base = `http://127.0.0.1:${server.address().port}`;
});
test.after(() => server.close());

// ── Default fallback ────────────────────────────────────────────────────

test('no host match and no ?brand= resolves to the unmodified default Apex4Traders branding', () => {
  const b = resolveBranding({ host: 'some-unknown-host.example' });
  assert.strictEqual(b.tenant_id, 'default');
  assert.strictEqual(b.brand_name, DEFAULT_TENANT.brand_name);
  assert.strictEqual(b.primary_color, DEFAULT_TENANT.primary_color);
  assert.strictEqual(b.accent_color, DEFAULT_TENANT.accent_color);
  assert.strictEqual(b.hide_apex_footer, false);
});

test('the product\'s own domain resolves to the default branding', () => {
  const b = resolveBranding({ host: 'www.aicashsystem.space' });
  assert.strictEqual(b.tenant_id, 'default');
});

// ── Host resolution ──────────────────────────────────────────────────────

test('a Host header matching a tenant\'s custom_domains resolves that tenant', () => {
  const b = resolveBranding({ host: 'demo-broker.example' });
  assert.strictEqual(b.tenant_id, 'demo-broker');
  assert.strictEqual(b.brand_name, 'Demo Broker FX');
  assert.strictEqual(b.hide_apex_footer, true);
});

test('a Host header with a port still matches on hostname alone', () => {
  const b = resolveBranding({ host: 'demo-broker.example:8443' });
  assert.strictEqual(b.tenant_id, 'demo-broker');
});

// ── ?brand= preview override ─────────────────────────────────────────────

test('?brand=<slug> resolves that tenant regardless of Host', () => {
  const b = resolveBranding({ host: 'www.aicashsystem.space', brandSlug: 'demo-connextfx' });
  assert.strictEqual(b.tenant_id, 'demo-connextfx');
  assert.strictEqual(b.brand_name, 'ConnextFX (Demo)');
});

test('?brand= is case-insensitive', () => {
  const b = resolveBranding({ brandSlug: 'DEMO-BROKER' });
  assert.strictEqual(b.tenant_id, 'demo-broker');
});

test('an unknown ?brand= value falls back to host/default instead of erroring', () => {
  const b = resolveBranding({ host: 'www.aicashsystem.space', brandSlug: 'not-a-real-tenant' });
  assert.strictEqual(b.tenant_id, 'default');
});

// ── Invalid / XSS-unsafe input rejection ──────────────────────────────────

test('an invalid primary_color falls back to the default color', () => {
  const r = sanitizeBranding({ tenant_id: 'x', primary_color: 'javascript:alert(1)' });
  assert.strictEqual(r.primary_color, DEFAULT_TENANT.primary_color);
});

test('a non-hex color string is rejected', () => {
  const r = sanitizeBranding({ tenant_id: 'x', accent_color: 'red' });
  assert.strictEqual(r.accent_color, DEFAULT_TENANT.accent_color);
});

test('a valid 3- and 6-digit hex color is accepted', () => {
  assert.strictEqual(sanitizeBranding({ tenant_id: 'x', primary_color: '#ABC' }).primary_color, '#ABC');
  assert.strictEqual(sanitizeBranding({ tenant_id: 'x', primary_color: '#aabbcc' }).primary_color, '#aabbcc');
});

test('a javascript: logo_url is rejected in favor of the default', () => {
  const r = sanitizeBranding({ tenant_id: 'x', logo_url: 'javascript:alert(document.cookie)' });
  assert.strictEqual(r.logo_url, DEFAULT_TENANT.logo_url);
});

test('a data: logo_url is rejected', () => {
  const r = sanitizeBranding({ tenant_id: 'x', logo_url: 'data:text/html,<script>1</script>' });
  assert.strictEqual(r.logo_url, DEFAULT_TENANT.logo_url);
});

test('an https logo_url and a same-origin relative path are both accepted', () => {
  assert.strictEqual(
    sanitizeBranding({ tenant_id: 'x', logo_url: 'https://cdn.example.com/logo.png' }).logo_url,
    'https://cdn.example.com/logo.png',
  );
  assert.strictEqual(sanitizeBranding({ tenant_id: 'x', logo_url: '/logo.png' }).logo_url, '/logo.png');
});

test('an XSS-unsafe brand_name is rejected in favor of the default', () => {
  const r = sanitizeBranding({ tenant_id: 'x', brand_name: '<script>alert(1)</script>' });
  assert.strictEqual(r.brand_name, DEFAULT_TENANT.brand_name);
});

test('an XSS-unsafe support_email is rejected in favor of the default', () => {
  const r = sanitizeBranding({ tenant_id: 'x', support_email: '"><img src=x onerror=alert(1)>@x.com' });
  assert.strictEqual(r.support_email, DEFAULT_TENANT.support_email);
});

test('a well-formed support_email is accepted', () => {
  const r = sanitizeBranding({ tenant_id: 'x', support_email: 'help@broker.example' });
  assert.strictEqual(r.support_email, 'help@broker.example');
});

// ── HTTP endpoint ──────────────────────────────────────────────────────

test('GET /api/branding with no matching host returns the default branding JSON', async () => {
  const res = await fetch(`${base}/api/branding`, { headers: { host: 'www.aicashsystem.space' } });
  assert.strictEqual(res.status, 200);
  const body = await res.json();
  assert.strictEqual(body.tenant_id, 'default');
  assert.strictEqual(body.brand_name, DEFAULT_TENANT.brand_name);
});

test('GET /api/branding?brand=demo-broker returns the demo tenant', async () => {
  const res = await fetch(`${base}/api/branding?brand=demo-broker`);
  assert.strictEqual(res.status, 200);
  const body = await res.json();
  assert.strictEqual(body.tenant_id, 'demo-broker');
  assert.strictEqual(body.brand_name, 'Demo Broker FX');
});

test('GET /api/branding is unauthenticated (no Authorization header needed)', async () => {
  const res = await fetch(`${base}/api/branding`);
  assert.strictEqual(res.status, 200);
});
