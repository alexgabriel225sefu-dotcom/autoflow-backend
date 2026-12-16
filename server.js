const express = require('express');
const cors = require('cors');
const path = require('path');
const { createClient } = require('@supabase/supabase-js');
const Anthropic = require('@anthropic-ai/sdk');
const nodemailer = require('nodemailer');
const crypto = require('crypto');
const { resolveBranding } = require('./config/branding');

// A correlation id for an error the client must not see the inside of.
//
// Routes used to return the driver's own message — `detail: error.message` —
// which hands out schema, table names, constraint names, internal hostnames
// and sometimes a connection string to anyone who can provoke a failure. The
// client now gets a generic sentence plus this id; the log gets the real
// exception under the same id, so an operator can still find it in one grep.
function _errId(e) {
  const id = crypto.randomBytes(6).toString('hex');
  try {
    console.error(`[ERR ${id}]`, (e && (e.stack || e.message)) || String(e));
  } catch (_) { /* logging must never be the thing that fails a request */ }
  return id;
}

// ── Owner-secret gate ───────────────────────────────────
// Routes were gated by `?secret=<BOT_EMAIL_SECRET>`.
//
// BOT_EMAIL_SECRET is not an ordinary password: _licSecrets() derives the
// licence-signing key from it. Anything that learns it can MINT licence keys
// that verify. Putting it in a query string put it in every proxy log, access
// log and browser history along the way — and one of those routes sends email
// to an address the caller chooses, so a leaked secret is also a mail relay.
//
// It moves to a header, the comparison becomes constant-time, and a request
// that still carries it in the URL is refused rather than accepted, because
// such a request has already leaked it.
function _ownerSecretPresentInUrl(req) {
  return Boolean(req.query && req.query.secret);
}

function _ownerSecretOk(req) {
  const expected = process.env.BOT_EMAIL_SECRET || '';
  if (!expected) return false;               // unset is a misconfiguration, not permission
  if (_ownerSecretPresentInUrl(req)) return false;
  const supplied = String((req.headers && req.headers['x-owner-secret']) || '');
  if (!supplied) return false;
  const a = Buffer.from(supplied, 'utf8');
  const b = Buffer.from(expected, 'utf8');
  // Length is compared separately because timingSafeEqual throws on a
  // mismatch; the length of this secret is not the part worth protecting.
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

function _denyOwner(req, res) {
  if (_ownerSecretPresentInUrl(req)) {
    return res.status(403).json({
      error: 'A secret in the URL is not accepted.',
      code: 'SECRET_IN_URL',
      detail: 'Send it as the X-Owner-Secret header. A URL reaches proxy logs, access logs and browser history.',
    });
  }
  return res.status(403).json({ error: 'Forbidden' });
}

// ── Outbound URL safety (SSRF) ──────────────────────────
// A user-supplied callback URL is a request this server makes on the caller's
// behalf, from inside the private network. Checking the hostname STRING
// against a list of private prefixes lets through everything that is
// 127.0.0.1 without spelling it that way:
//
//     http://2130706433/          decimal integer
//     http://0177.0.0.1/          octal
//     http://[::ffff:127.0.0.1]/  IPv4-mapped IPv6
//     http://metadata.internal/   a NAME that resolves privately
//
// The last is the general case: no string inspection can tell where a hostname
// points. So this RESOLVES the name and requires every resolved address to be
// public, which also disposes of the numeric encodings.
//
// LIMITATION, stated rather than implied: this does not defeat DNS rebinding.
// Between this lookup and the request the name can be re-answered privately;
// closing that needs the socket pinned to the checked address, which fetch()
// does not expose.
const _dnsp = require('dns').promises;
const _net = require('net');

function _isPublicIp(ip) {
  if (_net.isIPv4(ip)) {
    const p = ip.split('.').map(Number);
    if (p[0] === 0 || p[0] === 10 || p[0] === 127) return false;
    if (p[0] === 169 && p[1] === 254) return false;                // link-local + cloud metadata
    if (p[0] === 172 && p[1] >= 16 && p[1] <= 31) return false;
    if (p[0] === 192 && p[1] === 168) return false;
    if (p[0] === 192 && p[1] === 0 && p[2] === 0) return false;
    if (p[0] === 100 && p[1] >= 64 && p[1] <= 127) return false;   // CGNAT
    if (p[0] >= 224) return false;                                  // multicast + reserved
    return true;
  }
  if (_net.isIPv6(ip)) {
    const a = ip.toLowerCase();
    if (a === '::' || a === '::1') return false;
    if (a.startsWith('fe8') || a.startsWith('fe9') ||
        a.startsWith('fea') || a.startsWith('feb')) return false;   // link-local
    if (a.startsWith('fc') || a.startsWith('fd')) return false;     // unique local
    if (a.startsWith('ff')) return false;                           // multicast
    // IPv4-mapped IPv6 — judge the embedded IPv4. BOTH spellings matter:
    // `new URL()` rewrites ::ffff:127.0.0.1 into ::ffff:7f00:1, so a check
    // that understood only the dotted form let the loopback straight through.
    const dotted = a.match(/^::ffff:(\d+\.\d+\.\d+\.\d+)$/);
    if (dotted) return _isPublicIp(dotted[1]);
    const hex = a.match(/^::ffff:([0-9a-f]{1,4}):([0-9a-f]{1,4})$/);
    if (hex) {
      const hi = parseInt(hex[1], 16), lo = parseInt(hex[2], 16);
      return _isPublicIp([hi >> 8, hi & 0xff, lo >> 8, lo & 0xff].join('.'));
    }
    return true;
  }
  return false;
}

async function assertPublicHttpUrl(raw) {
  let u;
  try { u = new URL(String(raw)); }
  catch (e) { throw new Error('callback URL is not a URL'); }

  if (u.protocol !== 'http:' && u.protocol !== 'https:') {
    throw new Error('callback URL must be http or https');
  }
  if (u.username || u.password) {
    throw new Error('callback URL must not carry credentials');
  }

  const host = u.hostname.replace(/^\[|\]$/g, '');
  if (_net.isIP(host)) {
    if (!_isPublicIp(host)) throw new Error('callback URL points at a private address');
    return u;
  }

  let addrs;
  try { addrs = await _dnsp.lookup(host, { all: true }); }
  catch (e) { throw new Error('callback URL host does not resolve'); }
  if (!addrs.length) throw new Error('callback URL host does not resolve');
  // EVERY address, not the first: a name answering with one public and one
  // private address must not be usable to reach the private one.
  for (const { address } of addrs) {
    if (!_isPublicIp(address)) throw new Error('callback URL resolves to a private address');
  }
  return u;
}
const stripe = process.env.STRIPE_SECRET_KEY ? require('stripe')(process.env.STRIPE_SECRET_KEY) : null;

process.on('uncaughtException', err => console.error('UNCAUGHT EXCEPTION:', err.stack || err));
process.on('unhandledRejection', err => console.error('UNHANDLED REJECTION:', err));

const app = express();
app.set('trust proxy', 1);
const rateLimit = require('express-rate-limit');
// ── Brand ───────────────────────────────────────────────
// One place decides what the product is called, where a buyer goes to get it,
// and which inbox answers them. These used to be literals scattered across
// email bodies, licence refusals and an OG card, which is how a customer could
// pay for Apex4Traders and receive mail from "AI Cash Systems" pointing at a
// domain that no longer resolves.
//
// There is no website right now. The Telegram bot IS the product surface, so
// every "where do I get this" answer points at the bot, not at a domain.
const BRAND         = process.env.BRAND_NAME || 'Apex4Traders';
const BOT_HANDLE    = process.env.TELEGRAM_BOT_USERNAME || 'FOREX_APEX_BOT';
const ACCESS_URL    = `https://t.me/${BOT_HANDLE}`;
// Kept as the default because it is the inbox that actually receives mail
// today. Set SUPPORT_EMAIL the day an @apex4traders address exists — nothing
// else has to change.
const SUPPORT_EMAIL = process.env.SUPPORT_EMAIL || 'supportaicashsystem@gmail.com';

const _ALLOWED_ORIGINS = new Set([
  'https://aicashsystem.onrender.com', 'https://aicashsystem.space', 'https://www.aicashsystem.space'
]);
// req.headers.origin is client-controlled — never use it directly to build a
// redirect URL. Restrict to the known site origins before it feeds success/
// return/cancel URLs (checkout, Stripe Connect onboarding, etc).
function _safeOrigin(req) {
  const requested = req.headers.origin || '';
  if (_ALLOWED_ORIGINS.has(requested)) return requested;
  // Fall back to the host actually serving this request, not to a hard-coded
  // domain. The old fallback sent a buyer who had just paid to a site that no
  // longer resolves; this app serves /thank-you itself, so its own host is the
  // one origin guaranteed to be reachable.
  const proto = (req.headers['x-forwarded-proto'] || req.protocol || 'https').split(',')[0].trim();
  const host  = req.get('host');
  return host ? `${proto}://${host}` : ACCESS_URL;
}
app.use(cors({
  // An explicit allowlist, and credentials:true — which is exactly why it must
  // never become '*'. A wildcard with credentials is rejected by browsers, and
  // a reflected origin with credentials lets any site read authenticated
  // responses. These three, or nothing.
  origin: ['https://aicashsystem.onrender.com', 'https://aicashsystem.space', 'https://www.aicashsystem.space'],
  credentials: true
}));

// ── Security headers ────────────────────────────────────
// There were none. A site that renders licence keys, a configurator that
// collects broker credentials, and JSON endpoints returning account data were
// all served with no CSP, no nosniff, no referrer policy and no frame
// protection.
//
// The referrer policy matters most: every page that ever carried a token or a
// licence key in its URL handed that URL to any third-party destination the
// user clicked through to.
//
// The CSP reflects what these pages actually load — dozens of them carry
// inline <script>, so 'unsafe-inline' is present because removing it means
// rewriting the pages, which is a deliberate piece of work rather than a side
// effect of adding a header. It still shuts the doors that cost nothing: no
// object, no <base> rewriting, no arbitrary form target, no framing.
const _CSP = [
  "default-src 'self'",
  "script-src 'self' 'unsafe-inline' https://js.stripe.com https://s3.tradingview.com https://telegram.org",
  "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://api.fontshare.com",
  "font-src 'self' data: https://fonts.gstatic.com https://api.fontshare.com https://cdn.fontshare.com",
  "img-src 'self' data: blob: https:",
  "connect-src 'self' https://api.stripe.com",
  "frame-src https://js.stripe.com https://hooks.stripe.com",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self' https://checkout.stripe.com",
  "frame-ancestors 'none'",
].join('; ');

app.use((req, res, next) => {
  res.set('X-Content-Type-Options', 'nosniff');
  res.set('Referrer-Policy', 'no-referrer');
  res.set('X-Frame-Options', 'DENY');
  res.set('Permissions-Policy', 'geolocation=(), microphone=(), camera=(), payment=(self)');
  res.set('Content-Security-Policy', _CSP);
  // Render terminates TLS; the header says so. Two years with subdomains, and
  // deliberately not preload — that is a one-way door for the whole domain and
  // belongs to whoever owns it, not to this middleware.
  if ((req.headers['x-forwarded-proto'] || 'https') !== 'http') {
    res.set('Strict-Transport-Security', 'max-age=63072000; includeSubDomains');
  }
  // Anything under /api is either authenticated or a one-shot answer. Neither
  // belongs in a shared cache.
  if (req.path.startsWith('/api/')) {
    res.set('Cache-Control', 'no-store, no-cache, must-revalidate, private');
    res.set('Pragma', 'no-cache');
  }
  next();
});
// Skip JSON body parsing where a webhook needs its untouched raw body.
// The Meta webhook needs the raw body preserved too (HMAC signature check in
// _metaVerifySignature can't hash a body that's already been re-serialized).
app.use((req, res, next) => {
  // Stripe needs the untouched raw body Buffer to verify its signature —
  // skip JSON parsing entirely here; the route below applies express.raw() itself.
  if (req.path === '/stripe-webhook') return next();
  if (req.path === '/webhooks/meta') {
    return express.json({ verify: (req2, res2, buf) => { req2.rawBody = buf; } })(req, res, next);
  }
  express.json()(req, res, next);
});
// Serve static assets (JS, CSS, images) but NOT HTML — HTML goes through route handlers
const _serveStatic = express.static(path.join(__dirname, 'public'), { index: false });
app.use((req, res, next) => {
  if (/\.html?$/i.test(req.path)) return next();
  _serveStatic(req, res, next);
});

// /health — DB ping to keep Supabase free tier from pausing (use for cron-job.org)
app.get('/health', async (req, res) => {
  let db = 'skip';
  if (supabase) {
    try {
      await supabase.from('licenses').select('*', { count: 'exact', head: true });
      db = 'ok';
    } catch(e) { db = 'error'; }
  }
  res.json({ ok: true, db, node: process.version, time: new Date().toISOString() });
});
app.get('/ping', (req, res) => res.json({ ok: true, version: 'v9-chat-fix', time: new Date().toISOString() }));

// /api/health — production readiness check. Reports true/false per integration.
// Never exposes secret values — only whether each required env var is present.
app.get('/api/health', async (req, res) => {
  const has = (v) => !!(process.env[v] && String(process.env[v]).trim());
  // Email is ready if ANY delivery path is fully configured.
  const emailReady =
    (has('RESEND_API_KEY') && has('RESEND_FROM')) ||
    has('BREVO_API_KEY') ||
    (has('BREVO_SMTP_USER') && has('BREVO_SMTP_PASS')) ||
    (has('GMAIL_USER') && has('GMAIL_APP_PASSWORD'));

  // Reads the ERROR, not just whether the call threw. supabase-js reports a
  // missing table in `error` and does not raise, so this used to set
  // dbConnect = true for a database with no `licenses` table at all — and
  // sale_ready with it. The one probe meant to warn that the licence store is
  // unusable was blind to the most complete way for it to be unusable.
  //
  // A real Supabase project in this account has no tables whatsoever; if
  // SUPABASE_URL ever points at it, every activation fails and this endpoint
  // said everything was fine.
  let dbConnect = false;
  let dbFault = null;
  if (supabase) {
    try {
      const { error } = await supabase.from('licenses')
        .select('*', { count: 'exact', head: true });
      if (error) { dbFault = _licenceStoreFault(error); }
      else { dbConnect = true; }
    } catch (e) { dbFault = _licenceStoreFault(e); }
  }

  const checks = {
    // CRITICAL — purchase → license → email flow cannot work without these
    license_signing_key:  has('BOT_EMAIL_SECRET'),
    supabase_url:         has('SUPABASE_URL'),
    supabase_key:         has('SUPABASE_SERVICE_KEY'),
    supabase_connects:    dbConnect,
    // Named separately because the two need opposite responses: SCHEMA means
    // the deployment points at the wrong or unmigrated database and will not
    // fix itself; UNREACHABLE clears on its own.
    supabase_fault:       dbFault,
    email_delivery:       emailReady,
    // RECOMMENDED — degraded experience if missing, but sale still completes
    ai_fallback:          has('GROQ_API_KEY') || has('ANTHROPIC_API_KEY') || has('GOOGLE_AI_API_KEY'),
    // Still read: it is the Telegram transport _notifyAdminAlert falls back to
    // for OWNER alerts. The affiliate program it was named after is gone.
    admin_alert_bot:      has('AFFILIATE_BOT_TOKEN'),
    stripe_secret_key:         has('STRIPE_SECRET_KEY'),
    stripe_webhook_secret:     has('STRIPE_WEBHOOK_SECRET'),
    session_secrets:      has('JWT_SECRET') && has('COOKIE_SECRET'),
  };

  const critical = ['license_signing_key','supabase_url','supabase_key','supabase_connects','email_delivery'];
  const missing = critical.filter(k => !checks[k]);
  const saleReady = missing.length === 0;

  res.status(saleReady ? 200 : 503).json({
    sale_ready: saleReady,
    missing_critical: missing,
    checks,
    env: process.env.NODE_ENV || 'unknown',
    time: new Date().toISOString(),
  });
});

// ── SETUP CHAT (early registration — must come before any catch-all) ──────────
const _setupChatLimiter = rateLimit({ windowMs: 60*1000, max: 15, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many messages — please wait a minute.' } });

const SETUP_SYSTEM = `You are a concise support assistant for ${BRAND} — a hosted
platform that executes forex strategies on the client's own cTrader account and
is operated through Telegram.
Help users get started. Be short and direct (2-4 sentences max). No markdown headers. Use plain text.
IMPORTANT: Always reply in English, whatever language the question was written in.
The whole platform speaks one language, and support is part of the platform.

THERE IS NOTHING TO DEPLOY. No Railway, no Docker, no exchange API key. The
platform is hosted and managed; the client only opens Telegram.

SETUP STEPS:
1. Open the Telegram link from the purchase email (it carries the licence key).
2. Connect the cTrader account when the bot asks — a demo account is the default.
3. Answer the short setup questions (instrument, style, risk).
4. The bot starts in DEMO. Going live is a separate, explicit step.

WHAT IT TRADES: forex majors with a USD leg, plus metals. Crypto, indices and
stock CFDs are not supported.

COMMON ERRORS:
- "Invalid license key" -> open the key via the Telegram link from the email.
- "Not activated" -> still in demo; live activation is deliberate and separate.
- No trades yet -> normal, forex moves at macro pace (0-3 trades a day).
SUPPORT EMAIL: ${SUPPORT_EMAIL}`;

app.post('/api/setup-chat', _setupChatLimiter, async (req, res) => {
  const { message, history = [] } = req.body || {};
  if (!message || typeof message !== 'string' || message.length > 500)
    return res.status(400).json({ error: 'Invalid message.' });

  // Smart static fallback — always available regardless of AI keys
  // Detects language (EN/RO) and responds accordingly
  function staticFallback(msg) {
    const m = msg.toLowerCase();
    // Keyword matching still accepts Romanian words, because visitors type them
    // — but every answer comes back in English, like the rest of the platform.
    if (m.includes('license') || m.includes('licenta') || m.includes('cheie') || m.includes('key'))
      return `Your licence key is emailed the moment payment clears. Opening the Telegram link in that email activates your account — there is nothing to copy by hand. If it never arrived, check Spam, then email ${SUPPORT_EMAIL}.`;
    if (m.includes('ctrader') || m.includes('broker') || m.includes('cont') || m.includes('account'))
      return 'You connect your cTrader account from inside the platform, when it asks. A demo account is the default and is enough to see everything working.';
    if (m.includes('demo') || m.includes('live') || m.includes('real money') || m.includes('bani reali'))
      return 'Every account starts in demo. Moving to live money is a separate, deliberate step that you take yourself — nothing switches on its own.';
    if (m.includes('crypto') || m.includes('bitcoin') || m.includes('btc') || m.includes('stock'))
      return 'Execution covers forex pairs with a USD leg, plus metals. Crypto, indices and stock CFDs are not supported.';
    if (m.includes('deploy') || m.includes('railway') || m.includes('docker') || m.includes('server'))
      return 'There is nothing to deploy. The platform is hosted and managed — you open Telegram, and that is the whole setup.';
    if (m.includes('trade') || m.includes('tranzac') || m.includes('no trades'))
      return 'Normal early on. Forex moves at macro pace, so 0-3 positions a day is the expected rate — a quiet day is the strategy working, not a fault.';
    if (m.includes('hello') || m.includes('hi') || m.includes('hey') || m.includes('salut') || m.includes('buna') || m.includes('help'))
      return `This is the ${BRAND} assistant. I can help with activation, connecting your cTrader account, and moving from demo to live.`;
    if (m.includes('support') || m.includes('contact') || m.includes('email') || m.includes('suport'))
      return `Direct support: ${SUPPORT_EMAIL}.`;
  }

  try {
    const ANTHROPIC_KEY_LOCAL = process.env.ANTHROPIC_API_KEY;
    if (ANTHROPIC_KEY_LOCAL) {
      const client = new Anthropic({ apiKey: ANTHROPIC_KEY_LOCAL });
      const msgs = [...history.slice(-6), { role: 'user', content: message }];
      const resp = await client.messages.create({
        model: 'claude-haiku-4-5-20251001', max_tokens: 300,
        system: SETUP_SYSTEM, messages: msgs
      });
      return res.json({ reply: resp.content[0]?.text || staticFallback(message) });
    }
    const groqKey = process.env.GROQ_API_KEY;
    if (groqKey) {
      const msgs = [{ role:'system', content: SETUP_SYSTEM },
        ...history.slice(-6), { role:'user', content: message }];
      const gr = await fetch('https://api.groq.com/openai/v1/chat/completions', {
        method: 'POST', headers: { 'Authorization': `Bearer ${groqKey}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: 'llama-3.1-8b-instant', messages: msgs, max_tokens: 300 })
      });
      const gd = await gr.json();
      const reply = gd.choices?.[0]?.message?.content;
      if (reply) return res.json({ reply });
    }
    return res.json({ reply: staticFallback(message) });
  } catch(e) {
    console.error('[SETUP-CHAT] error:', e.message);
    return res.json({ reply: staticFallback(message) });
  }
});
// Public, read-only. Resolves the active white-label tenant from the Host
// header, or from ?brand=<slug> for a live preview link sent to a
// prospective broker before any DNS or domain work is done. No tenant
// matches (including every request to the product's own domain): the
// response is the unmodified default Apex4Traders branding.
app.get('/api/branding', (req, res) => {
  const branding = resolveBranding({ host: req.get('host'), brandSlug: req.query.brand });
  res.set('Cache-Control', 'public, max-age=60');
  res.json(branding);
});
app.get('/api/app-status', auth, (req, res) => res.json({
  ai_openai:       !!process.env.OPENAI_API_KEY,
  ai_anthropic:    !!process.env.ANTHROPIC_API_KEY,
  ai_works:        !!(process.env.OPENAI_API_KEY || process.env.ANTHROPIC_API_KEY),
  email_works:     !!(process.env.BREVO_API_KEY || (process.env.BREVO_SMTP_USER && process.env.BREVO_SMTP_PASS)),
  supabase:        !!process.env.SUPABASE_URL,
  verdict: !!(process.env.OPENAI_API_KEY || process.env.ANTHROPIC_API_KEY) ? '✅ Aplicatia functioneaza complet' : '❌ Lipseste cheia AI — Wizard/Chat/Email nu merg'
}));
app.get('/api/email-config', auth, (req, res) => res.json({
  brevo_api_key:  !!process.env.BREVO_API_KEY,
  brevo_smtp_user: !!process.env.BREVO_SMTP_USER,
  brevo_smtp_pass: !!process.env.BREVO_SMTP_PASS,
  sender_email:   !!process.env.SENDER_EMAIL,
  supabase:       !!process.env.SUPABASE_URL,
  email_will_send: !!(process.env.BREVO_API_KEY || (process.env.BREVO_SMTP_USER && process.env.BREVO_SMTP_PASS)),
}));

// ── ENV VARIABLES ──
const SUPABASE_URL = process.env.SUPABASE_URL;
const SUPABASE_KEY = process.env.SUPABASE_SERVICE_KEY;
const ANTHROPIC_KEY = process.env.ANTHROPIC_API_KEY;
const OPENAI_KEY = process.env.OPENAI_API_KEY;
const HEYGEN_KEY = process.env.HEYGEN_API_KEY;
const CREATIFY_API_ID  = process.env.CREATIFY_API_ID  || '';
const CREATIFY_API_KEY = process.env.CREATIFY_API_KEY || '';
const _IS_PROD = process.env.NODE_ENV === 'production' || process.env.RENDER === 'true';

// Every secret whose ABSENCE is unsafe or silently destructive, checked in ONE
// pass so a failed boot names all of them at once. Failing on the first would
// mean discovering the list one deploy at a time, with the service down in
// between — which is precisely the outage this is meant to prevent.
//
// Deliberately NOT everything the service uses. A missing Stripe key breaks
// checkout loudly and the site still serves; refusing to boot over it would
// turn a degraded service into no service. These two are different: without
// them the service keeps working while being WRONG.
function _requireProductionSecrets() {
  const required = [
    ['JWT_SECRET',
     'signs sessions AND derives the key that encrypts client bot configs at ' +
     'rest (_botConfigKey). Generating one per process silently orphans every ' +
     'stored config on restart and across instances.'],
    ['BOT_EMAIL_SECRET',
     'signs licence keys. Without it they are signed with a constant published ' +
     'in this repository, so anyone reading the source can mint a valid ' +
     'signature.'],
  ];
  const missing = required.filter(([k]) => !String(process.env[k] || '').trim());
  if (!_IS_PROD || missing.length === 0) return;
  console.error('\n[FATAL] This is production and required secrets are missing:\n');
  for (const [k, why] of missing) console.error(`  • ${k} — ${why}\n`);
  console.error('Set them in the Render dashboard, then redeploy. render.yaml\n' +
                'already declares JWT_SECRET with generateValue: true.\n');
  process.exit(1);
}
_requireProductionSecrets();
const JWT_SECRET = process.env.JWT_SECRET || (() => {
  const fallback = require('crypto').randomBytes(32).toString('hex');
  console.warn('[WARN] JWT_SECRET not set — generated a random secret for this DEV session. Sessions reset on restart and stored bot configs will not decrypt.');
  return fallback;
})();
const COOKIE_SECRET = process.env.COOKIE_SECRET || JWT_SECRET + '-cookie';
const BREVO_API_KEY = process.env.BREVO_API_KEY;
const RESEND_API_KEY = process.env.RESEND_API_KEY;
const SENDER_EMAIL = process.env.SENDER_EMAIL || process.env.BREVO_SMTP_USER || SUPPORT_EMAIL;
const SENDER_NAME  = process.env.SENDER_NAME  || BRAND;

// ── UNIVERSAL EMAIL SENDER ──────────────────────────────────
// Priority: Resend → Brevo API → SMTP transporter
async function _sendEmail({ to, subject, html, fromName }) {
  const from = fromName || SENDER_NAME;
  const sender = SENDER_EMAIL;

  // 1. Resend (fastest, works immediately)
  if (RESEND_API_KEY) {
    // RESEND_FROM must be set to a verified Resend sender on the domain
    // registered with Resend, e.g. "Apex4Traders <bot@your-verified-domain>"
    // Without it, emails may be blocked. Set RESEND_FROM in Render env vars.
    const resendFrom = process.env.RESEND_FROM;
    if (!resendFrom) { console.warn('[WARN] RESEND_FROM not set — Resend will likely reject the send. Set it to a verified sender.'); }
    try {
      const r = await fetch('https://api.resend.com/emails', {
        method: 'POST',
        headers: { 'Authorization': `Bearer ${RESEND_API_KEY}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ from: resendFrom, to: [to], subject, html }),
        signal: AbortSignal.timeout(12000),
      });
      if (r.ok) { addLog(`Email sent via Resend to ${to}`, 'email', 'success'); return { ok: true, method: 'resend' }; }
      const err = await r.text(); throw new Error(err);
    } catch(e) { console.error('Resend error:', e.message); }
  }

  // 2. Brevo API
  if (BREVO_API_KEY) {
    try {
      const r = await fetch('https://api.brevo.com/v3/smtp/email', {
        method: 'POST',
        headers: { 'api-key': BREVO_API_KEY, 'Content-Type': 'application/json' },
        body: JSON.stringify({ sender: { name: from, email: sender }, to: [{ email: to }], subject, htmlContent: html }),
        signal: AbortSignal.timeout(12000),
      });
      if (r.ok) { addLog(`Email sent via Brevo to ${to}`, 'email', 'success'); return { ok: true, method: 'brevo' }; }
      const err = await r.text(); throw new Error(err);
    } catch(e) { console.error('Brevo API error:', e.message); }
  }

  // 3. SMTP fallback (Brevo SMTP or Gmail)
  if (transporter) {
    try {
      const smtpFrom = (GMAIL_USER && GMAIL_PASS) ? `"${from}" <${GMAIL_USER}>` : `"${from}" <${sender}>`;
      await Promise.race([
        transporter.sendMail({ from: smtpFrom, to, subject, html }),
        new Promise((_, rej) => setTimeout(() => rej(new Error('SMTP timeout')), 15000)),
      ]);
      addLog(`Email sent via SMTP to ${to}`, 'email', 'success');
      return { ok: true, method: 'smtp' };
    } catch(e) { console.error('SMTP error:', e.message); return { ok: false, error: e.message }; }
  }

  return { ok: false, error: 'No email provider configured' };
}

// ── GLOBAL HTML ESCAPE HELPER ──
const _he = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');

// ── COURSE ACCESS COOKIE HELPERS ──
function _parseCookies(req) {
  const out = {};
  (req.headers.cookie || '').split(';').forEach(p => {
    const [k, ...v] = p.trim().split('=');
    if (k) out[k.trim()] = decodeURIComponent(v.join('='));
  });
  return out;
}


// ── CLIENTS (wrapped in try-catch so a bad key never crashes the server) ──
let supabase = null;
try { if (SUPABASE_URL && SUPABASE_KEY) supabase = createClient(SUPABASE_URL, SUPABASE_KEY); } catch(e) { console.error('Supabase init error:', e.message); }

let anthropic = null;
try { if (ANTHROPIC_KEY) anthropic = new Anthropic({ apiKey: ANTHROPIC_KEY }); } catch(e) { console.error('Anthropic init error:', e.message); }

// ── SMTP TRANSPORTER (Brevo → Gmail fallback) ──
const BREVO_USER = process.env.BREVO_SMTP_USER;
const BREVO_PASS = process.env.BREVO_SMTP_PASS;
const GMAIL_USER = process.env.GMAIL_USER;
const GMAIL_PASS = process.env.GMAIL_APP_PASSWORD;
let transporter = null;
try {
  if (BREVO_USER && BREVO_PASS) {
    transporter = nodemailer.createTransport({ host: 'smtp-relay.brevo.com', port: 587, secure: false, auth: { user: BREVO_USER, pass: BREVO_PASS } });
  } else if (GMAIL_USER && GMAIL_PASS) {
    transporter = nodemailer.createTransport({ service: 'gmail', auth: { user: GMAIL_USER, pass: GMAIL_PASS } });
    console.log('[EMAIL] Gmail SMTP transporter initialized');
  }
} catch(e) { console.error('Nodemailer init error:', e.message); }

// ── RECENT CLICK DEDUPE (ref|ip → ts) — collapse refreshes within 30 min so a
// single visitor reloading the page doesn't inflate the visit count. ──
const _recentClicks = new Map();
const _CLICK_DEDUPE_MS = 30 * 60 * 1000;

// ── IN-MEMORY LOGS ──
const logs = [];
function addLog(msg, type = 'info', status = 'success') {
  logs.unshift({ msg, type, status, time: new Date().toISOString() });
  if (logs.length > 200) logs.pop();
}
// Mask a customer email before it goes into the (dashboard-readable) log store.
// A licence key is an entitlement credential: whoever holds one can claim the
// product. It was being written into addLog() on grant, trial, activation,
// sale and revocation — and those lines reach Render's log stream, any log
// aggregator in front of it, support exports and screenshots. A log store is
// not a credential store, and treating it as one means every future log leak
// is also a licence leak.
//
// What is kept is enough to correlate an operational event with a customer:
// the product prefix and the first group. For the current 26-character format
// that discloses 25 bits and leaves 105 unguessable; for a legacy key it
// discloses 20 of 60. Neither is usable as a credential, and both are
// distinctive enough to answer "which licence was that" in a log.
//
// Deliberately NOT a hash: a stable SHA of the key is itself a durable
// identifier an attacker can correlate across systems, and it invites someone
// to build a rainbow table over a keyspace we control the format of.
function _maskLicence(key) {
  const s = String(key || '').trim();
  if (!s) return '(none)';
  const parts = s.split('-');
  if (parts.length < 3) return s.slice(0, 4) + '****';     // unrecognised shape
  return [parts[0], parts[1], ...parts.slice(2).map(() => '****')].join('-');
}

function _maskEmail(email) {
  const s = String(email || '');
  const at = s.indexOf('@');
  if (at <= 0) return s ? '***' : '';
  return `${s[0]}***${s.slice(at)}`;
}

// ── SIGNED TOKEN ──
function createToken(user) {
  const payload = JSON.stringify({ id: user.id, email: user.email, exp: Date.now() + 30*24*60*60*1000 });
  const sig = crypto.createHmac('sha256', JWT_SECRET).update(payload).digest('hex').slice(0, 32);
  return Buffer.from(payload).toString('base64') + '.' + sig;
}
function verifyToken(token) {
  try {
    if (!token || !token.includes('.')) return null;
    const dot = token.lastIndexOf('.');
    const b64 = token.slice(0, dot);
    const sig = token.slice(dot + 1);
    const raw = Buffer.from(b64, 'base64').toString('utf8');
    const check = crypto.createHmac('sha256', JWT_SECRET).update(raw).digest('hex').slice(0, 32);
    try { if (!crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(check))) return null; } catch { return null; }
    const payload = JSON.parse(raw);
    if (payload.exp && payload.exp < Date.now()) return null;
    return payload;
  } catch(e) { return null; }
}

// ── AUTH MIDDLEWARE ──
function auth(req, res, next) {
  const header = req.headers.authorization;
  if (!header) return res.status(401).json({ error: 'No token' });
  const token = header.replace('Bearer ', '');
  const payload = verifyToken(token);
  if (!payload) return res.status(401).json({ error: 'Invalid token' });
  req.user = payload;
  next();
}

// ── RATE LIMITERS ──
const _authLimiter    = rateLimit({ windowMs: 15*60*1000, max: 10, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many attempts. Try again in 15 minutes.' } });
const _codeLimiter    = rateLimit({ windowMs: 15*60*1000, max: 30, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many code attempts. Try again in 15 minutes.' } });
const _aiLimiter      = rateLimit({ windowMs: 60*1000, max: 5, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many AI requests. Slow down.' } });
const _emailLimiter   = rateLimit({ windowMs: 15*60*1000, max: 10, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many email requests. Try again later.' } });
const _webhookLimiter = rateLimit({ windowMs: 60*1000, max: 30, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many webhook requests.' } });
const _paymentLimiter = rateLimit({ windowMs: 15*60*1000, max: 8, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many payment requests — please wait a few minutes.' } });
const _licenseLimiter = rateLimit({ windowMs: 60*1000, max: 10, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many license checks — please slow down.' } });

// ════════════════════════════════════════
// AUTH ROUTES
// ════════════════════════════════════════

const ADMIN_EMAIL = (process.env.ADMIN_EMAIL || '').toLowerCase();
const ADMIN_CODE  = process.env.ADMIN_CODE  || '';
if (!ADMIN_EMAIL || !ADMIN_CODE) console.warn('[WARN] ADMIN_EMAIL or ADMIN_CODE env var not set — admin login disabled');

// POST /api/auth/login
// ── LEGACY LOGIN: per-account throttle, constant-time compare, longer codes ──
// The per-IP limiter alone leaves a distributed guesser unthrottled against one
// account. Ten failures per account per 15 minutes is far below what 64-bit
// codes need and far above what a person mistypes; while it is locked even the
// right code is refused.
const _loginFailures = new Map();                 // email -> { n, first }
const _LOGIN_MAX_FAILS = 10;
const _LOGIN_WINDOW_MS = 15 * 60 * 1000;
function _loginLocked(email, now = Date.now()) {
  const e = _loginFailures.get(email);
  if (!e) return false;
  if (now - e.first > _LOGIN_WINDOW_MS) { _loginFailures.delete(email); return false; }
  return e.n >= _LOGIN_MAX_FAILS;
}
function _loginFailed(email, now = Date.now()) {
  if (_loginFailures.size > 5000) {
    for (const [k, v] of _loginFailures) if (now - v.first > _LOGIN_WINDOW_MS) _loginFailures.delete(k);
    if (_loginFailures.size > 5000) _loginFailures.clear();
  }
  const e = _loginFailures.get(email);
  if (!e || now - e.first > _LOGIN_WINDOW_MS) _loginFailures.set(email, { n: 1, first: now });
  else e.n += 1;
}
function _safeEq(a, b) {
  const ha = crypto.createHash('sha256').update(String(a)).digest();
  const hb = crypto.createHash('sha256').update(String(b)).digest();
  return crypto.timingSafeEqual(ha, hb);
}
const _newAccessCode = () => crypto.randomBytes(8).toString('hex').toUpperCase();

app.post('/api/auth/login', _authLimiter, async (req, res) => {
  const { email: rawEmail, code: rawCode } = req.body || {};
  if (!rawEmail || !rawCode) return res.status(400).json({ error: 'Email and code required' });
  if (typeof rawEmail !== 'string' || typeof rawCode !== 'string' || rawEmail.length > 254 || rawCode.length > 128) {
    return res.status(400).json({ error: 'Email and code required' });
  }
  const email = rawEmail, code = rawCode;
  const accountKey = email.trim().toLowerCase();
  if (_loginLocked(accountKey)) {
    return res.status(429).json({ error: 'Too many failed attempts for this account. Try again in 15 minutes.' });
  }

  try {
    if (supabase) {
      // Check users table first (manually created accounts)
      const { data: userData } = await supabase
        .from('users')
        .select('*')
        .eq('email', email.toLowerCase())
        .eq('code', code.toUpperCase())
        .single();

      if (userData) {
        const token = createToken(userData);
        addLog(`User logged in: ${email}`, 'auth', 'success');
        return res.json({ token, user: { id: userData.id, email: userData.email, name: userData.name || email.split('@')[0], plan: userData.plan || 'pro' } });
      }

      // Also check purchases table (course buyers logging into the app)
      const { data: purchaseData } = await supabase
        .from('purchases')
        .select('*')
        .eq('email', email.toLowerCase())
        .eq('code', code.toUpperCase())
        .single();

      if (purchaseData) {
        const token = createToken(purchaseData);
        addLog(`Buyer logged in: ${email}`, 'auth', 'success');
        return res.json({ token, user: { id: purchaseData.id || purchaseData.email, email: purchaseData.email, name: email.split('@')[0], plan: purchaseData.plan || 'starter' } });
      }
    }

    // Fallback hardcoded admin access
    if (ADMIN_EMAIL && ADMIN_CODE && _safeEq(email.toLowerCase(), ADMIN_EMAIL) && _safeEq(code.toUpperCase(), ADMIN_CODE.toUpperCase())) {
      const user = { id: 'admin', email: email.toLowerCase(), name: 'Admin', plan: 'pro' };
      const token = createToken(user);
      addLog(`Admin logged in: ${email}`, 'auth', 'success');
      return res.json({ token, user });
    }

    _loginFailed(accountKey);
    addLog(`Failed login attempt: ${_maskEmail(email)}`, 'auth', 'error');
    return res.status(401).json({ error: 'Invalid email or access code.' });
  } catch (e) {
    console.error('Login error:', e);
    return res.status(500).json({ error: 'Server error. Please try again.' });
  }
});

// POST /api/auth/create-user (admin only)
app.post('/api/auth/create-user', auth, _authLimiter, async (req, res) => {
  if (req.user.email !== ADMIN_EMAIL) return res.status(403).json({ error: 'Forbidden' });
  const { email, name, plan } = req.body;
  if (!email) return res.status(400).json({ error: 'Email required' });
  const code = _newAccessCode();
  try {
    if (supabase) {
      const { data, error } = await supabase.from('users').insert([{ email: email.toLowerCase(), name, code, plan: plan || 'starter' }]).select().single();
      if (error) return res.status(400).json({ error: 'Could not create user' });
      addLog(`New user created: ${email}`, 'auth', 'success');
      return res.json({ success: true, email, code, plan: plan || 'starter' });
    }
    res.json({ success: true, email, code, plan: plan || 'starter' });
  } catch (e) {
    res.status(500).json({ error: 'Failed to create user' });
  }
});

// ════════════════════════════════════════
// AI ROUTES
// ════════════════════════════════════════

// POST /api/ai/generate — single prompt generation
app.post('/api/ai/generate', auth, _aiLimiter, async (req, res) => {
  const { prompt, jsonMode } = req.body;
  if (!prompt) return res.status(400).json({ error: 'Prompt required' });

  try {
    // Try OpenAI first
    if (OPENAI_KEY) {
      const body = {
        model: 'gpt-4o',
        max_tokens: 2000,
        messages: [{ role: 'user', content: prompt }]
      };
      if (jsonMode) body.response_format = { type: 'json_object' };
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 30000);
      try {
        const response = await fetch('https://api.openai.com/v1/chat/completions', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + OPENAI_KEY },
          body: JSON.stringify(body),
          signal: controller.signal
        });
        clearTimeout(timeout);
        const data = await response.json();
        if (data.choices && data.choices[0]) {
          const output = data.choices[0].message.content;
          addLog('AI generation completed', 'ai', 'success');
          return res.json({ output });
        }
        console.error('OpenAI unexpected response:', JSON.stringify(data).slice(0, 200));
      } catch (fetchErr) {
        clearTimeout(timeout);
        if (fetchErr.name === 'AbortError') console.error('OpenAI request timed out after 30s');
        else console.error('OpenAI fetch error:', fetchErr.message);
      }
    }

    // Try Anthropic Claude
    if (anthropic) {
      const anthropicTimeout = new Promise((_, reject) =>
        setTimeout(() => reject(new Error('Anthropic timeout')), 28000)
      );
      const anthropicCall = anthropic.messages.create({
        model: 'claude-sonnet-4-6',
        max_tokens: 2000,
        messages: [{ role: 'user', content: prompt }]
      });
      const msg = await Promise.race([anthropicCall, anthropicTimeout]);
      const output = msg.content[0].text;
      addLog('AI generation completed (Claude)', 'ai', 'success');
      return res.json({ output });
    }

    return res.status(500).json({ error: 'No AI provider configured. Set OPENAI_API_KEY or ANTHROPIC_API_KEY in Render environment variables.' });
  } catch (e) {
    console.error('AI generate error:', e);
    addLog('AI generation failed: ' + e.message, 'ai', 'error');
    res.status(500).json({ error: 'AI generation failed. Please try again.' });
  }
});

// ════════════════════════════════════════
// AUTOMATION ENGINE
// ════════════════════════════════════════

// Persistent store — file-based fallback so automations survive Render restarts
const fs = require('fs');
const STORE_FILE = path.join(__dirname, 'data', 'automations.json');
const automationStore = new Map();

function loadStore() {
  try {
    if (!fs.existsSync(path.join(__dirname, 'data'))) fs.mkdirSync(path.join(__dirname, 'data'));
    if (fs.existsSync(STORE_FILE)) {
      const items = JSON.parse(fs.readFileSync(STORE_FILE, 'utf8'));
      items.forEach(a => automationStore.set(a.webhook_id, a));
      console.log(`Loaded ${items.length} automations from disk`);
    }
  } catch(e) { console.error('Store load error:', e.message); }
}

function saveStore() {
  if (!fs.existsSync(path.join(__dirname, 'data'))) {
    try { fs.mkdirSync(path.join(__dirname, 'data')); } catch(e) {}
  }
  fs.promises.writeFile(STORE_FILE, JSON.stringify([...automationStore.values()]), 'utf8')
    .catch(e => console.error('Store save error:', e.message));
}

loadStore();

async function callAI(systemPrompt, userMessage) {
  const today = new Date().toLocaleDateString('en-GB', { weekday:'long', year:'numeric', month:'long', day:'numeric' });
  const fullSystem = `${systemPrompt}\n\nToday's date is: ${today}.`;
  if (OPENAI_KEY) {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 28000);
    try {
      const r = await fetch('https://api.openai.com/v1/chat/completions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + OPENAI_KEY },
        body: JSON.stringify({ model: 'gpt-4o', max_tokens: 600,
          messages: [{ role: 'system', content: fullSystem }, { role: 'user', content: userMessage }] }),
        signal: controller.signal
      });
      clearTimeout(timeoutId);
      const d = await r.json();
      if (d.choices && d.choices[0]) return d.choices[0].message.content;
    } catch(e) {
      clearTimeout(timeoutId);
      throw e;
    }
  }
  if (anthropic) {
    const msg = await Promise.race([
      anthropic.messages.create({ model: 'claude-sonnet-4-6', max_tokens: 600,
        system: fullSystem, messages: [{ role: 'user', content: userMessage }] }),
      new Promise((_, reject) => setTimeout(() => reject(new Error('Anthropic timeout')), 28000))
    ]);
    return msg.content[0].text;
  }
  throw new Error('No AI provider configured');
}



async function sendNotifyEmail(to, automationName, userMsg, aiMsg) {
  const subject = `New message — ${_he(automationName)}`;
  const html = `<div style="font-family:sans-serif;max-width:580px;margin:0 auto;padding:24px">
    <h2 style="color:#E53E2E;margin-bottom:4px">💬 New customer message</h2>
    <p style="color:#888;font-size:13px;margin-bottom:20px">${_he(automationName)} · Blueprint Studio</p>
    <div style="background:#f5f5f5;border-radius:10px;padding:16px;margin-bottom:14px">
      <p style="font-size:11px;text-transform:uppercase;color:#999;margin-bottom:6px">Customer</p>
      <p style="font-size:14px;color:#222;line-height:1.6;margin:0">${_he(userMsg).replace(/\n/g,'<br>')}</p>
    </div>
    <div style="background:#fff3f2;border-left:3px solid #E53E2E;border-radius:10px;padding:16px">
      <p style="font-size:11px;text-transform:uppercase;color:#E53E2E;margin-bottom:6px">AI Reply</p>
      <p style="font-size:14px;color:#222;line-height:1.6;margin:0">${_he(aiMsg).replace(/\n/g,'<br>')}</p>
    </div>
    <p style="color:#ccc;font-size:11px;margin-top:18px;text-align:center">${BRAND}</p>
  </div>`;
  await _sendEmail({ to, subject, html });
}

async function getAutomation(webhookId) {
  if (supabase) {
    try {
      const { data } = await supabase.from('automations').select('*').eq('webhook_id', webhookId).single();
      if (data) return data;
    } catch(e) {}
  }
  return automationStore.get(webhookId) || null;
}

async function incrementCount(webhookId, current, userMessage, aiReply) {
  const newCount = (current || 0) + 1;
  const logEntry = { time: new Date().toISOString(), user: userMessage?.slice(0,300), reply: aiReply?.slice(0,500) };

  // Update in-memory store
  if (automationStore.has(webhookId)) {
    const a = automationStore.get(webhookId);
    a.messages_count = newCount;
    if (!a.message_log) a.message_log = [];
    a.message_log.unshift(logEntry);
    if (a.message_log.length > 20) a.message_log.pop();
    saveStore();
  }

  // Update Supabase
  if (supabase) {
    try {
      const { data: cur } = await supabase.from('automations').select('message_log').eq('webhook_id', webhookId).single();
      const existingLog = cur?.message_log || [];
      existingLog.unshift(logEntry);
      if (existingLog.length > 20) existingLog.pop();
      await supabase.from('automations').update({ messages_count: newCount, message_log: existingLog }).eq('webhook_id', webhookId);
    } catch(e) {}
  }
}

// GET /api/automations/:id/messages
app.get('/api/automations/:id/messages', auth, async (req, res) => {
  if (supabase) {
    try {
      const { data } = await supabase.from('automations').select('message_log,user_id').eq('webhook_id', req.params.id).single();
      if (data && String(data.user_id) === String(req.user.id)) return res.json({ messages: data.message_log || [] });
    } catch(e) {}
  }
  const a = automationStore.get(req.params.id);
  if (!a || String(a.user_id) !== String(req.user.id)) return res.status(404).json({ error: 'Not found' });
  res.json({ messages: a.message_log || [] });
});

// GET /api/automations
app.get('/api/automations', auth, async (req, res) => {
  const userId = String(req.user.id);
  if (supabase) {
    try {
      const { data, error } = await supabase.from('automations').select('*').eq('user_id', userId).order('created_at', { ascending: false });
      if (!error) return res.json({ automations: data || [] });
    } catch(e) {}
  }
  const items = [...automationStore.values()].filter(a => String(a.user_id) === userId);
  res.json({ automations: items });
});

// POST /api/automations
app.post('/api/automations', auth, async (req, res) => {
  const { name, type, system_prompt, config } = req.body;
  if (!name || !type || !system_prompt) return res.status(400).json({ error: 'name, type, system_prompt required' });
  const webhook_id = crypto.randomBytes(10).toString('hex');
  const automation = {
    id: webhook_id,
    user_id: String(req.user.id),
    webhook_id, name, type, system_prompt,
    config: config || {},
    active: true, messages_count: 0,
    created_at: new Date().toISOString()
  };
  const proto = (process.env.NODE_ENV === 'production' || process.env.RENDER) ? 'https' : req.protocol;
  const webhookUrl = `${proto}://${req.get('host')}/webhook/${webhook_id}`;
  if (supabase) {
    try {
      const { data, error } = await supabase.from('automations').insert([automation]).select().single();
      if (!error && data) {
        addLog(`Automation created: ${name}`, 'automation', 'success');
        return res.json({ automation: data, webhook_url: webhookUrl });
      }
    } catch(e) {}
  }
  automationStore.set(webhook_id, automation);
  saveStore();
  addLog(`Automation created: ${name}`, 'automation', 'success');
  res.json({ automation, webhook_url: webhookUrl });
});

// DELETE /api/automations/:id
app.delete('/api/automations/:id', auth, async (req, res) => {
  if (supabase) {
    try { await supabase.from('automations').delete().eq('webhook_id', req.params.id).eq('user_id', String(req.user.id)); } catch(e) {}
  }
  const a = automationStore.get(req.params.id);
  if (a && String(a.user_id) === String(req.user.id)) { automationStore.delete(req.params.id); saveStore(); }
  res.json({ success: true });
});

// PATCH /api/automations/:id — update notify_email (and other config fields)
app.patch('/api/automations/:id', auth, async (req, res) => {
  const { notify_email } = req.body;
  if (supabase) {
    try {
      const { data: cur } = await supabase.from('automations').select('config,user_id').eq('webhook_id', req.params.id).single();
      if (cur && String(cur.user_id) === String(req.user.id)) {
        const newConfig = { ...(cur.config || {}), notify_email: notify_email || undefined };
        if (!notify_email) delete newConfig.notify_email;
        const { data: updated } = await supabase.from('automations').update({ config: newConfig }).eq('webhook_id', req.params.id).select().single();
        if (updated) return res.json({ automation: updated });
      }
    } catch(e) {}
  }
  const a = automationStore.get(req.params.id);
  if (!a || String(a.user_id) !== String(req.user.id)) return res.status(404).json({ error: 'Not found' });
  if (notify_email) a.config = { ...(a.config || {}), notify_email };
  else if (a.config) delete a.config.notify_email;
  saveStore();
  res.json({ automation: a });
});

// PATCH /api/automations/:id/toggle
app.patch('/api/automations/:id/toggle', auth, async (req, res) => {
  if (supabase) {
    try {
      const { data } = await supabase.from('automations').select('active,user_id').eq('webhook_id', req.params.id).single();
      if (data) {
        if (String(data.user_id) !== String(req.user.id)) return res.status(403).json({ error: 'Forbidden' });
        const { data: updated } = await supabase.from('automations').update({ active: !data.active }).eq('webhook_id', req.params.id).select().single();
        return res.json({ automation: updated });
      }
    } catch(e) {}
  }
  const a = automationStore.get(req.params.id);
  if (!a || String(a.user_id) !== String(req.user.id)) return res.status(404).json({ error: 'Not found' });
  a.active = !a.active; saveStore(); return res.json({ automation: a });
});

// ── AUTOMATION WEBHOOK: email relay and callback hardening ──
function _renderReplyHtml(text) {
  const esc = String(text == null ? '' : text)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  return `<div style="font-family:sans-serif;max-width:600px;margin:0 auto;padding:20px"><p>${esc.replace(/\n/g, '<br>')}</p></div>`;
}
// One plain address, nothing else: no lists, no display names, no header
// injection through a newline.
function _plainEmailAddress(v) {
  if (typeof v !== 'string') return null;
  const a = v.trim().toLowerCase();
  if (a.length > 254) return null;
  return /^[a-z0-9._%+-]{1,64}@[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(a) ? a : null;
}
// The webhook id is the only credential, so what it can send is capped: one mail
// per recipient per 10 minutes and 30 mails per webhook per hour.
const _relayRecipient = new Map();
const _relayHook = new Map();
function _emailRelayAllowed(webhookId, to, now = Date.now()) {
  if (_relayRecipient.size > 10000) { _relayRecipient.clear(); _relayHook.clear(); }
  const rk = `${webhookId}|${to}`;
  const last = _relayRecipient.get(rk);
  if (last !== undefined && now - last < 10 * 60 * 1000) return false;
  const h = _relayHook.get(webhookId);
  const w = (h && now - h.start < 60 * 60 * 1000) ? h : { start: now, count: 0 };
  if (w.count >= 30) return false;
  w.count += 1;
  _relayHook.set(webhookId, w);
  _relayRecipient.set(rk, now);
  return true;
}
// assertPublicHttpUrl() resolves the name once and fetch() resolves it again, so
// a DNS answer that changes in between (rebinding) reaches a private address.
// This lookup runs at connect time and refuses any non-public answer.
function _publicOnlyLookup(hostname, options, cb) {
  if (typeof options === 'function') { cb = options; options = {}; }
  require('node:dns').lookup(hostname, { all: true, verbatim: true }, (err, addrs) => {
    if (err) return cb(err);
    if (!addrs || !addrs.length || addrs.some((a) => !_isPublicIp(a.address))) {
      const e = new Error('callback host resolves to a non-public address');
      e.code = 'EPRIVATEADDR';
      return cb(e);
    }
    if (options && options.all) return cb(null, addrs);
    cb(null, addrs[0].address, addrs[0].family);
  });
}
function _postJsonPinned(urlStr, payload, timeoutMs = 10000) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const mod = u.protocol === 'https:' ? require('node:https') : require('node:http');
    const data = Buffer.from(JSON.stringify(payload));
    const r = mod.request(u, {
      method: 'POST', lookup: _publicOnlyLookup, timeout: timeoutMs,   // redirects are never followed
      headers: { 'Content-Type': 'application/json', 'Content-Length': data.length },
    }, (res) => { res.resume(); res.on('end', () => resolve(res.statusCode)); });
    r.on('timeout', () => r.destroy(new Error('callback timeout')));
    r.on('error', reject);
    r.end(data);
  });
}

// POST /webhook/:webhookId — PUBLIC execution endpoint
app.post('/webhook/:webhookId', _webhookLimiter, async (req, res) => {
  const { webhookId } = req.params;
  try {
    const automation = await getAutomation(webhookId);
    if (!automation) return res.status(404).json({ error: 'Automation not found' });
    if (!automation.active) return res.json({ message: 'Automation paused' });

    const body = req.body;
    let userMessage = '';
    let aiReply = '';

    if (automation.type === 'whatsapp') {
      // 360dialog / WhatsApp Cloud API format
      const msg = body?.messages?.[0] || body?.entry?.[0]?.changes?.[0]?.value?.messages?.[0];
      userMessage = msg?.text?.body || msg?.interactive?.button_reply?.title || JSON.stringify(body).slice(0, 500);
      const from = msg?.from || body?.messages?.[0]?.from;
      aiReply = await callAI(automation.system_prompt, userMessage);
      if (automation.config?.api_key && from) {
        const apiKey = automation.config.api_key;
        await fetch('https://waba.360dialog.io/v1/messages', {
          method: 'POST',
          headers: { 'D360-API-KEY': apiKey, 'Content-Type': 'application/json' },
          body: JSON.stringify({ to: from, type: 'text', text: { body: aiReply } })
        });
      }
    } else if (automation.type === 'email') {
      // Tally / Typeform / generic form webhook
      const fields = body?.data?.fields || body?.fields || [];
      const emailVal = fields.find(f => f.type === 'EMAIL' || (f.label||'').toLowerCase().includes('email'))?.value || body?.email || body?.Email || '';
      const nameVal = fields.find(f => (f.label||'').toLowerCase().includes('name'))?.value || body?.name || body?.Name || 'there';
      const msgVal = fields.find(f => ['LONG_TEXT','SHORT_TEXT','TEXTAREA'].includes(f.type) || (f.label||'').toLowerCase().includes('message'))?.value || body?.message || body?.Message || JSON.stringify(body).slice(0,300);
      userMessage = `Name: ${nameVal}\nMessage: ${msgVal}`;
      aiReply = await callAI(automation.system_prompt, userMessage);
      const to = _plainEmailAddress(emailVal);
      if (transporter && to && _emailRelayAllowed(webhookId, to)) {
        await transporter.sendMail({
          from: automation.config?.from_email || SENDER_EMAIL,
          to,
          subject: automation.config?.email_subject || 'Thank you for reaching out!',
          text: aiReply,
          html: _renderReplyHtml(aiReply)
        });
      }
    } else {
      // Generic HTTP: receive any JSON, reply with AI output
      userMessage = body?.message || body?.text || body?.content || body?.query || JSON.stringify(body).slice(0,500);
      aiReply = await callAI(automation.system_prompt, userMessage);
      if (automation.config?.callback_url) {
        try {
          await assertPublicHttpUrl(automation.config.callback_url);
          // Connects through _publicOnlyLookup (checked again at connect time) and
          // never follows a redirect, so neither a rebinding answer nor a 302 to
          // 127.0.0.1 gets past the check above.
          await _postJsonPinned(automation.config.callback_url, { reply: aiReply, original: body });
        } catch(cbErr) { console.error('Callback URL error:', cbErr.message); }
      }
    }

    await incrementCount(webhookId, automation.messages_count, userMessage, aiReply);
    addLog(`Automation fired: ${automation.name} | "${userMessage.slice(0,60)}"`, 'automation', 'success');

    // Email notification to owner
    if (automation.config?.notify_email) {
      sendNotifyEmail(automation.config.notify_email, automation.name, userMessage, aiReply);
    }

    res.json({ success: true, reply: aiReply });
  } catch(e) {
    console.error('Webhook execution error:', e);
    addLog('Automation error: ' + e.message, 'automation', 'error');
    res.status(500).json({ error: 'Automation failed. Please try again.' });
  }
});

// GET /api/chat/:webhookId/info — public: returns automation name for chat page
app.get('/api/chat/:webhookId/info', async (req, res) => {
  try {
    const a = await getAutomation(req.params.webhookId);
    if (!a) return res.status(404).json({ error: 'Not found' });
    res.json({ name: a.name, active: a.active });
  } catch(e) { res.status(500).json({ error: 'Server error' }); }
});

// GET /chat/:webhookId — serve public chat page
app.get('/chat/:webhookId', (req, res) => {
  res.sendFile(path.join(__dirname, 'public', 'chat.html'));
});

// POST /api/test-email — send a real test email and return result
app.post('/api/test-email', auth, async (req, res) => {
  const to = req.body.to || req.user.email;
  const result = { to, brevo_api_key: !!BREVO_API_KEY, smtp: !!transporter, brevo_user: !!BREVO_USER };

  if (BREVO_API_KEY) {
    try {
      const senderEmail = SENDER_EMAIL;
      const r = await fetch('https://api.brevo.com/v3/smtp/email', {
        method: 'POST',
        headers: { 'api-key': BREVO_API_KEY, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          sender: { name: SENDER_NAME, email: SENDER_EMAIL },
          to: [{ email: to }],
          subject: 'Blueprint Studio — Test Email',
          htmlContent: '<p>Test email from Blueprint Studio. If you see this, email notifications work!</p>'
        })
      });
      const body = await r.text();
      if (r.ok) return res.json({ ...result, method: 'brevo_api', success: true });
      return res.json({ ...result, method: 'brevo_api', success: false, error: body });
    } catch(e) {
      return res.json({ ...result, method: 'brevo_api', success: false, error: e.message });
    }
  }

  if (transporter) {
    try {
      await transporter.sendMail({
        from: SENDER_EMAIL,
        to,
        subject: 'Blueprint Studio — Test Email',
        html: '<p>Test email from Blueprint Studio. If you see this, email notifications work!</p>'
      });
      return res.json({ ...result, method: 'smtp', success: true });
    } catch(e) {
      return res.json({ ...result, method: 'smtp', success: false, error: e.message });
    }
  }

  res.json({ ...result, method: 'none', success: false, error: 'No email provider configured' });
});

// GET /api/test — admin only
app.get('/api/test', auth, (req, res) => {
  res.json({
    status: 'ok',
    openai: !!OPENAI_KEY,
    anthropic: !!anthropic,
    email: !!transporter,
    brevo_api: !!BREVO_API_KEY,
    supabase: !!supabase
  });
});

// POST /api/ai/chat — multi-turn conversation
app.post('/api/ai/chat', auth, _aiLimiter, async (req, res) => {
  const { messages } = req.body;
  if (!messages || !messages.length) return res.status(400).json({ error: 'Messages required' });

  try {
    // Try OpenAI first
    if (OPENAI_KEY) {
      const response = await fetch('https://api.openai.com/v1/chat/completions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + OPENAI_KEY },
        body: JSON.stringify({
          model: 'gpt-4o',
          max_tokens: 2000,
          messages: messages
        })
      });
      const data = await response.json();
      if (data.choices && data.choices[0]) {
        const output = data.choices[0].message.content;
        addLog('AI chat response sent', 'ai', 'success');
        return res.json({ output });
      }
    }

    // Try Anthropic Claude
    if (anthropic) {
      const systemMsg = messages.find(m => m.role === 'system');
      const chatMsgs = messages.filter(m => m.role !== 'system');
      const msg = await anthropic.messages.create({
        model: 'claude-sonnet-4-6',
        max_tokens: 2000,
        system: systemMsg ? systemMsg.content : '',
        messages: chatMsgs
      });
      const output = msg.content[0].text;
      addLog('AI chat response sent (Claude)', 'ai', 'success');
      return res.json({ output });
    }

    return res.status(500).json({ error: 'No AI provider configured.' });
  } catch (e) {
    console.error('AI chat error:', e);
    addLog('AI chat failed: ' + e.message, 'ai', 'error');
    res.status(500).json({ error: 'AI chat failed. Please try again.' });
  }
});

// ════════════════════════════════════════
// MAKE.COM INTEGRATION ROUTES
// ════════════════════════════════════════

// Make.com zone allowlist. `zone` comes from the request body and decides which
// host the server calls with the caller's API key, so it is matched against the
// real zones, not parsed: no ports, paths, credentials, IPs or lookalike domains.
const _MAKE_ZONE_RE = /^(eu[12]|us[12])\.make\.(com|celonis\.com)$/;
function _makeHost(zone) {
  const host = String(zone || 'eu1.make.com').replace(/^https:\/\//, '');
  return _MAKE_ZONE_RE.test(host) ? host : null;
}

// POST /api/make/connect — verify API key and return teams
app.post('/api/make/connect', auth, async (req, res) => {
  const { apiKey, zone } = req.body;
  if (!apiKey) return res.status(400).json({ error: 'API key required' });
  const host = _makeHost(zone);
  if (!host) return res.status(400).json({ error: 'Unsupported Make.com zone' });
  const headers = { 'Authorization': `Token ${apiKey}`, 'Content-Type': 'application/json' };
  const safeJson = async (response) => {
    const text = await response.text();
    try { return JSON.parse(text); } catch { return { message: text.slice(0, 200) }; }
  };
  try {
    // Step 1: verify key via /users/me
    const meR = await fetch(`https://${host}/api/v2/users/me`, { headers });
    const meData = await safeJson(meR);
    if (!meR.ok) {
      return res.status(meR.status).json({ error: meData.message || meData.detail || `Make.com returned ${meR.status}. Check your API key and zone.` });
    }

    // Step 2: get organizations
    const orgR = await fetch(`https://${host}/api/v2/organizations`, { headers });
    const orgData = orgR.ok ? await safeJson(orgR) : { organizations: [] };
    const orgs = orgData.organizations || [];

    // Step 3: collect teams from each org
    let teams = [];
    for (const org of orgs) {
      const tR = await fetch(`https://${host}/api/v2/teams?organizationId=${encodeURIComponent(org.id)}`, { headers });
      if (tR.ok) {
        const tData = await safeJson(tR);
        teams = teams.concat(tData.teams || []);
      }
    }

    // Fallback: treat orgs as teams if none found
    if (!teams.length) {
      teams = orgs.map(o => ({ id: o.id, name: o.name }));
    }

    // Last resort: create a default team entry from user info
    if (!teams.length) {
      teams = [{ id: meData.organizationId || meData.id || 1, name: meData.name || 'My Team' }];
    }

    addLog('Make.com account connected', 'make', 'success');
    res.json({ teams, user: meData });
  } catch (e) {
    console.error('[Make] connect failed:', e.message);
    res.status(500).json({ error: 'Cannot reach Make.com.', id: _errId(e) });
  }
});

// POST /api/make/create — create scenario from a blueprint file
app.post('/api/make/create', auth, async (req, res) => {
  const { apiKey, zone, teamId, blueprintFile, scenarioName } = req.body;
  if (!apiKey || !teamId || !blueprintFile) return res.status(400).json({ error: 'apiKey, teamId and blueprintFile required' });

  const host = _makeHost(zone);
  if (!host) return res.status(400).json({ error: 'Unsupported Make.com zone' });
  const fs = require('fs');
  const BLUEPRINTS_DIR = path.join(__dirname, 'public', 'blueprints');
  const safeName = path.basename(blueprintFile).replace(/[^a-zA-Z0-9._-]/g, '');
  const bpPath = path.join(BLUEPRINTS_DIR, safeName);
  if (!bpPath.startsWith(BLUEPRINTS_DIR + path.sep) && bpPath !== BLUEPRINTS_DIR) {
    return res.status(400).json({ error: 'Invalid blueprint path' });
  }

  let blueprint;
  try {
    blueprint = JSON.parse(fs.readFileSync(bpPath, 'utf8'));
  } catch (e) {
    return res.status(404).json({ error: 'Blueprint file not found' });
  }

  if (scenarioName) blueprint.name = scenarioName;

  try {
    const body = {
      blueprint,
      teamId: parseInt(teamId),
      organizationId: parseInt(teamId),
      scheduling: { type: 'INDEFINITELY', interval: 900 }
    };
    const r = await fetch(`https://${host}/api/v2/scenarios`, {
      method: 'POST',
      headers: { 'Authorization': `Token ${apiKey}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const text = await r.text();
    let data;
    try { data = JSON.parse(text); } catch { data = { message: text.slice(0, 300) }; }
    console.log('Make.com create response:', r.status, JSON.stringify(data).slice(0, 500));
    if (!r.ok) return res.status(r.status).json({ error: data.message || data.detail || `Make.com ${r.status}: ${text.slice(0,200)}` });
    const scenarioId = data.scenario?.id || data.id;
    addLog(`Make.com scenario created: ${blueprint.name} (ID: ${scenarioId})`, 'make', 'success');
    res.json({ success: true, scenarioId, scenarioName: blueprint.name, editUrl: `https://${host}/scenarios/${scenarioId}/edit` });
  } catch (e) {
    addLog('Make.com create failed: ' + e.message, 'make', 'error');
    res.status(500).json({ error: 'Failed to create scenario.', id: _errId(e) });
  }
});

// ════════════════════════════════════════
// EMAIL ROUTES
// ════════════════════════════════════════

// POST /api/email/send
app.post('/api/email/send', auth, _emailLimiter, async (req, res) => {
  const { to, subject, body, fromName } = req.body;
  if (!to || !subject || !body) return res.status(400).json({ error: 'To, subject and body are required' });
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(to)) return res.status(400).json({ error: 'Invalid recipient email' });

  const htmlBody = _he(body).replace(/\n/g, '<br>');
  try {
    if (BREVO_API_KEY) {
      const r = await fetch('https://api.brevo.com/v3/smtp/email', {
        method: 'POST',
        headers: { 'api-key': BREVO_API_KEY, 'Content-Type': 'application/json' },
        body: JSON.stringify({ sender: { name: fromName || SENDER_NAME, email: SENDER_EMAIL },
          to: [{ email: to }], subject, htmlContent: htmlBody })
      });
      if (r.ok) { addLog(`Email sent to ${to}: ${subject}`, 'email', 'success'); return res.json({ success: true }); }
    }
    if (transporter) {
      await transporter.sendMail({ from: `"${fromName || SENDER_NAME}" <${SENDER_EMAIL}>`,
        to, subject, text: body, html: htmlBody });
      addLog(`Email sent to ${to}: ${subject}`, 'email', 'success');
      return res.json({ success: true });
    }
    addLog(`Email not sent — no provider configured`, 'email', 'error');
    return res.status(503).json({ error: 'Email provider not configured' });
  } catch (e) {
    console.error('Email error:', e);
    res.status(500).json({ error: 'Failed to send email' });
  }
});

// ════════════════════════════════════════
// WEBHOOK ROUTES
// ════════════════════════════════════════

const webhooks = [];

// GET /api/webhooks
app.get('/api/webhooks', auth, (req, res) => {
  res.json(webhooks);
});

// POST /api/webhooks/create
app.post('/api/webhooks/create', auth, (req, res) => {
  const { name } = req.body;
  const id = crypto.randomBytes(8).toString('hex');
  const proto = (process.env.NODE_ENV === 'production' || process.env.RENDER) ? 'https' : req.protocol;
  const url = `${proto}://${req.get('host')}/webhook/${id}`;
  const webhook = { id, name: name || 'Webhook', url, hits: 0, lastHit: null, createdAt: new Date().toISOString() };
  webhooks.push(webhook);
  addLog(`Webhook created: ${name}`, 'webhook', 'success');
  res.json(webhook);
});

// GET /webhook/:id — friendly info page (POST is handled by automation engine above)
app.get('/webhook/:id', (req, res) => {
  res.json({ info: 'This is a Blueprint Studio automation webhook. Send a POST request with {"message":"your text"} to trigger it.', id: req.params.id });
});

// ════════════════════════════════════════
// LOGS ROUTES
// ════════════════════════════════════════

// GET /api/logs
app.get('/api/logs', auth, (req, res) => {
  res.json(logs.slice(0, 100));
});



// ── LICENSE KEY HELPERS ──────────────────────────────────────────────────────
// Forex keys: FORX-XXXX-XXXX-XXXX — HMAC-SHA256 over a random body.
// The retired crypto product's APEX- keys are no longer minted or verified:
// the bot they unlocked does not exist, so accepting one would authorise
// access to nothing.
const _KEY_CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'; // 32 chars, no 0/O/1/I
// Pre-BOT_EMAIL_SECRET keys were signed with this constant. It is published in
// this repository, so anyone reading the source can forge a signature with it —
// which is why it is NOT usable for signing and startup refuses it in
// production (see _requireProductionSecrets). It survives only so that a key
// issued back then can still be RECOGNISED in development; the licences row,
// not the signature, is what actually authorises anything.
const _LEGACY_LIC_SALT = 'apex-forex-2025-v1';

function _licSecrets(product = 'apex-forex') {
  const env = process.env.BOT_EMAIL_SECRET;
  return env ? [`${env}-${product}`] : [_LEGACY_LIC_SALT];
}

function _hmacMac4(data, secret) {
  const mac = crypto.createHmac('sha256', secret).update(data).digest();
  return [0, 1, 2, 3].map(i => _KEY_CHARS[mac[i] % 32]).join('');
}

// How much of a licence key is actually unguessable.
//
// The old key carried EIGHT characters of randomness. It looked like 64 bits
// because it started from crypto.randomBytes(8), but `b % 32` keeps only five
// bits of each byte and discards the other three — so the real figure was
// 8 x 5 = 40 BITS. About a trillion keys: too few to rely on, and the sort of
// number that looks fine until someone counts it.
//
// New keys carry 26 characters, which is 130 bits. The alphabet has exactly
// 32 symbols and a byte has 256 values, so `% 32` divides evenly and every
// symbol stays equally likely — a modulo that does not divide evenly is how a
// "random" identifier quietly develops a bias.
//
// The trailing four characters are a checksum, not entropy, and are not
// counted above. They exist so a mistyped key fails immediately rather than
// after a database round trip.
const _KEY_RANDOM_CHARS = 26;          // 26 x 5 = 130 bits
const _KEY_MAC_CHARS = 4;

function _randomKeyChars(n) {
  // One byte per symbol, straight from the OS CSPRNG. Never Math.random,
  // never a timestamp, never a counter: all three are predictable to anyone
  // who knows roughly when a key was issued.
  return Array.from(crypto.randomBytes(n)).map(b => _KEY_CHARS[b % 32]).join('');
}

function _groups(str, size) {
  const out = [];
  for (let i = 0; i < str.length; i += size) out.push(str.slice(i, i + size));
  return out;
}

function _generateKey(prefix, product) {
  const secret = _licSecrets(product)[0];
  const rnd = _randomKeyChars(_KEY_RANDOM_CHARS);
  const full = rnd + _hmacMac4(rnd, secret);
  return `${prefix}-${_groups(full, 5).join('-')}`;
}

function generateForexKey()   { return _generateKey('FORX', 'apex-forex'); }

// Constant-time string comparison. `===` on a MAC returns as soon as two
// characters differ, which leaks how much of a guess was correct.
function _macEqual(a, b) {
  const ba = Buffer.from(String(a), 'utf8');
  const bb = Buffer.from(String(b), 'utf8');
  if (ba.length !== bb.length) return false;
  return crypto.timingSafeEqual(ba, bb);
}

// Returns { valid, product, legacy } — product is 'apex-forex' | null.
//
// Both key lengths are accepted so that keys already issued keep working;
// `legacy` says which one was presented, so a caller can tell the holder to
// re-issue. Everything minted from here on is the long form.
function verifyLicenseKeyHmac(key) {
  if (!key) return { valid: false, product: null, legacy: false };
  const k = String(key).toUpperCase().trim();
  const prefixMap = { FORX: 'apex-forex' };
  for (const [prefix, product] of Object.entries(prefixMap)) {
    if (!k.startsWith(prefix + '-')) continue;
    const body = k.slice(prefix.length + 1).split('-').join('');
    if (!/^[A-Z2-9]+$/.test(body)) continue;

    const expected = _KEY_RANDOM_CHARS + _KEY_MAC_CHARS;   // 30, current
    const legacyLen = 8 + _KEY_MAC_CHARS;                  // 12, pre-2026
    if (body.length !== expected && body.length !== legacyLen) continue;

    const data = body.slice(0, body.length - _KEY_MAC_CHARS);
    const given = body.slice(-_KEY_MAC_CHARS);
    if (_licSecrets(product).some(sec => _macEqual(_hmacMac4(data, sec), given))) {
      return { valid: true, product, legacy: body.length === legacyLen };
    }
  }
  return { valid: false, product: null, legacy: false };
}

app.post('/api/lead', _authLimiter, async (req, res) => {
  const email = String((req.body && req.body.email) || '').toLowerCase().trim().slice(0, 200);
  const ref = String((req.body && req.body.ref) || '').toLowerCase().trim().slice(0, 40);
  const source = String((req.body && req.body.source) || 'free').trim().slice(0, 40);
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    return res.status(400).json({ ok: false, error: 'Please enter a valid email.' });
  }
  try {
    if (supabase) {
      await supabase.from('leads').insert([{ email, ref: ref || null, source }]);
    }
  } catch (e) { /* leads table optional — never block the visitor */ }
  console.log(`[LEAD] ${email}${ref ? ' (ref ' + ref + ')' : ''} via ${source}`);
  res.json({ ok: true });
});

async function _notifyAdminAlert(text, subject = `${BRAND} — alert`) {
  const hook = process.env.MAKE_ALERT_WEBHOOK;
  if (hook) {
    try {
      const r = await fetch(hook, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ subject, text, site: BRAND, at: new Date().toISOString() }),
        signal: AbortSignal.timeout(10000)
      });
      if (r.ok) return;
      addLog(`Admin alert: Make webhook rejected (HTTP ${r.status}) — trying next channel`, 'system', 'warn');
    } catch (e) { addLog(`Admin alert: Make webhook error: ${e.message} — trying next channel`, 'system', 'warn'); }
  }

  // No hardcoded operator identity. These used to fall back to one person's
  // Telegram id and personal email address, which meant an unconfigured
  // deployment silently delivered another operator's payment and licence
  // alerts to them — and made ADMIN_CHAT_ID look optional when it is not.
  const botToken = process.env.AFFILIATE_BOT_TOKEN;
  const adminChatId = process.env.ADMIN_CHAT_ID;
  if (botToken && adminChatId) {
    try {
      const r = await fetch(`https://api.telegram.org/bot${botToken}/sendMessage`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chat_id: adminChatId, text }),
        signal: AbortSignal.timeout(10000)
      });
      if (r.ok) return;
      addLog(`Admin alert: Telegram rejected (HTTP ${r.status}) — trying email`, 'system', 'warn');
    } catch (e) { addLog(`Admin alert: Telegram error: ${e.message} — trying email`, 'system', 'warn'); }
  }

  const adminEmail = process.env.ADMIN_EMAIL;
  if (!adminEmail) {
    // Loud, because an alert nobody receives is worse than no alert system:
    // the operator believes they are being told about failed fulfilments.
    addLog('Admin alert UNDELIVERABLE — no ADMIN_CHAT_ID and no ADMIN_EMAIL configured. ' +
           `Alert text: ${text.slice(0, 200)}`, 'system', 'error');
    return;
  }
  try {
    const res = await _sendEmail({
      to: adminEmail, subject, fromName: BRAND,
      html: `<pre style="font:14px/1.6 -apple-system,Segoe UI,sans-serif;white-space:pre-wrap">${_he(text)}</pre>`
    });
    if (!res.ok) addLog(`Admin alert undeliverable on every channel: ${res.error}`, 'system', 'error');
  } catch (e) { addLog(`Admin alert email error: ${e.message}`, 'system', 'error'); }
}

app.get('/api/owner-license', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  if (!supabase) return res.status(500).json({ error: 'Supabase not configured' });
  const product = 'apex-forex';
  const key = generateForexKey();
  let dbStatus = 'skipped';
  try {
    const { error: dbErr } = await supabase.from('licenses').insert([{ key, email: 'owner@aicashsystem.space', name: 'Owner', active: true, product }]);
    dbStatus = dbErr ? `warn: ${dbErr.message}` : 'inserted ok';
  } catch (e) {
    dbStatus = `warn: ${e.message}`;
  }
  // Key is HMAC-signed — valid without Supabase. Return it regardless of DB status.
  res.json({ key, product, message: `Add this as LICENSE_KEY for your ${product} bot`, supabase: dbStatus });
});

// POST /api/admin/grant-license?secret=... — { email, name?, product: 'apex-forex' }
// Manually grants full, non-expiring access to anyone the owner chooses — no
// checkout involved. Mints a real license key per product (same format/
// verification path as a paid one) and sends the exact same activation email
// a paying customer gets, so the recipient's experience (license + the
// "Open your bot on Telegram" button) is identical either way.
app.post('/api/admin/grant-license', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  if (!supabase) return res.status(500).json({ error: 'Supabase not configured' });
  const email = String(req.body?.email || '').trim().slice(0, 200);
  const name = String(req.body?.name || 'there').trim().slice(0, 100) || 'there';
  const want = String(req.body?.product || '').toLowerCase();
  // FOREX ONLY. This defaulted an unrecognised `product` to the crypto bot, so
  // a typo minted an APEX- key and emailed a link to a bot that is gone.
  // Unknown product is a refusal now, not a fallback.
  if (want && want !== 'apex-forex') {
    return res.status(400).json({ error: "Unknown product — only 'apex-forex' is sold." });
  }
  const products = ['apex-forex'];
  if (!email) return res.status(400).json({ error: 'email is required' });

  const results = [];
  for (const product of products) {
    const key = generateForexKey();
    const { error } = await supabase.from('licenses').insert([{
      key, email, name, active: true, activated_at: null, product, trial: false
    }]);
    if (error) {
      addLog(`Grant-license DB error (${product}) for ${_maskEmail(email)}: ${error.message}`, 'license', 'error');
      results.push({ product, error: error.message });
      continue;
    }
    const html = _buildForexEmailHtml(_he(name), _he(email), key);
    const subject = `${BRAND} — your licence key and access link`;
    const sent = await _sendEmail({ to: email, subject, html, fromName: BRAND });
    const botHandle = 'FOREX_APEX_BOT';
    addLog(`Granted ${product} license: ${_maskLicence(key)} for ${_maskEmail(email)}${sent.ok ? '' : ' (email FAILED to send)'}`, 'license', sent.ok ? 'success' : 'warn');
    results.push({ product, key, emailSent: sent.ok, telegramLink: `https://t.me/${botHandle}?start=${key}` });
  }
  res.json({ email, results });
});

// Why the licence store could not be read. A missing TABLE and a missing
// NETWORK are both "cannot read", but they need opposite responses: one is a
// deployment pointed at the wrong (or unmigrated) database and will never fix
// itself, the other clears on its own. Reporting both as "temporarily
// unavailable" sends the operator hunting a connectivity fault that does not
// exist — verified by booting this server against a real Supabase project with
// no `licenses` table: it answered "try again in a few minutes", forever.
function _licenceStoreFault(err) {
  const code = String(err?.code || '');
  const msg = String(err?.message || err || '');
  const schema = code === '42P01' || code === 'PGRST205'
    || /does not exist|schema cache|relation .* does not exist/i.test(msg);
  return schema ? 'SCHEMA' : 'UNREACHABLE';
}

function _licenceStoreDenial(res, err, where) {
  const fault = _licenceStoreFault(err);
  const detail = String(err?.message || err || '').slice(0, 200);
  if (fault === 'SCHEMA') {
    addLog(`verify-license: licence store MISCONFIGURED at ${where} — ${detail}`,
           'license', 'error');
    _notifyAdminAlert(
      `🚨 The licence table cannot be read, and this will NOT clear on its own.\n\n` +
      `Where: ${where}\nError: ${detail}\n\n` +
      `SUPABASE_URL is pointing at a database with no \`licenses\` table — the ` +
      `wrong project, or one that was never migrated. Every activation is being ` +
      `refused until it is fixed.`,
      'Apex — licence store misconfigured');
  } else {
    addLog(`verify-license: licence store unreachable at ${where} — ${detail}`,
           'license', 'error');
  }
  return res.status(503).json({
    valid: false,
    message: fault === 'SCHEMA'
      ? 'Licence checks are unavailable — our team has been alerted. Please contact support.'
      : 'Licence service temporarily unavailable — please try again in a few minutes.',
  });
}

// POST /api/verify-license — called by the bot on every startup
// Body: { key, product? }  — product is 'apex-bot' | 'apex-forex'
// Primary: HMAC signature check (no DB). Fallback: Supabase for legacy keys.
app.post('/api/verify-license', _licenseLimiter, async (req, res) => {
  const { key, product: claimedProduct } = req.body || {};
  if (!key) return res.json({ valid: false, message: 'No license key provided' });

  // 1. Signature, then the ONLY authority on whether it was paid for.
  //
  // A valid HMAC proves this server minted the key. It does NOT prove the key
  // was paid for, is still paid for, or was not refunded — a refunded
  // customer, an expired trial and an abandoned checkout all keep a
  // permanently valid signature. Only the licences row knows, and the payment
  // webhook is the only thing that writes active:true to it.
  //
  // So ALL of these must hold: signature valid, row exists, product matches,
  // active, not refunded, not expired. Anything missing is a denial, and an
  // unreadable store is a denial too.
  const hmacResult = verifyLicenseKeyHmac(key);
  if (hmacResult.valid) {
    if (claimedProduct && hmacResult.product && claimedProduct !== hmacResult.product) {
      return res.json({ valid: false, message: `This key unlocks ${hmacResult.product}, not this workspace. Open ${ACCESS_URL} to get access to this one.` });
    }
    // No database configured at all is not the same as a database that cannot
    // be read: it is a deployment that never records payments, so there is
    // nothing to consult and nothing to grant. Refuse rather than invent an
    // entitlement.
    if (!supabase) {
      addLog('verify-license: no licence store configured — DENYING', 'license', 'error');
      return res.status(503).json({ valid: false, message: 'Licence service is not configured — please contact support.' });
    }
    let row, rowErr;
    try {
      ({ data: row, error: rowErr } = await supabase.from('licenses')
        .select('active,refunded,trial,expires_at,product').eq('key', key).maybeSingle());
    } catch (e) {
      rowErr = e;
    }
    // supabase-js reports a network/permission failure in `error` and does NOT
    // always throw, so checking only the thrown case left the endpoint
    // fail-open for the most common outage shape. Verified by booting this
    // server against an unreachable SUPABASE_URL. maybeSingle() reports no
    // error for zero rows, so any error here is a real failure to read.
    // 503 rather than {valid:false}: the bot reads any 5xx as "cannot check
    // right now", where a false would tell a paying customer their licence is
    // bad. _licenceStoreDenial also tells the OPERATOR which kind of fault it
    // is, because a missing table and a missing network need opposite fixes.
    if (rowErr) return _licenceStoreDenial(res, rowErr, 'signed lookup');
    if (!row) {
      // NO ROW = NOT SOLD. This used to fall through to allow, as a
      // "legacy/manual key". Combined with the auto-upsert that used to sit
      // below, a signature alone both granted access AND wrote itself an
      // active licence — verification minting its own entitlement.
      // This is the ONE denial that might be a real customer rather than an
      // attacker: every path that mints a key also writes its row, so a signed
      // key with no row is either forged or predates the licences table. The
      // operator cannot tell those apart from a log line nobody reads, and the
      // customer's version of this event is "the bot stopped working", so it
      // is surfaced rather than merely recorded.
      addLog(`verify-license: signed key with no licence row — DENYING (${String(key).slice(0, 9)}…)`, 'license', 'warn');
      _notifyAdminAlert(
        `⚠️ A correctly-signed licence key was refused because it has no row in ` +
        `the licences table.\n\nKey: ${String(key).slice(0, 9)}…\n\n` +
        `Every path that issues a key also writes its row, so this is either a ` +
        `forged signature (ignore it) or a key issued before that table existed ` +
        `(a real customer, now locked out — add their row).`
      );
      return res.json({ valid: false, message: 'This licence is not registered. If you have just paid, wait a minute and tap the link in your email.' });
    }
    if (row.refunded === true) {
      return res.json({ valid: false, message: `This licence was refunded, so access is closed. Open ${ACCESS_URL} to start again.` });
    }
    if (row.active !== true) {
      return res.json({ valid: false, message: 'Payment not completed yet. If you just paid, wait a minute and tap the link in your email.' });
    }
    if (row.expires_at && new Date(row.expires_at).getTime() <= Date.now()) {
      supabase.from('licenses').update({ active: false }).eq('key', key)
        .then(() => {}).catch(() => {});
      return res.json({ valid: false, message: row.trial === true
        ? `Your trial has ended. Open ${ACCESS_URL} to keep your account running.`
        : `This licence has expired. Open ${ACCESS_URL} to renew it.` });
    }
    if (claimedProduct && row.product && claimedProduct !== row.product) {
      return res.json({ valid: false, message: `Wrong license type. This key is for ${row.product}.` });
    }
    // Deliberately NO upsert here. Verification must not create or reactivate
    // an entitlement; the payment webhook is the only writer of active:true.
    return res.json({ valid: true, message: 'License valid', product: hmacResult.product });
  }

  // 2. Supabase fallback — for legacy keys or manual inserts.
  //
  // First: a key that does not even have this product's shape cannot be a
  // legacy key of ours, so it is definitively invalid and no database is
  // needed to say so. Without this short-circuit an outage turned every
  // typo — and every APEX- key from the retired crypto product — into "try
  // again in a few minutes", which is both unhelpful and untrue.
  //
  // A key that DOES have the shape but fails the signature check may still be
  // a legacy key issued before BOT_EMAIL_SECRET existed; only the database
  // knows. That case genuinely cannot be answered while the store is down, so
  // it gets the 503 below rather than a false "invalid".
  if (!/^FORX-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$/.test(String(key).toUpperCase())) {
    return res.json({ valid: false, message: `That licence key was not recognised. Open ${ACCESS_URL} to get one.` });
  }
  if (!supabase) {
    addLog('verify-license: no licence store configured — DENYING legacy lookup', 'license', 'error');
    return res.status(503).json({ valid: false, message: 'Licence service is not configured — please contact support.' });
  }
  let lrow, lerr;
  try {
    // maybeSingle(), not single(): single() reports "no rows" as an error, so
    // a genuine read failure and an ordinary miss arrived down the same path
    // and had to be told apart by an error code. maybeSingle() gives null for
    // a miss and an error only for a real failure.
    ({ data: lrow, error: lerr } = await supabase.from('licenses')
      .select('active,product,refunded,expires_at,trial').eq('key', key).maybeSingle());
  } catch (e) {
    // The old code swallowed this with `catch (_) {}` and fell through to
    // "Invalid license key" — the safe direction, but it told a paying
    // customer their key was bad and logged nothing for the operator.
    lerr = e;
  }
  if (lerr) return _licenceStoreDenial(res, lerr, 'legacy lookup');
  if (lrow) {
    // The legacy path answers the SAME questions as the signed path. Checking
    // only `active` here would have let a refunded or expired legacy key
    // through on a route that skips the signature entirely.
    if (lrow.refunded === true) {
      return res.json({ valid: false, message: `This licence was refunded, so access is closed. Open ${ACCESS_URL} to start again.` });
    }
    if (lrow.active !== true) {
      return res.json({ valid: false, message: 'Payment not completed yet. If you just paid, wait a minute and tap the link in your email.' });
    }
    if (lrow.expires_at && new Date(lrow.expires_at).getTime() <= Date.now()) {
      supabase.from('licenses').update({ active: false }).eq('key', key)
        .then(() => {}).catch(() => {});
      return res.json({ valid: false, message: lrow.trial === true
        ? `Your trial has ended. Open ${ACCESS_URL} to keep your account running.`
        : `This licence has expired. Open ${ACCESS_URL} to renew it.` });
    }
    if (claimedProduct && lrow.product && claimedProduct !== lrow.product) {
      return res.json({ valid: false, message: `Wrong license type. This key is for ${lrow.product}.` });
    }
    return res.json({ valid: true, message: 'License valid (legacy)', product: lrow.product });
  }

  return res.json({ valid: false, message: `That licence key was not recognised. Open ${ACCESS_URL} to get one.` });
});

// POST /api/admin/trial/issue?secret=... — { email, product, days? } -> { key, telegramLink, expiresAt }
// Issues a free-trial license: same key format/verification path as a paid one,
// but flagged trial:true with an expires_at that /api/verify-license enforces.
app.post('/api/admin/trial/issue', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  if (!supabase) return res.status(500).json({ error: 'Supabase not configured' });
  const email = String(req.body?.email || '').trim().slice(0, 200);
  const product = 'apex-forex';
  const days = Math.min(Math.max(parseInt(req.body?.days, 10) || 5, 1), 30);
  const key = generateForexKey();
  const expiresAt = new Date(Date.now() + days * 24 * 60 * 60 * 1000).toISOString();
  const { error } = await supabase.from('licenses').insert([{
    key, email, active: true, activated_at: null, product, trial: true, expires_at: expiresAt
  }]);
  if (error) return res.status(500).json({ error: 'Request failed.', id: _errId(error) });
  const botHandle = 'FOREX_APEX_BOT';
  addLog(`Trial issued: ${_maskLicence(key)} (${product}, ${days}d) for ${_maskEmail(email) || 'no email'}`, 'license', 'success');
  res.json({ key, product, expiresAt, telegramLink: `https://t.me/${botHandle}?start=${key}` });
});

// POST /api/admin/trial/finish?secret=... — cuts off every still-active trial license at once.
// The bot's next /api/verify-license check (on startup/restart) will then reject them with
// the "trial ended, open the platform to keep your account running" message.
app.post('/api/admin/trial/finish', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  if (!supabase) return res.status(500).json({ error: 'Supabase not configured' });
  const { data: rows } = await supabase.from('licenses')
    .select('key,email,product').eq('trial', true).eq('active', true);
  if (rows?.length) {
    const keys = rows.map(r => r.key);
    await supabase.from('licenses').update({ active: false }).in('key', keys);
  }
  addLog(`Trial /finish: cut off ${rows?.length || 0} active trial(s)`, 'license', 'success');
  res.json({ cutOff: rows?.length || 0, licenses: rows || [] });
});

// ── STRIPE CHECKOUT ─────────────────────────────────────────────────────────
// We are the merchant of record here (unlike D24) — Stripe just processes the
// card. Below the Romanian VAT-exemption threshold this needs no special tax
// handling; see the PFA discussion elsewhere for when that changes.
// Stripe is the primary/default processor now — ApexTradingSuite (acct_1TSAWQGpBbs5xtI5),
// business profile corrected to match what's actually sold, live and charges_enabled.
// Price IDs default to the ones created on that account; override via env if recreated.
// FOREX ONLY. The 'apex-crypto' SKU is removed, not disabled: the bot it
// delivered no longer exists, so a completed checkout would take money for
// something that cannot be shipped.
const STRIPE_PRICE_IDS = {
  'apex-forex': process.env.STRIPE_PRICE_FOREX || 'price_1Tge4PGpBbs5xtI5jAjgndKZ'
};
// Matches the one_time_price unit_amount on each Stripe Price above — used to
// price the order without an extra API round-trip.
const STRIPE_PRODUCT_AMOUNTS_CENTS = { 'apex-forex': 49700 };

// POST /api/checkout/create-session — { product: 'apex-forex', ref? } -> { url }
app.post('/api/checkout/create-session', _authLimiter, async (req, res) => {
  const product = String(req.body?.product || '');
  const ref = String(req.body?.ref || '').toLowerCase().trim().slice(0, 40);
  const origin = _safeOrigin(req);

  if (stripe) {
    const priceId = STRIPE_PRICE_IDS[product];
    if (!priceId) return res.status(400).json({ error: 'Unknown or unavailable product' });
    try {
      const sessionParams = {
        mode: 'payment',
        line_items: [{ price: priceId, quantity: 1 }],
        success_url: `${origin}/thank-you?product=${encodeURIComponent(product)}&session_id={CHECKOUT_SESSION_ID}`,
        cancel_url: `${origin}/${product === 'apex-forex' ? 'forex' : ''}`,
        customer_creation: 'always'
      };

      // `ref` is kept as plain provenance — where the buyer came from — and is
      // no longer an attribution key: there is no affiliate program to pay.
      sessionParams.metadata = { product, ref };

      const session = await stripe.checkout.sessions.create(sessionParams);
      return res.json({ url: session.url });
    } catch (e) {
      addLog(`[Stripe] Checkout session error: ${e.message}`, 'payment', 'error');
      return res.status(500).json({ error: 'Could not start checkout. Please try again.' });
    }
  }

  return res.status(500).json({ error: 'Payments are not configured' });
});

// GET /api/order-status?session_id=cs_...|order_id=... -> { ready, licenseKey? }
// Polled by thank-you.html. Only returns data for a piRef the caller can already
// prove (a Stripe session_id or D24 order_id from their own redirect) — not a
// general lookup surface.
app.get('/api/order-status', _codeLimiter, async (req, res) => {
  const sessionId = String(req.query?.session_id || '');
  const orderId = String(req.query?.order_id || '');
  if (!sessionId && !orderId) return res.status(400).json({ ready: false, error: 'Missing session_id or order_id' });
  if (!supabase) return res.json({ ready: false });

  try {
    let piRef;
    if (sessionId) {
      if (!stripe) return res.json({ ready: false });
      const session = await stripe.checkout.sessions.retrieve(sessionId);
      if (!session.payment_intent) return res.json({ ready: false });
      piRef = `stripe_${session.payment_intent}`;
    } else {
      piRef = `d24_${orderId}`;
    }

    const { data } = await supabase.from('licenses').select('key,active').eq('payment_intent_id', piRef).maybeSingle();
    if (data?.key && data.active) return res.json({ ready: true, licenseKey: data.key });
    return res.json({ ready: false });
  } catch (e) {
    addLog(`[order-status] ${e.message}`, 'payment', 'error');
    return res.json({ ready: false });
  }
});

// Shared fulfillment: licence generation and the licence email. `provider` only
// controls the log/alert prefix, so a second processor can reuse this without a
// second copy of the fulfillment logic.
async function _fulfillOrder({ provider, piRef, product, email, buyerName, amountCents, ref,
                                reservedLicenseKey = null }) {
  // Money has already changed hands here, so an unknown product must not be
  // silently fulfilled as the retired crypto bot — that delivers a key for
  // something that does not exist. Refuse loudly and alert the operator.
  if (product !== 'apex-forex') {
    addLog(`[${provider}] REFUSED fulfilment for unknown product ${product} — ref ${piRef}`, 'payment', 'error');
    _notifyAdminAlert(
      `⚠️ A payment (${provider}) arrived for product "${product}", which is no ` +
      `longer sold. NOTHING was delivered and no key was minted.\n\n` +
      `Email: ${email}\nRef: ${piRef}\n\nRefund or handle manually.`
    );
    return;
  }
  let licenseKey = reservedLicenseKey;
  if (!licenseKey && supabase) {
    const { data: existing } = await supabase.from('licenses').select('key').eq('payment_intent_id', piRef).maybeSingle();
    if (existing?.key) licenseKey = existing.key;
  }
  const isNew = Boolean(reservedLicenseKey || !licenseKey);
  if (!licenseKey) licenseKey = generateForexKey();

  if (supabase) {
    const { error } = await supabase.from('licenses').upsert([{
      key: licenseKey, active: true, activated_at: new Date().toISOString(),
      email: email || '', name: buyerName || 'there', product, payment_intent_id: piRef
    }], { onConflict: 'key' });
    if (error) addLog(`[${provider}] License DB error: ${error.message}`, 'license', 'error');
  }
  addLog(`[${provider}] License activated: ${_maskLicence(licenseKey)} for ${_maskEmail(email)} (${product})`, 'license', 'success');

  if (isNew && email) {
    const html = _buildForexEmailHtml(_he(buyerName || 'there'), _he(email), licenseKey);
    const subject = `${BRAND} — your licence key and access link`;
    const result = await _sendEmail({ to: email, subject, html, fromName: BRAND });
    if (!result.ok) {
      addLog(`[${provider}] Email NOT sent for ${_maskEmail(email)} — ${result.error}`, 'email', 'error');
      _notifyAdminAlert(
        `⚠️ Customer paid (${provider}) but the license email FAILED to send.\n\n` +
        `Product: Forex\nEmail: ${email}\nRef: ${piRef}\n` +
        `License: ${_maskLicence(licenseKey)} (${_maskEmail(email)})\n` +
        `Error: ${result.error}\n\n` +
        `The full key is in the licenses table for this email. It is deliberately ` +
        `not repeated here: an inbox is not a credential store, and this message ` +
        `exists because delivery already failed once.`
      );
    } else addLog(`[${provider}] Forex email sent to ${email}`, 'email', 'success');
  }
  if (isNew) addLog(`[${provider}] Forex Bot sold: ${_maskEmail(email)} — key: ${_maskLicence(licenseKey)}`, 'payment', 'success');
}
const _fulfillStripeOrder = (args) => _fulfillOrder({ provider: 'Stripe', ...args });

// A Stripe retry must not mint or email another licence.  The local cache is
// only a fast path; when Supabase is configured the unique payment_intent_id
// index on licenses is the durable claim record. The payment is fully verified
// before the claim is atomically marked active, so a retry cannot re-run
// fulfilment even if the process stops during email delivery.
const _stripeClaims = new Map();
const _STRIPE_CLAIM_CACHE_LIMIT = 10000;

function _rememberStripeClaim(key, value) {
  _stripeClaims.set(key, value);
  while (_stripeClaims.size > _STRIPE_CLAIM_CACHE_LIMIT) {
    const oldest = _stripeClaims.keys().next().value;
    _stripeClaims.delete(oldest);
  }
}

async function _activateStripeClaim({ claimKey, piRef, licenseKey }) {
  if (!supabase) {
    _rememberStripeClaim(claimKey, { licenseKey, state: 'in_progress' });
    return { duplicate: false, licenseKey, claimKey };
  }
  const { data: claimed, error } = await supabase.from('licenses')
    .update({ active: true, activated_at: new Date().toISOString() })
    .eq('payment_intent_id', piRef).eq('active', false).select('key');
  if (error) throw error;
  if (!claimed?.length) {
    _rememberStripeClaim(claimKey, { licenseKey, state: 'completed' });
    return { duplicate: true, licenseKey, claimKey };
  }
  _rememberStripeClaim(claimKey, { licenseKey, state: 'in_progress' });
  return { duplicate: false, licenseKey, claimKey };
}

async function _claimStripeFulfillment({ sessionId, piRef, product, email, buyerName }) {
  const claimKey = `${sessionId}:${piRef}`;
  const cached = _stripeClaims.get(claimKey);
  if (cached) return { duplicate: true, licenseKey: cached.licenseKey, claimKey };

  if (supabase) {
    const { data: existing, error: lookupError } = await supabase
      .from('licenses').select('key,active').eq('payment_intent_id', piRef).maybeSingle();
    if (lookupError) throw lookupError;
    if (existing?.key) {
      if (existing.active !== false) {
        _rememberStripeClaim(claimKey, { licenseKey: existing.key, state: 'completed' });
        return { duplicate: true, licenseKey: existing.key, claimKey };
      }
      return _activateStripeClaim({ claimKey, piRef, licenseKey: existing.key });
    }
  }

  const licenseKey = generateForexKey();
  if (supabase) {
    const { error: insertError } = await supabase.from('licenses').insert([{
      key: licenseKey,
      active: false,
      email: email || '',
      name: buyerName || 'there',
      product,
      payment_intent_id: piRef
    }]);
    if (insertError) {
      // A concurrent webhook may have won the unique payment_intent claim.
      const { data: concurrent, error: retryError } = await supabase
        .from('licenses').select('key,active').eq('payment_intent_id', piRef).maybeSingle();
      if (retryError || !concurrent?.key) throw insertError;
      if (concurrent.active !== false) {
        _rememberStripeClaim(claimKey, { licenseKey: concurrent.key, state: 'completed' });
        return { duplicate: true, licenseKey: concurrent.key, claimKey };
      }
      return _activateStripeClaim({ claimKey, piRef, licenseKey: concurrent.key });
    }
  }
  if (supabase) {
    // The id is persisted with active=false before the atomic claim update.
    return _activateStripeClaim({ claimKey, piRef, licenseKey });
  }
  _rememberStripeClaim(claimKey, { licenseKey, state: 'in_progress' });
  return { duplicate: false, licenseKey, claimKey };
}

function _stripeReject(reason, eventId) {
  addLog(`[Stripe] payment rejected (${reason})${eventId ? ` event=${eventId}` : ''}`, 'payment', 'warn');
  return { accepted: false, reason };
}

async function _processStripeEvent(event, {
  stripeClient = stripe,
  claim = _claimStripeFulfillment,
  fulfill = _fulfillStripeOrder,
} = {}) {
  if (!event || event.type !== 'checkout.session.completed') {
    // Refund/dispute handling remains below in the route; every other event is
    // intentionally ignored without a lookup, claim or fulfilment side effect.
    return { accepted: false, ignored: true };
  }

  const session = event.data?.object || {};
  const eventId = typeof event.id === 'string' ? event.id : '';
  const sessionId = typeof session.id === 'string' ? session.id : '';
  const product = session.metadata?.product || '';
  const expectedAmount = STRIPE_PRODUCT_AMOUNTS_CENTS[product];
  if (!sessionId || product !== 'apex-forex' || expectedAmount !== 49700) {
    return _stripeReject('unknown_product_or_session', eventId);
  }
  if (session.payment_status !== 'paid' || session.status !== 'complete') {
    return _stripeReject('checkout_not_paid', eventId);
  }
  if (session.amount_total !== 49700 || session.currency !== 'usd') {
    return _stripeReject('checkout_amount_or_currency_mismatch', eventId);
  }

  const paymentIntentId = typeof session.payment_intent === 'string'
    ? session.payment_intent.trim() : '';
  if (!paymentIntentId) return _stripeReject('missing_payment_intent', eventId);
  if (!stripeClient?.paymentIntents?.retrieve) {
    throw new Error('Stripe payment-intent retrieval is unavailable');
  }

  let paymentIntent;
  try {
    paymentIntent = await stripeClient.paymentIntents.retrieve(paymentIntentId);
  } catch (_) {
    return _stripeReject('payment_intent_lookup_failed', eventId);
  }
  if (!paymentIntent || paymentIntent.status !== 'succeeded' ||
      paymentIntent.amount !== 49700 ||
      paymentIntent.currency !== 'usd') {
    return _stripeReject('payment_intent_not_succeeded_or_mismatched', eventId);
  }

  const piRef = `stripe_${paymentIntentId}`;
  const claimResult = await claim({
    sessionId,
    piRef,
    product,
    email: session.customer_details?.email || '',
    buyerName: session.customer_details?.name || 'there'
  });
  if (claimResult?.duplicate) {
    addLog(`[Stripe] duplicate payment ignored event=${eventId || 'unknown'}`, 'payment', 'info');
    return { accepted: false, duplicate: true };
  }
  if (!claimResult?.licenseKey) {
    throw new Error('Stripe fulfilment claim did not return a licence key');
  }

  try {
    await fulfill({
      piRef,
      product,
      email: session.customer_details?.email || '',
      buyerName: session.customer_details?.name || 'there',
      amountCents: 49700,
      ref: String(session.metadata?.ref || '').slice(0, 40),
      reservedLicenseKey: claimResult.licenseKey
    });
  } catch (error) {
    // Leave the durable inactive claim in place, but allow a later signed
    // delivery to resume it. The id is still reserved, so a concurrent retry
    // in this process cannot create a second licence.
    if (claimResult.claimKey) _stripeClaims.delete(claimResult.claimKey);
    throw error;
  }
  if (claimResult.claimKey) {
    _rememberStripeClaim(claimResult.claimKey, {
      licenseKey: claimResult.licenseKey,
      state: 'completed'
    });
  }
  return { accepted: true };
}

app.post('/stripe-webhook', express.raw({ type: 'application/json' }), async (req, res) => {
  if (!stripe) return res.status(500).send('Stripe not configured');
  const sig = req.headers['stripe-signature'];
  const whSecret = process.env.STRIPE_WEBHOOK_SECRET;
  if (!whSecret) { console.error('[Stripe] Missing STRIPE_WEBHOOK_SECRET'); return res.status(400).send('Webhook not configured'); }
  let event;
  try {
    event = stripe.webhooks.constructEvent(req.body, sig, whSecret);
  } catch (e) {
    addLog('[Stripe] Webhook signature verification failed', 'payment', 'error');
    return res.status(400).send('Webhook signature verification failed');
  }

  try {
    if (event.type === 'checkout.session.completed') {
      await _processStripeEvent(event);
    } else if (event.type === 'charge.refunded' || event.type === 'charge.dispute.created') {
      const obj = event.data.object;
      const paymentIntentId = obj.payment_intent || '';
      if (paymentIntentId && supabase) {
        const piRef = `stripe_${paymentIntentId}`;
        const { data: revoked } = await supabase.from('licenses')
          .update({ active: false, refunded: true, refunded_at: new Date().toISOString() })
          .eq('payment_intent_id', piRef).select('key,product');
        if (revoked?.length) addLog(`[Stripe] License revoked (${event.type}): ${_maskLicence(revoked[0].key)} (${revoked[0].product})`, 'license', 'warn');
      }
    }
    res.json({ received: true });
  } catch (e) {
    console.error('[Stripe] Webhook processing failed', event?.id ? `event=${event.id}` : '');
    res.status(500).send('Internal error');
  }
});


// Diagnostic route — admin only
app.get('/debug', auth, (req, res) => {
  res.json({ ok: true, env: process.env.NODE_ENV, port: process.env.PORT });
});

// Favicon + OG image (3-candle logo)
const _LOGO_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="#060608"/><rect x="3" y="19" width="5" height="10" rx="2.5" fill="#ff2d4f" opacity=".45"/><rect x="11.5" y="12" width="5" height="17" rx="2.5" fill="#ff2d4f" opacity=".72"/><rect x="20" y="6" width="5" height="23" rx="2.5" fill="#ff2d4f"/><circle cx="22.5" cy="5" r="3.1" fill="#ff5c74"/></svg>';
const _OG_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630"><rect width="1200" height="630" fill="#060608"/><rect x="480" y="340" width="60" height="190" rx="12" fill="#ff2d4f" opacity=".45"/><rect x="570" y="220" width="60" height="310" rx="12" fill="#ff2d4f" opacity=".72"/><rect x="660" y="120" width="60" height="410" rx="12" fill="#ff2d4f"/><circle cx="690" cy="96" r="34" fill="#ff5c74"/><text x="600" y="520" font-family="system-ui,sans-serif" font-weight="700" font-size="38" fill="#f5f5f7" text-anchor="middle">${BRAND}</text><text x="600" y="568" font-family="system-ui,sans-serif" font-size="22" fill="#9696a0" text-anchor="middle">Automated forex execution, hosted and managed · $497</text></svg>';
app.get('/favicon.svg', (req, res) => { res.setHeader('Content-Type','image/svg+xml'); res.setHeader('Cache-Control','public,max-age=86400'); res.end(_LOGO_SVG); });
app.get('/favicon.ico', (req, res) => { res.setHeader('Content-Type','image/svg+xml'); res.setHeader('Cache-Control','public,max-age=86400'); res.end(_LOGO_SVG); });
app.get('/og.svg', (req, res) => { res.setHeader('Content-Type','image/svg+xml'); res.setHeader('Cache-Control','public,max-age=3600'); res.end(_OG_SVG); });
app.get('/og.png', (req, res) => { res.sendFile(path.join(__dirname, 'html', 'og.png'), { headers: { 'Content-Type': 'image/png', 'Cache-Control': 'public,max-age=86400' } }); });
app.get('/apple-touch-icon.png', (req, res) => { res.setHeader('Content-Type','image/svg+xml'); res.setHeader('Cache-Control','public,max-age=86400'); res.end(_LOGO_SVG); });

// Root — serve AiCash System landing page
app.get('/', (req, res) => {
  res.sendFile(path.join(__dirname, 'html', 'index.html'), { headers: { 'Cache-Control': 'no-store' } });
});

// /index and /index.html also serve the landing page (prevent publicPages override)
app.get('/index', (req, res) => {
  res.sendFile(path.join(__dirname, 'html', 'index.html'), { headers: { 'Cache-Control': 'no-store' } });
});
app.get('/index.html', (req, res) => {
  res.sendFile(path.join(__dirname, 'html', 'index.html'), { headers: { 'Cache-Control': 'no-store' } });
});

// Landing sub-pages (served from html/)
['features','strategies','faq','security','promo-16x9'].forEach(p => {
  app.get(`/${p}`, (req, res) => res.sendFile(path.join(__dirname, 'html', `${p}.html`), { headers: { 'Cache-Control': 'no-store' } }));
  app.get(`/${p}.html`, (req, res) => res.sendFile(path.join(__dirname, 'html', `${p}.html`), { headers: { 'Cache-Control': 'no-store' } }));
});

// /intro redirects to the homepage — the old separate intro page is retired;
// the cinematic curtain intro now lives on the homepage itself.
app.get(['/intro', '/intro.html'], (req, res) => res.redirect(301, '/'));

// /configurator-forex is retired — it 301s to /forex further down.
// It collected OANDA credentials and walked the buyer through deploying a
// Railway image with an MT5 bridge: twenty-five references to OANDA and none
// to cTrader, for a platform that trades cTrader only. The comment that used
// to sit here said the delivery email linked to it; the email now sends the
// buyer straight into Telegram with their key, and onboarding is /setup and
// /ctrader from inside the bot. The page is kept in public/ so it can be
// rewritten for cTrader if a web configurator is ever wanted again.

// POST /api/demo/generate — public, rate-limited (3 req/IP/day)
const _demoLimiter = rateLimit({ windowMs: 24*60*60*1000, max: 5, standardHeaders: true, legacyHeaders: false,
  handler: (req,res) => res.status(429).json({ error: `Demo limit reached. Open ${ACCESS_URL} for full access.` }) });
app.post('/api/demo/generate', _demoLimiter, async (req, res) => {
  const { desc } = req.body;
  if (!desc || desc.length < 10) return res.status(400).json({ error: 'Describe your automation' });
  const prompt = `You are an expert Make.com automation consultant. Analyze this request and return a plan.
AUTOMATION REQUEST: "${desc.slice(0,300)}"
RULES: Setup price $300-$1500. Monthly retainer min $100/month. Outreach: human, 2-3 sentences, specific.
Return ONLY valid JSON, no markdown:
{"what":"2-3 sentences what this automation does","setupPrice":"$XXX–$XXX","monthlyPrice":"$XXX/month","outreach":"Personalized cold outreach, 2-3 sentences, human tone, mention their specific business"}`;
  try {
    if (OPENAI_KEY) {
      const r = await fetch('https://api.openai.com/v1/chat/completions', {
        method:'POST', headers:{'Content-Type':'application/json','Authorization':'Bearer '+OPENAI_KEY},
        body: JSON.stringify({ model:'gpt-4o-mini', max_tokens:400, response_format:{type:'json_object'}, messages:[{role:'user',content:prompt}] })
      });
      const d = await r.json();
      if (d.choices?.[0]) { try { return res.json(JSON.parse(d.choices[0].message.content)); } catch(e){} }
    }
    if (anthropic) {
      const msg = await anthropic.messages.create({ model:'claude-haiku-4-5-20251001', max_tokens:400, messages:[{role:'user',content:prompt}] });
      try { return res.json(JSON.parse(msg.content[0].text)); } catch(e){}
    }
    return res.status(500).json({ error: 'AI unavailable' });
  } catch(e) { return res.status(500).json({ error: 'Generation failed' }); }
});

// ── CREATIFY API ROUTES ──
// ── STUDIO PROXIES (HeyGen / Creatify) ──
// These routes spend the owner's paid vendor credits. They used to answer
// anyone: no login, no rate limit, and `:id` was pasted into the vendor URL.
// Now: rate limit first (so a flood of anonymous calls is cheap), then a valid
// login, then the admin account, and `:id` must be a plain identifier.
const _studioLimiter = rateLimit({ windowMs: 60*1000, max: 20, standardHeaders: true, legacyHeaders: false,
  message: { error: 'Too many studio requests. Slow down.' } });
function _studioAdminOnly(req, res, next) {
  const email = String((req.user && req.user.email) || '').toLowerCase();
  if (!ADMIN_EMAIL || email !== ADMIN_EMAIL) return res.status(403).json({ error: 'Forbidden' });
  next();
}
function _studioId(req, res, next) {
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(String(req.params.id || ''))) return res.status(400).json({ error: 'Invalid id' });
  next();
}
const _studioGuard = [_studioLimiter, auth, _studioAdminOnly];

// Credentials can come from env vars OR from client headers (X-Creatify-Id / X-Creatify-Key)
function _creatifyHdrs(req) {
  const id  = req.headers['x-creatify-id']  || CREATIFY_API_ID;
  const key = req.headers['x-creatify-key'] || CREATIFY_API_KEY;
  return { 'X-API-ID': id, 'X-API-KEY': key, 'Content-Type': 'application/json', Accept: 'application/json' };
}
function _creatifyCreds(req) {
  return (req.headers['x-creatify-id'] || CREATIFY_API_ID) &&
         (req.headers['x-creatify-key'] || CREATIFY_API_KEY);
}

app.get('/api/creatify/avatars', ..._studioGuard, async (req, res) => {
  if (!_creatifyCreds(req)) return res.status(503).json({ error: 'no_creds' });
  try {
    const r = await fetch('https://api.creatify.ai/api/ai-avatars/', { headers: _creatifyHdrs(req) });
    const d = await r.json();
    res.json(d);
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});

app.post('/api/creatify/create', ..._studioGuard, async (req, res) => {
  if (!_creatifyCreds(req)) return res.status(503).json({ error: 'no_creds' });
  const { script, persona_id, aspect_ratio, voice_id } = req.body;
  if (!script || script.length < 10) return res.status(400).json({ error: 'Script too short' });
  try {
    const body = {
      name: 'Blueprint Studio UGC ' + Date.now(),
      script,
      aspect_ratio: aspect_ratio || '9:16',
      ...(persona_id && { persona_id }),
      ...(voice_id   && { voice_id }),
    };
    const r = await fetch('https://api.creatify.ai/api/ai-ads/', {
      method: 'POST', headers: _creatifyHdrs(req), body: JSON.stringify(body)
    });
    const d = await r.json();
    if (!r.ok) return res.status(r.status).json(d);
    res.json(d);
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});

app.post('/api/creatify/render/:id', ..._studioGuard, _studioId, async (req, res) => {
  if (!_creatifyCreds(req)) return res.status(503).json({ error: 'no_creds' });
  try {
    const r = await fetch(`https://api.creatify.ai/api/ai-ads/${req.params.id}/render/`, {
      method: 'POST', headers: _creatifyHdrs(req)
    });
    const d = await r.json();
    res.json(d);
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});

app.get('/api/creatify/status/:id', ..._studioGuard, _studioId, async (req, res) => {
  if (!_creatifyCreds(req)) return res.status(503).json({ error: 'no_creds' });
  try {
    const r = await fetch(`https://api.creatify.ai/api/ai-ads/${req.params.id}/`, { headers: _creatifyHdrs(req) });
    const d = await r.json();
    res.json(d);
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});
// ── HEYGEN API ROUTES ──
const _heyHeaders = () => ({ 'X-Api-Key': HEYGEN_KEY, 'Content-Type': 'application/json', 'Accept': 'application/json' });

app.get('/api/heygen/avatars', ..._studioGuard, async (req, res) => {
  if (!HEYGEN_KEY) return res.status(503).json({ error: 'HeyGen key not configured' });
  try {
    const r = await fetch('https://api.heygen.com/v2/avatars', { headers: _heyHeaders() });
    const d = await r.json();
    res.json(d);
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});

app.get('/api/heygen/voices', ..._studioGuard, async (req, res) => {
  if (!HEYGEN_KEY) return res.status(503).json({ error: 'HeyGen key not configured' });
  try {
    const r = await fetch('https://api.heygen.com/v2/voices', { headers: _heyHeaders() });
    const d = await r.json();
    res.json(d);
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});

app.post('/api/heygen/generate', ..._studioGuard, async (req, res) => {
  if (!HEYGEN_KEY) return res.status(503).json({ error: 'HeyGen key not configured' });
  const { script, avatar_id, voice_id } = req.body;
  if (!script || script.length < 10) return res.status(400).json({ error: 'Script too short' });
  try {
    const body = {
      video_inputs: [{
        character: { type: 'avatar', avatar_id: avatar_id || 'Eric_public_pro2_20230608', avatar_style: 'normal' },
        voice: { type: 'text', input_text: script, voice_id: voice_id || '2d5b0e6cf36f460aa7fc47e3eee4ba54', speed: 0.95 },
        background: { type: 'color', value: '#060606' }
      }],
      dimension: { width: 720, height: 1280 },
      test: false
    };
    const r = await fetch('https://api.heygen.com/v2/video/generate', {
      method: 'POST', headers: _heyHeaders(), body: JSON.stringify(body)
    });
    const d = await r.json();
    if (d.error) return res.status(400).json({ error: d.error });
    res.json({ video_id: d.data?.video_id || d.video_id });
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});

app.get('/api/heygen/status/:id', ..._studioGuard, _studioId, async (req, res) => {
  const key = req.headers['x-heygen-key'] || HEYGEN_KEY;
  if (!key) return res.status(503).json({ error: 'HeyGen key not configured' });
  const hdrs = { 'X-Api-Key': key, 'Accept': 'application/json' };
  try {
    const r = await fetch(`https://api.heygen.com/v1/video_status.get?video_id=${req.params.id}`, { headers: hdrs });
    const d = await r.json();
    res.json(d.data || d);
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});

// POST /api/heygen/photo-generate — talking photo video from base64 image
// Body: { image_b64, mime_type, script, voice_id }
app.post('/api/heygen/photo-generate', ..._studioGuard, async (req, res) => {
  const key = req.headers['x-heygen-key'] || HEYGEN_KEY;
  if (!key) return res.status(503).json({ error: 'HeyGen key not configured' });
  const { image_b64, mime_type = 'image/jpeg', script, voice_id } = req.body;
  if (!image_b64) return res.status(400).json({ error: 'image_b64 required' });
  if (!script || script.length < 5) return res.status(400).json({ error: 'script required' });
  try {
    const imgBuf = Buffer.from(image_b64, 'base64');

    // Step 1: upload image as binary to HeyGen asset endpoint
    const upResp = await fetch('https://upload.heygen.com/v1/asset', {
      method: 'POST',
      headers: { 'X-Api-Key': key, 'Content-Type': mime_type, 'Accept': 'application/json' },
      body: imgBuf
    });
    const upData = await upResp.json();
    const asset_id = upData.data?.id || upData.id;
    if (!asset_id) return res.status(400).json({ error: 'Photo upload failed', detail: upData });

    // Step 2: generate talking photo video 9:16
    const genBody = {
      video_inputs: [{
        character: { type: 'talking_photo', talking_photo_id: asset_id },
        voice: { type: 'text', input_text: script, voice_id: voice_id || '2d5b0e6cf36f460aa7fc47e3eee4ba54', speed: 0.95 },
        background: { type: 'color', value: '#060606' }
      }],
      dimension: { width: 720, height: 1280 }
    };
    const genResp = await fetch('https://api.heygen.com/v2/video/generate', {
      method: 'POST',
      headers: { 'X-Api-Key': key, 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify(genBody)
    });
    const genData = await genResp.json();
    if (genData.error) return res.status(400).json({ error: genData.error });
    res.json({ video_id: genData.data?.video_id || genData.video_id });
  } catch(e) { res.status(500).json({ error: 'Request failed.', id: _errId(e) }); }
});

// Explicit HTML page routes
// Public pages — no auth required
// apex-bot.html sold the retired crypto product. The product is gone, so the
// page is redirected rather than served — a live sales page for something that
// cannot be delivered is worse than a 301.
app.get(['/apex-bot', '/apex-bot.html', '/configurator', '/configurator.html',
         '/bot-setup', '/bot-setup.html', '/deploy', '/deploy.html'],
       (req, res) => res.redirect(301, '/index'));

// A buyer who kept an old link lands on the product page, whose Setup section
// carries the flow that actually works, rather than on a form asking for a
// broker this platform does not use.
app.get(['/configurator-forex', '/configurator-forex.html'],
       (req, res) => res.redirect(301, '/forex'));

// 'configurator', 'bot-setup' and 'deploy' are gone with the crypto product:
// they configured Binance keys and walked a client through deploying the
// retired Railway image. Serving them would hand a buyer instructions for a
// product that cannot be delivered. 'configurator-forex' went the same way
// for the same reason — it configured the wrong broker on the wrong host.
// Only pages that belong to this platform. Everything the old AI-course and
// Blueprint Studio products served — the fourteen course modules, the video
// tools, the MetaTrader simulator (this product trades cTrader) and the crypto
// beginner's guide (crypto is retired) — is gone. A visitor or an ad reviewer
// reaching a "$3K/month automation course" from a forex ad is how ad accounts
// get flagged, and none of it could be delivered anyway.
const publicPages = ['privacy','terms','impressum','forex','ad','results','profile','screens','trading-journal','thank-you'];
publicPages.forEach(p => {
  app.get(`/${p}.html`, (req, res) => res.sendFile(path.join(__dirname, 'public', `${p}.html`), { cacheControl: false, headers: { 'Cache-Control': 'no-store' } }));
  app.get(`/${p}`, (req, res) => res.sendFile(path.join(__dirname, 'public', `${p}.html`), { cacheControl: false, headers: { 'Cache-Control': 'no-store' } }));
});

// ── BOT EMAIL HTML — funcție separată reutilizabilă ──────────────────────────
// _buildBotEmailHtml — the crypto bot's delivery email — removed with the product.

// ── FOREX BOT EMAIL ─────────────────────────────────────────────────────────
function _buildForexEmailHtml(safeName, safeEmail, licenseKey = 'FORX-XXXX-XXXX-XXXX') {
  const firstName = safeName.split(' ')[0];
  const step = (n, title, body) => `<tr><td style="padding:0 0 12px"><table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#111114;border:1px solid rgba(255,255,255,0.06);border-radius:14px"><tr><td style="padding:22px 24px"><table cellpadding="0" cellspacing="0" border="0" style="margin:0 0 10px"><tr><td style="background:linear-gradient(135deg,#e63946,#ff6b7a);border-radius:8px;width:28px;height:28px;text-align:center;vertical-align:middle;font-size:13px;font-weight:900;color:#fff;font-family:Arial,sans-serif">${n}</td><td style="padding:0 0 0 12px;font-size:14px;font-weight:800;color:#e4e4e7;font-family:Arial,sans-serif">${title}</td></tr></table><p style="margin:0;font-size:13px;color:#a1a1aa;font-family:Arial,sans-serif;line-height:1.75">${body}</p></td></tr></table></td></tr>`;

  return `<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body,table,td,p,a{-webkit-text-size-adjust:100%;-ms-text-size-adjust:100%}
table,td{mso-table-lspace:0;mso-table-rspace:0}
body{margin:0;padding:0;background:#09090b}
a{text-decoration:none}
@media only screen and (max-width:600px){
  .key-mono{font-size:17px!important;letter-spacing:2px!important}
  .hero-h1{font-size:26px!important}
  .outer-pad{padding:24px 12px 0!important}
  .inner-pad{padding:28px 20px!important}
  .btn-cta{padding:16px 32px!important;font-size:15px!important}
}
</style></head>
<body style="margin:0;padding:0;background:#09090b">
<table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#09090b;min-height:100vh">
<tr><td class="outer-pad" align="center" style="padding:40px 16px 0">
<table width="600" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;width:100%">

<tr><td align="center" style="padding:0 0 24px">
  <p style="margin:0;font-size:10px;font-weight:700;letter-spacing:4px;text-transform:uppercase;color:#52525b;font-family:Arial,sans-serif">APEX TRADING SUITE</p>
</td></tr>

<tr><td style="background:#0c0c0f;border:1px solid rgba(255,255,255,0.08);border-bottom:none;border-radius:20px 20px 0 0">
  <table width="100%" cellpadding="0" cellspacing="0" border="0">
    <tr><td style="background:linear-gradient(90deg,#e63946,#ff6b7a);height:3px;border-radius:19px 19px 0 0;font-size:0;line-height:0">&nbsp;</td></tr>
    <tr><td class="inner-pad" align="center" style="padding:44px 40px 36px">
      <table cellpadding="0" cellspacing="0" border="0" style="margin:0 auto 28px"><tr><td style="background:rgba(34,197,94,0.1);border:1px solid rgba(34,197,94,0.3);border-radius:24px;padding:7px 20px">
        <p style="margin:0;font-size:11px;font-weight:700;letter-spacing:2.5px;text-transform:uppercase;color:#22c55e;font-family:Arial,sans-serif">&#10003;&nbsp; PAYMENT CONFIRMED</p>
      </td></tr></table>
      <p class="hero-h1" style="margin:0 0 8px;font-size:34px;font-weight:900;color:#ffffff;font-family:Arial,sans-serif;letter-spacing:-0.5px;line-height:1.15">Your Forex bot is ready,</p>
      <p class="hero-h1" style="margin:0 0 24px;font-size:34px;font-weight:900;color:#e63946;font-family:Arial,sans-serif;letter-spacing:-0.5px;line-height:1.15">${firstName}.</p>
      <p style="margin:0;font-size:15px;color:#a1a1aa;font-family:Arial,sans-serif;line-height:1.75;max-width:420px">One tap to activate. Follow the steps below &mdash; you can be trading in under 10 minutes.</p>
    </td></tr>
  </table>
</td></tr>

<tr><td style="background:#0c0c0f;border-left:1px solid rgba(255,255,255,0.08);border-right:1px solid rgba(255,255,255,0.08);padding:0 32px 12px;text-align:center">
  <a class="btn-cta" href="https://t.me/FOREX_APEX_BOT?start=${licenseKey}" style="display:inline-block;background:linear-gradient(135deg,#e63946,#d62839);color:#ffffff;font-family:Arial,sans-serif;font-size:17px;font-weight:900;padding:20px 56px;border-radius:14px;text-decoration:none;letter-spacing:0.3px;box-shadow:0 4px 20px rgba(230,57,70,0.35)">&#128640; Open your Forex Bot &rarr;</a>
</td></tr>
<tr><td style="background:#0c0c0f;border-left:1px solid rgba(255,255,255,0.08);border-right:1px solid rgba(255,255,255,0.08);padding:4px 32px 32px;text-align:center">
  <p style="margin:0;font-size:12px;color:#52525b;font-family:Arial,sans-serif">Tap the button &mdash; Telegram opens and the bot activates automatically</p>
</td></tr>

<tr><td style="background:#0c0c0f;border-left:1px solid rgba(255,255,255,0.08);border-right:1px solid rgba(255,255,255,0.08);padding:0 32px 28px">
  <table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#09090b;border:1px solid rgba(230,57,70,0.2);border-radius:14px"><tr>
    <td style="background:linear-gradient(180deg,#e63946,#d62839);width:4px;border-radius:14px 0 0 14px;font-size:0;line-height:0">&nbsp;</td>
    <td style="padding:24px 24px">
      <p style="margin:0 0 16px;font-size:10px;font-weight:700;letter-spacing:3px;text-transform:uppercase;color:#ff6b7a;font-family:Arial,sans-serif">YOUR LICENSE KEY</p>
      <p class="key-mono" style="margin:0 0 12px;font-family:'Courier New',Courier,monospace;font-size:22px;font-weight:900;color:#ffffff;letter-spacing:4px;text-align:center;background:#111114;border:1px solid rgba(255,255,255,0.08);border-radius:10px;padding:18px 14px;word-break:break-all">${licenseKey}</p>
      <p style="margin:0;font-size:11px;color:#71717a;font-family:Arial,sans-serif;text-align:center;line-height:1.6">Save this key &mdash; you'll need it if you contact support</p>
    </td>
  </tr></table>
</td></tr>

<tr><td style="background:#0c0c0f;border-left:1px solid rgba(255,255,255,0.08);border-right:1px solid rgba(255,255,255,0.08);padding:0 32px 24px">
  <table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
    <td style="border-top:1px solid rgba(255,255,255,0.06)"></td>
    <td style="white-space:nowrap;padding:0 14px;font-size:10px;font-weight:700;letter-spacing:3px;text-transform:uppercase;color:#52525b;font-family:Arial,sans-serif">SETUP STEPS</td>
    <td style="border-top:1px solid rgba(255,255,255,0.06)"></td>
  </tr></table>
</td></tr>

<tr><td style="background:#0c0c0f;border-left:1px solid rgba(255,255,255,0.08);border-right:1px solid rgba(255,255,255,0.08);padding:0 32px 20px">
  <table width="100%" cellpadding="0" cellspacing="0" border="0">
    ${step(1, 'Open the bot on Telegram', 'Press the red button above. The bot sends you a welcome message and activates your license automatically.')}
    ${step(2, 'Connect your cTrader account', 'Send <span style="background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.1);border-radius:4px;padding:1px 6px;color:#e2e8f0;font-family:\'Courier New\',monospace;font-size:11px;font-weight:700">/ctrader</span> in the chat. Log in with your cTID &mdash; the bot guides you step by step.')}
    ${step(3, 'Start trading', 'Send <span style="background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.1);border-radius:4px;padding:1px 6px;color:#e2e8f0;font-family:\'Courier New\',monospace;font-size:11px;font-weight:700">/start</span> to go live on your connected cTrader account &mdash; real signals, real trades from the first run.')}
  </table>
</td></tr>

<tr><td style="background:#0c0c0f;border-left:1px solid rgba(255,255,255,0.08);border-right:1px solid rgba(255,255,255,0.08);padding:0 32px 20px">
  <p style="margin:0;font-size:11px;color:#3f3f46;font-family:Arial,sans-serif;line-height:1.8;text-align:center"><strong style="color:#52525b">Risk Disclosure</strong> &mdash; Forex trading involves substantial risk. Only trade capital you can afford to lose. This is an automation tool, not financial advice.</p>
</td></tr>

<tr><td style="background:#0c0c0f;border-left:1px solid rgba(255,255,255,0.08);border-right:1px solid rgba(255,255,255,0.08);padding:0 32px 28px">
  <p style="margin:0;font-size:10px;color:#3f3f46;font-family:Arial,sans-serif;line-height:1.8;text-align:center">By completing this purchase you requested immediate supply and waived the 14-day withdrawal right per Art. 16(m) EU Directive 2011/83/EU. All sales final once access is delivered. <a href="${ACCESS_URL}" style="color:#52525b">Terms</a></p>
</td></tr>

<tr><td align="center" style="background:#0c0c0f;border:1px solid rgba(255,255,255,0.08);border-top:1px solid rgba(255,255,255,0.05);border-radius:0 0 20px 20px;padding:28px 40px 32px">
  <p style="margin:0 0 8px;font-size:13px;color:#71717a;font-family:Arial,sans-serif">Need help? We're here for you:</p>
  <a href="mailto:${SUPPORT_EMAIL}" style="color:#ff6b7a;font-size:14px;font-weight:700;font-family:Arial,sans-serif;text-decoration:none">${SUPPORT_EMAIL}</a>
  <p style="margin:20px 0 0;font-size:10px;color:#3f3f46;font-family:Arial,sans-serif">&copy; 2026 ${BRAND} &nbsp;&middot;&nbsp; <a href="${ACCESS_URL}" style="color:#3f3f46;text-decoration:none">Open the platform</a></p>
</td></tr>

<tr><td style="height:40px;font-size:0;line-height:0">&nbsp;</td></tr>
</table></td></tr></table></body></html>`;}

// ── BOT ACCESS — REMOVED.
// This streamed a ZIP of apex-trade-bot/ (the retired crypto product) to any
// holder of an HMAC-valid key. That directory no longer exists, so the route
// could only 500 — and shipping self-hosted trading source is an execution
// path outside the canonical architecture regardless. The Forex product is
// delivered through Telegram, never as source.

// ── EMAIL STATUS — requires owner secret
app.get('/api/email-status', (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  res.json({ resend: !!RESEND_API_KEY, brevo: !!BREVO_API_KEY, smtp: !!transporter, sender: SENDER_EMAIL || 'not set' });
});

// ── RESEND DNS RECORDS — requires owner secret
app.get('/api/resend-dns', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  if (!RESEND_API_KEY) return res.json({ error: 'RESEND_API_KEY not set' });
  try {
    const r = await fetch('https://api.resend.com/domains', {
      headers: { 'Authorization': `Bearer ${RESEND_API_KEY}` },
    });
    const data = await r.json();
    const domain = (data.data || []).find(d => d.name === (process.env.RESEND_DOMAIN || 'aicashsystem.space'));
    if (!domain) return res.json({ error: 'Domain not found in Resend', allDomains: data.data || [], rawResponse: data });
    // Get full domain details
    const r2 = await fetch(`https://api.resend.com/domains/${domain.id}`, {
      headers: { 'Authorization': `Bearer ${RESEND_API_KEY}` },
    });
    const details = await r2.json();
    res.setHeader('Content-Type', 'text/plain; charset=utf-8');
    res.send(`=== DNS Records pentru Namecheap ===\n\n` +
      (details.records || []).map(rec =>
        `Type: ${rec.type}\nHost: ${rec.name}\nValue: ${rec.value}\nPriority: ${rec.priority || 'N/A'}\n`
      ).join('\n---\n\n')
    );
  } catch(e) { res.json({ error: 'Request failed.', id: _errId(e) }); }
});

// ── DEBUG: test Resend directly — requires owner secret
app.get('/api/test-resend', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  if (!RESEND_API_KEY) return res.json({ error: 'RESEND_API_KEY not set' });
  const to = req.query.email || 'test@example.com';
  const resendFrom = process.env.RESEND_FROM || 'onboarding@resend.dev';
  try {
    const r = await fetch('https://api.resend.com/emails', {
      method: 'POST',
      headers: { 'Authorization': `Bearer ${RESEND_API_KEY}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ from: resendFrom, to: [to], subject: 'Test', html: '<p>Test email</p>' }),
      signal: AbortSignal.timeout(12000),
    });
    const body = await r.json();
    res.json({ status: r.status, ok: r.ok, body, from: resendFrom });
  } catch(e) { res.json({ error: 'Request failed.', id: _errId(e) }); }
});

// GET /api/test-brevo?email=X — requires owner secret
app.get('/api/test-brevo', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  const to = req.query.email || SENDER_EMAIL;
  if (!BREVO_API_KEY) return res.json({ error: 'BREVO_API_KEY not set' });
  try {
    const r = await fetch('https://api.brevo.com/v3/smtp/email', {
      method: 'POST',
      headers: { 'api-key': BREVO_API_KEY, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        sender: { name: SENDER_NAME, email: SENDER_EMAIL },
        to: [{ email: to }],
        subject: 'Brevo Test',
        htmlContent: '<p>Brevo test email</p>',
      }),
      signal: AbortSignal.timeout(12000),
    });
    const body = await r.text();
    res.json({ status: r.status, ok: r.ok, body, sender: SENDER_EMAIL });
  } catch(e) { res.json({ error: e.message, sender: SENDER_EMAIL }); }
});

// GET /api/test-resend?secret=X&email=Y — debug Resend
app.get('/api/test-resend', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  const to = req.query.email || SENDER_EMAIL;
  const resendKey = process.env.RESEND_API_KEY;
  const resendFrom = process.env.RESEND_FROM;
  if (!resendKey) return res.json({ error: 'RESEND_API_KEY not set', resendFrom });
  if (!resendFrom) return res.json({ error: 'RESEND_FROM not set', resendKey: resendKey ? 'set' : 'missing' });
  try {
    const r = await fetch('https://api.resend.com/emails', {
      method: 'POST',
      headers: { 'Authorization': `Bearer ${resendKey}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ from: resendFrom, to: [to], subject: 'Resend Test', html: '<p>Resend test email</p>' }),
      signal: AbortSignal.timeout(12000),
    });
    const body = await r.text();
    res.json({ status: r.status, ok: r.ok, body, from: resendFrom, to });
  } catch(e) { res.json({ error: e.message, from: resendFrom, to }); }
});

// ── TEST DELIVERY EMAIL — protejat cu secret key, fără plată
// GET  (browser): /api/send-bot-email?secret=X&email=you@gmail.com&name=Alex
// POST (curl):    /api/send-bot-email?secret=X  body: { email, name }
app.get('/api/send-bot-email', async (req, res) => {
  req.body = { email: req.query.email, name: req.query.name };
  // fall through to shared handler below
  return _sendBotEmailHandler(req, res);
});
app.post('/api/send-bot-email', async (req, res) => {
  return _sendBotEmailHandler(req, res);
});
async function _sendBotEmailHandler(req, res) {
  const secretOk = _ownerSecretOk(req);
  const adminSecret = process.env.BOT_EMAIL_SECRET || '';
  const isPreview = req.query.preview === '1';

  if (!adminSecret) {
    return res.status(403).json({ error: 'BOT_EMAIL_SECRET not set in env — add it on Render' });
  }
  if (!secretOk) {
    // The old reply included the expected character count. That is an oracle
    // for the licence-signing secret: it tells anyone who asks exactly how
    // long the value they are guessing is, removing the largest unknown
    // before they start.
    return _denyOwner(req, res);
  }

  // Preview mode — shows email in browser without actually sending (requires valid secret)
  if (isPreview) {
    const name  = req.query.name || req.body.name || 'Alex';
    const email = req.query.email || req.body.email || 'preview@example.com';
    const previewHtml = _buildForexEmailHtml(_he(name), _he(email), 'FORX-DEMO-PREW-2025');
    return res.send(`<!DOCTYPE html><html><head><meta charset="UTF-8"><title>Preview: Bot Delivery Email</title>
      <style>body{margin:0;background:#1a1a2e;display:flex;flex-direction:column;align-items:center;padding:40px 20px;font-family:sans-serif}
      .bar{background:#2d2d44;border:1px solid #444;border-radius:8px;padding:10px 20px;margin-bottom:24px;color:#aaa;font-size:13px;text-align:center;max-width:600px;width:100%}
      .bar strong{color:#00ff88}</style></head><body>
      <div class="bar">📧 <strong>PREVIEW</strong> — Email received by buyer after purchase.<br>
      <span style="font-size:11px;color:#666">To: ${_he(email)} · Name: ${_he(name)} · Key: APEX-DEMO-PREW-2025</span></div>
      ${previewHtml}</body></html>`);
  }

  const email = req.body.email;
  const name  = req.body.name || 'there';
  if (!email) return res.status(400).json({ error: 'email required' });

  // Generate a real license key for test sends
  const testKey = generateForexKey();
  const botEmailHtml = _buildForexEmailHtml(_he(name), _he(email), testKey);

  // Save test license to Supabase
  if (supabase) {
    try { await supabase.from('licenses').insert([{ key: testKey, email: email || '', name }]); }
    catch(e) { /* non-fatal */ }
  }

  const result = await _sendEmail({ to: email, subject: `${BRAND} — your account is ready`, html: botEmailHtml, fromName: BRAND });
  return res.json({ success: result.ok, to: email, licenseKey: testKey, method: result.method, error: result.error });
}



// ════════════════════════════════════════
app.post('/admin/sync-bot-repo', async (req, res) => {
  // Was GET with ?secret=<owner secret>&token=ghp_.... Two credentials in one
  // URL, on a route that WRITES to a GitHub repository — so a single proxy log
  // line handed over both the owner secret and a token with repo scope.
  //
  // POST, both credentials in headers, and ?token= refused outright: a request
  // that carried one has already published it, and the honest response is to
  // fail and let the operator revoke rather than to accept it quietly.
  if (req.query.token) {
    return res.status(403).json({
      error: 'A GitHub token in the URL is not accepted.',
      code: 'TOKEN_IN_URL',
      detail: 'This token has been written to the request log. Revoke it, then send it as the X-GitHub-Token header or set GH_TOKEN.',
    });
  }
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  const adminSecret = process.env.BOT_EMAIL_SECRET || '';
  const ghToken = String(req.headers['x-github-token'] || process.env.GH_TOKEN || '');
  if (!adminSecret) return res.status(500).json({ error: 'Service not configured.' });

  if (!ghToken) return res.status(400).json({ error: 'GitHub token required — set GH_TOKEN, or send the X-GitHub-Token header.' });

  const fs = require('fs');
  const OWNER = 'alexgabriel225sefu-dotcom';
  const REPO  = 'apex-forex-bot';
  const botDir = path.join(__dirname, REPO);

  // Recursively collect deployable source files (skips caches/tests/git noise).
  const SKIP_DIRS = new Set(['node_modules', '__pycache__', '.git', '.claude-flow', 'tests']);
  const KEEP_EXT  = new Set(['.js', '.py', '.json', '.txt', '.yaml', '.yml', '.mq5', '.example']);
  const KEEP_NAME = new Set(['Procfile']);
  function walk(dir, base = '') {
    let out = [];
    let entries = [];
    try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch(_) { return out; }
    for (const e of entries) {
      const rel = base ? `${base}/${e.name}` : e.name;
      if (e.isDirectory()) {
        if (SKIP_DIRS.has(e.name)) continue;
        out = out.concat(walk(path.join(dir, e.name), rel));
      } else if (e.name === 'README.md') {
        continue; // README is generated below
      } else if (KEEP_NAME.has(e.name) || KEEP_EXT.has(path.extname(e.name))) {
        out.push(rel);
      }
    }
    return out;
  }
  const filesToPush = walk(botDir);

  const readmeContent = `# ${BRAND}

Automated forex execution on cTrader. The platform is hosted and managed — there
is nothing to install, deploy or keep running.

## Access
Open the platform on Telegram: [${ACCESS_URL}](${ACCESS_URL})

Your licence key arrives by email after purchase. Opening the Telegram link from
that email activates the account; no configuration is copied by hand.

| Variable | Value |
|----------|-------|
| \`LICENSE_KEY\` | Your key from the purchase email |

## Licence
Requires a valid licence key. Open [${ACCESS_URL}](${ACCESS_URL}) to get one.
`;

  const results = [];
  let errors = 0;

  // Helper: get current SHA of a file (needed for updates)
  async function getFileSha(filePath) {
    try {
      const r = await fetch(`https://api.github.com/repos/${OWNER}/${REPO}/contents/${filePath}`, {
        headers: { Authorization: `Bearer ${ghToken}`, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28' }
      });
      if (r.ok) { const d = await r.json(); return d.sha || null; }
    } catch(_) {}
    return null;
  }

  // Helper: push one file
  async function pushFile(filePath, content) {
    const sha = await getFileSha(filePath);
    const body = {
      message: sha ? `Update ${filePath}` : `Add ${filePath}`,
      content: Buffer.from(content).toString('base64'),
      ...(sha ? { sha } : {}),
    };
    const r = await fetch(`https://api.github.com/repos/${OWNER}/${REPO}/contents/${filePath}`, {
      method: 'PUT',
      headers: { Authorization: `Bearer ${ghToken}`, Accept: 'application/vnd.github+json', 'Content-Type': 'application/json', 'X-GitHub-Api-Version': '2022-11-28' },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      const errBody = await r.json().catch(() => ({}));
      return { ok: false, status: r.status, ghError: errBody.message || JSON.stringify(errBody) };
    }
    return { ok: true };
  }

  // Push README.md
  try {
    const res2 = await pushFile('README.md', readmeContent);
    results.push({ file: 'README.md', ...res2 });
    if (!res2.ok) errors++;
  } catch(e) { results.push({ file: 'README.md', ok: false, err: e.message }); errors++; }

  // Push all bot files
  for (const rel of filesToPush) {
    try {
      const content = require('fs').readFileSync(path.join(botDir, rel), 'utf8');
      const res2 = await pushFile(rel, content);
      results.push({ file: rel, ...res2 });
      if (!res2.ok) errors++;
    } catch(e) {
      results.push({ file: rel, ok: false, err: e.message });
      errors++;
    }
  }

  // ── CLEANUP: remove the OTHER bot's folder if it was nested in here by a
  // mistaken earlier push (e.g. apex-forex-bot/ committed inside apex-trade-bot).
  // Each bot must live in its own repo — a nested folder makes Railway build the
  // wrong service. We mirror by deleting any blob under the stray bot dir.
  const strayDir = 'apex-trade-bot';
  let deleted = 0;
  try {
    const treeRes = await fetch(`https://api.github.com/repos/${OWNER}/${REPO}/git/trees/HEAD?recursive=1`, {
      headers: { Authorization: `Bearer ${ghToken}`, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28' }
    });
    if (treeRes.ok) {
      const tree = await treeRes.json();
      const stray = (tree.tree || []).filter(t => t.type === 'blob' && t.path.startsWith(`${strayDir}/`));
      for (const f of stray) {
        const delRes = await fetch(`https://api.github.com/repos/${OWNER}/${REPO}/contents/${f.path}`, {
          method: 'DELETE',
          headers: { Authorization: `Bearer ${ghToken}`, Accept: 'application/vnd.github+json', 'Content-Type': 'application/json', 'X-GitHub-Api-Version': '2022-11-28' },
          body: JSON.stringify({ message: `Remove stray ${f.path} (wrong repo)`, sha: f.sha }),
        });
        if (delRes.ok) { deleted++; results.push({ file: f.path, ok: true, deleted: true }); }
        else { const eb = await delRes.json().catch(() => ({})); results.push({ file: f.path, ok: false, deleted: true, ghError: eb.message }); errors++; }
      }
    }
  } catch(e) { results.push({ cleanup: false, err: e.message }); }

  const allOk = errors === 0;
  res.json({
    success: allOk,
    pushed: results.filter(r => r.ok && !r.deleted).length,
    deleted,
    failed: errors,
    results,
    repoUrl: `https://github.com/${OWNER}/${REPO}`,
    deployFromRepo: `https://railway.com/new — choose "Deploy from GitHub repo" → ${REPO}`,
  });
});

// ════════════════════════════════════════
// BOT CONFIG — save from configurator / fetch by bot
// Table needed: CREATE TABLE bot_configs (license_key TEXT PRIMARY KEY, config TEXT NOT NULL, updated_at TIMESTAMPTZ DEFAULT NOW());
// NOTE: must be registered BEFORE the catch-all 404 below.
// ════════════════════════════════════════
function _botConfigKey() {
  // No committed fallback. This literal used to be `bot-cfg-fallback-change-me`,
  // published in this repository — anyone who could read the bot_configs table
  // could decrypt every client's stored configuration with a key taken from
  // the source. Refusing is the only safe answer when no real secret exists.
  const s = process.env.JWT_SECRET || process.env.COOKIE_SECRET;
  if (!s) throw new Error('bot config encryption unavailable: JWT_SECRET/COOKIE_SECRET not set');
  return crypto.createHash('sha256').update(s).digest();
}
// AES-256-GCM, replacing AES-256-CBC.
//
// CBC encrypts but does not AUTHENTICATE. Anyone who could write the
// bot_configs row could flip bits in the ciphertext and the server would
// decrypt the result without complaint — and this blob decides RISK_PER_TRADE,
// PAPER_TRADING and the broker environment of a bot that trades real money.
// Silent corruption of a padding-correct block is a plausible outcome; a
// padding oracle against an endpoint that reports decryption failure is
// another. GCM's tag makes both a hard failure instead.
//
// FORMAT
//   v2:<iv-hex>:<tag-hex>:<ciphertext-hex>     GCM, 96-bit IV, 128-bit tag
//   <iv-hex>:<ciphertext-hex>                  legacy CBC, read-only
//
// A fresh random IV per operation, from the CSPRNG. GCM repeats catastrophically
// under a reused nonce — it leaks the XOR of both plaintexts and, worse, the
// authentication subkey — so the IV is never derived from anything.
const _GCM_IV_BYTES = 12;      // 96 bits: the size GCM is specified for
const _GCM_TAG_BYTES = 16;

function encryptBotConfig(obj) {
  const iv = crypto.randomBytes(_GCM_IV_BYTES);
  const cipher = crypto.createCipheriv('aes-256-gcm', _botConfigKey(), iv);
  const enc = Buffer.concat([cipher.update(JSON.stringify(obj), 'utf8'), cipher.final()]);
  return ['v2', iv.toString('hex'), cipher.getAuthTag().toString('hex'),
          enc.toString('hex')].join(':');
}

// Returns { config, legacy }. `legacy` true means the row was written by the
// CBC version and should be re-encrypted — see the read path below, which does
// exactly that and persists the result, so a row migrates the first time it is
// used and CBC is never written again.
//
// LIMITATION, stated rather than buried: legacy rows have no authentication
// tag. There is no way to tell a genuine old ciphertext from one an attacker
// altered while it was CBC — that information was never stored. Migration
// therefore carries forward whatever is there; it cannot retroactively verify
// it. The window closes as rows migrate, and only for rows that migrate.
function decryptBotConfig(data) {
  const str = String(data || '');
  const parts = str.split(':');

  if (parts[0] === 'v2') {
    if (parts.length !== 4) throw new Error('bot config: malformed v2 record');
    const [, ivHex, tagHex, encHex] = parts;
    const iv = Buffer.from(ivHex, 'hex');
    const tag = Buffer.from(tagHex, 'hex');
    if (iv.length !== _GCM_IV_BYTES || tag.length !== _GCM_TAG_BYTES) {
      throw new Error('bot config: malformed v2 record');
    }
    const dc = crypto.createDecipheriv('aes-256-gcm', _botConfigKey(), iv);
    dc.setAuthTag(tag);
    // final() throws when the tag does not verify. Deliberately NOT caught
    // here: a failed tag means the ciphertext is not what was written, and
    // continuing with the plaintext would defeat the point of having a tag.
    const out = Buffer.concat([dc.update(Buffer.from(encHex, 'hex')), dc.final()]);
    return { config: JSON.parse(out.toString('utf8')), legacy: false };
  }

  if (parts.length !== 2) throw new Error('bot config: unrecognised record');
  const [ivHex, encHex] = parts;
  const iv = Buffer.from(ivHex, 'hex');
  if (iv.length !== 16) throw new Error('bot config: malformed legacy record');
  const dc = crypto.createDecipheriv('aes-256-cbc', _botConfigKey(), iv);
  const out = Buffer.concat([dc.update(Buffer.from(encHex, 'hex')), dc.final()]);
  return { config: JSON.parse(out.toString('utf8')), legacy: true };
}

// Which configuration keys the bot may receive.
//
// The stored blob can contain anything a configurator once wrote, including
// keys for settings that no longer exist and credentials for brokers that can
// no longer run. Returning all of it is gratuitous: the bot discards what it
// cannot apply anyway, so everything else is a secret travelling for no reason.
//
// The list is generated from apex/settings_policy.py — the same allowlist that
// decides what the bot will accept — rather than written out again here. A
// second copy in JavaScript is the copy that drifts, and the failure is silent:
// add a setting in Python only, and the bot quietly stops receiving it.
const _BOT_CONFIG_FIELDS = (() => {
  try {
    const doc = JSON.parse(require('fs').readFileSync(
      require('path').join(__dirname, 'config', 'bot-config-fields.json'), 'utf8'));
    return new Set([...(doc.runtime || []), ...(doc.provisioning || [])]);
  } catch (e) {
    // Fail CLOSED-ish: an unreadable allowlist must not become "send
    // everything". null means "filter unavailable", and the route refuses
    // rather than guessing.
    console.error('[BOT-CONFIG] field allowlist unreadable', _errId(e));
    return null;
  }
})();

function _filterBotConfig(config) {
  if (!_BOT_CONFIG_FIELDS) return null;
  const out = {};
  let dropped = 0;
  for (const [k, v] of Object.entries(config || {})) {
    if (_BOT_CONFIG_FIELDS.has(String(k).toUpperCase())) out[k] = v;
    else dropped++;
  }
  // Names only — a dropped key can still be carrying a credential.
  if (dropped) console.log(`[BOT-CONFIG] withheld ${dropped} key(s) the bot cannot apply`);
  return out;
}

// POST /api/save-bot-config  — called by configurator when client clicks "Save & Deploy"
app.post('/api/save-bot-config', async (req, res) => {
  // The licence key used to BE the authorisation here: whoever held it could
  // rewrite the stored configuration — which decides RISK_PER_TRADE, the
  // broker environment and PAPER_TRADING — forever, because a licence key does
  // not expire. The read path was moved to short-lived sessions in the
  // previous pass and this one was left behind, so the credential kept its
  // most dangerous power while appearing to have lost it.
  //
  // Now it needs a session with bot:config:write, obtained by presenting the
  // licence once to /api/bot-session.
  const body = req.body || {};

  // A licence key in the body is refused rather than ignored. Accepting the
  // session while tolerating the key alongside it leaves callers sending the
  // credential indefinitely, and the point is that it stops travelling.
  if (body.key || body.licenseKey || body.licenceKey) {
    return res.status(401).json({
      error: 'A licence key is not accepted here.',
      code: 'LICENCE_NOT_ACCEPTED',
      detail: 'POST {"licenseKey":"...","scope":"bot:config:write"} to /api/bot-session and send the returned token as Authorization: Bearer <token>.',
    });
  }

  const sess = _botSession(req, SCOPE_WRITE);
  if (!sess) {
    // A read token reaching here is the case worth being explicit about: it
    // is a valid credential, just not for this.
    const anyScope = _botSession(req, null);
    if (anyScope) {
      return res.status(403).json({
        error: 'This session cannot modify configuration.',
        code: 'INSUFFICIENT_SCOPE',
        required: SCOPE_WRITE,
      });
    }
    return res.status(401).json({ error: 'Authorization failed.' });
  }

  const config = body.config;
  if (!config || typeof config !== 'object' || Array.isArray(config)) {
    return res.status(400).json({ error: 'config required' });
  }
  if (!supabase) return res.status(503).json({ error: 'Service unavailable.' });

  // The licence being written to comes from the SESSION, never from the
  // request. A caller must not be able to name a different licence alongside
  // a valid session and have their configuration land on someone else's bot.
  const key = sess.licenseKey;

  let lic = null;
  try {
    const r = await supabase.from('licenses')
      .select('active, revoked_at, expires_at')
      .eq('key', key).eq('active', true).single();
    lic = r.data;
  } catch (e) {
    // Fail closed: a database that cannot answer is not permission to write.
    console.error('[SAVE-BOT-CONFIG] licence lookup failed', _errId(e));
    return res.status(503).json({ error: 'Service unavailable. Try again shortly.' });
  }
  // Re-checked at write time, not just at session issue: a licence can be
  // revoked or expire inside the session's ten-minute window.
  const stillValid = lic && !lic.revoked_at
    && (!lic.expires_at || new Date(lic.expires_at).getTime() > Date.now());
  if (!stillValid) {
    _revokeBotSessionsFor(key);
    return res.status(403).json({ error: 'Invalid or inactive licence.' });
  }

  const encrypted = encryptBotConfig(config);
  const { error } = await supabase.from('bot_configs').upsert(
    { license_key: key, config: encrypted, updated_at: new Date().toISOString() },
    { onConflict: 'license_key' }
  );
  if (error) {
    // The old reply pasted the CREATE TABLE statement and the raw driver
    // message to the client — schema and internals handed to anyone who could
    // provoke a failure.
    const id = _errId(error);
    console.error(`[SAVE-BOT-CONFIG] upsert failed (id ${id})`);
    return res.status(500).json({ error: 'Could not save configuration.', id });
  }
  // Configuration changed, so any token still holding the old view is stale.
  _revokeBotSessionsFor(key);
  res.json({ success: true });
});

// ════════════════════════════════════════
// BOT SESSIONS — a licence key is an entitlement, not a bearer token.
//
// /api/bot-config?key=LICENSE_KEY made the licence key do both jobs: it
// identified which customer this is AND authorised reading their stored
// configuration, which contains broker credentials. That is wrong twice over.
//
//   * It is a permanent credential. A licence key does not expire, is printed
//     in the customer's email, is pasted into a deployment dashboard, and is
//     typed into a configurator. Anything that leaks it leaks standing access.
//   * It was in the QUERY STRING, so it reached every proxy log, access log
//     and browser history along the way.
//
// The licence is now presented once, in a POST body, and exchanged for a
// short-lived opaque token that carries ONE scope: bot:config:read. That token
// cannot manage licences, cannot write configuration, and cannot administer
// anything — a compromise of the fetch path stays a compromise of the fetch
// path.
//
// Tokens live in memory. This service runs a single instance, so that is
// sufficient; it is stated because it would NOT be sufficient behind more
// than one, where a restart or a second instance would reject live tokens.
const BOT_SESSION_TTL_MS = 10 * 60 * 1000;      // 10 minutes
const BOT_SESSION_MAX = 5000;
const _botSessions = new Map();                 // token -> {licenseKey, product, scope, exp}

function _pruneBotSessions() {
  const now = Date.now();
  for (const [t, sess] of _botSessions) if (sess.exp <= now) _botSessions.delete(t);
  if (_botSessions.size > BOT_SESSION_MAX) {
    const oldest = [..._botSessions.entries()].sort((a, b) => a[1].exp - b[1].exp);
    for (let i = 0; i < oldest.length / 2; i++) _botSessions.delete(oldest[i][0]);
  }
}

// Scopes are explicit and disjoint. A token issued to READ configuration must
// not be able to WRITE it: the configuration decides RISK_PER_TRADE, the
// broker environment and PAPER_TRADING, so a read path compromise must not
// become a write path compromise.
const SCOPE_READ = 'bot:config:read';
const SCOPE_WRITE = 'bot:config:write';
const _VALID_SCOPES = new Set([SCOPE_READ, SCOPE_WRITE]);

function _issueBotSession(licenseKey, product, scope = SCOPE_READ) {
  if (!_VALID_SCOPES.has(scope)) throw new Error('unknown scope');
  _pruneBotSessions();
  const token = crypto.randomBytes(32).toString('base64url');   // 256 bits
  _botSessions.set(token, {
    licenseKey, product, scope,
    exp: Date.now() + BOT_SESSION_TTL_MS,
  });
  return token;
}

// Returns the session, or null. Scope is checked here rather than at each
// call site so a new protected route cannot forget to check it.
function _botSession(req, requiredScope) {
  const auth = String((req.get && req.get('authorization')) || '');
  if (!/^Bearer /i.test(auth)) return null;
  const token = auth.slice(7).trim();
  if (!token) return null;
  const sess = _botSessions.get(token);
  if (!sess || sess.exp <= Date.now()) { _botSessions.delete(token); return null; }
  if (requiredScope && sess.scope !== requiredScope) return null;
  return sess;
}

function _revokeBotSessionsFor(licenseKey) {
  for (const [t, sess] of _botSessions) if (sess.licenseKey === licenseKey) _botSessions.delete(t);
}

// POST /api/bot-session  { licenseKey }  -> { token, expiresIn, scope }
app.post('/api/bot-session', _authLimiter, async (req, res) => {
  const key = String((req.body && req.body.licenseKey) || '').trim();
  if (!key) return res.status(400).json({ error: 'licenseKey required' });
  if (!supabase) return res.status(503).json({ error: 'Service unavailable.' });

  // Check the HMAC before touching the database: a key that was never minted
  // here should cost an attacker a rejection, not a query.
  const hm = verifyLicenseKeyHmac(key);
  if (!hm.valid) return res.status(403).json({ error: 'Invalid or inactive licence.' });

  let lic = null;
  try {
    const r = await supabase.from('licenses')
      .select('active, product, expires_at, revoked_at')
      .eq('key', key).single();
    lic = r.data;
  } catch (e) {
    // Fail CLOSED. A database that cannot answer is not permission to proceed.
    console.error('[BOT-SESSION] licence lookup failed', _errId(e));
    return res.status(503).json({ error: 'Service unavailable. Try again shortly.' });
  }

  // One message for every rejection reason. "expired" vs "revoked" vs "no such
  // licence" tells someone probing which keys exist.
  const now = Date.now();
  const ok = lic && lic.active === true
    && !lic.revoked_at
    && (!lic.expires_at || new Date(lic.expires_at).getTime() > now)
    && (!lic.product || !hm.product || lic.product === hm.product);
  if (!ok) return res.status(403).json({ error: 'Invalid or inactive licence.' });

  // The caller asks for one scope and gets exactly that one. Defaulting to
  // read means a client that forgets to ask cannot accidentally hold write.
  const wanted = String((req.body && req.body.scope) || SCOPE_READ);
  if (!_VALID_SCOPES.has(wanted)) {
    return res.status(400).json({ error: 'Unknown scope requested.' });
  }

  const token = _issueBotSession(key, hm.product, wanted);
  res.set('Cache-Control', 'no-store');
  res.json({
    success: true, token, scope: wanted,
    expiresIn: Math.floor(BOT_SESSION_TTL_MS / 1000),
    licenceFormat: hm.legacy ? 'legacy' : 'current',
  });
});

// GET /api/bot-config  — Authorization: Bearer <bot-session token>
app.get('/api/bot-config', async (req, res) => {
  // A licence key in the URL is refused rather than ignored: the request has
  // already written it into whatever logs sit in front of this service, and
  // the operator should learn that from a failure.
  if (req.query.key) {
    return res.status(401).json({
      error: 'A licence key in the URL is not accepted.',
      code: 'LICENCE_IN_URL',
      detail: 'POST {"licenseKey":"..."} to /api/bot-session and send the returned token as Authorization: Bearer <token>.',
    });
  }
  const sess = _botSession(req, SCOPE_READ);
  if (!sess) return res.status(401).json({ error: 'Authorization failed.' });
  if (!supabase) return res.status(503).json({ error: 'Service unavailable.' });

  let row = null;
  try {
    const r = await supabase.from('bot_configs').select('config')
      .eq('license_key', sess.licenseKey).single();
    row = r.data;
    if (r.error && r.error.code !== 'PGRST116') throw r.error;
  } catch (e) {
    console.error('[BOT-CONFIG] read failed', _errId(e));
    return res.status(503).json({ error: 'Service unavailable. Try again shortly.' });
  }
  if (!row) {
    return res.status(404).json({ error: 'No configuration saved for this licence yet.' });
  }

  let decoded;
  try {
    decoded = decryptBotConfig(row.config);
  } catch (e) {
    // Never surface the cryptographic detail. A tag failure and a malformed
    // record must look identical from outside, or the endpoint becomes an
    // oracle. The correlation id is how the operator finds the real reason.
    const id = _errId(e);
    console.error(`[BOT-CONFIG] decrypt failed for a licence (id ${id})`);
    return res.status(500).json({ error: 'Configuration unavailable.', id });
  }

  // Migrate a legacy CBC row to GCM the first time it is read, so the
  // unauthenticated format disappears through use rather than through a
  // migration nobody runs.
  if (decoded.legacy) {
    try {
      await supabase.from('bot_configs').upsert(
        { license_key: sess.licenseKey, config: encryptBotConfig(decoded.config),
          updated_at: new Date().toISOString() },
        { onConflict: 'license_key' });
      console.log('[BOT-CONFIG] migrated one row from CBC to GCM');
    } catch (e) {
      // Serving the config still works; the row migrates on a later read.
      console.error('[BOT-CONFIG] migration write failed', _errId(e));
    }
  }

  // Least privilege on the way out: only the keys the bot can actually apply.
  const filtered = _filterBotConfig(decoded.config);
  if (filtered === null) {
    return res.status(503).json({ error: 'Configuration unavailable.' });
  }

  res.set('Cache-Control', 'no-store');
  res.json({ success: true, config: filtered });
});

// ════════════════════════════════════════
// RAILWAY AUTO-DEPLOY — client provides their Railway token,
// we create project + service + variables + deploy for them.
// ════════════════════════════════════════
// TRUST MODEL, stated because this endpoint is unusual.
//
// The Railway token belongs to the CALLER and is used to create resources in
// THEIR Railway account — so this service never needs to own it, and it is
// never stored or logged. What it must check is the LICENCE, because the key
// supplied here is written into the deployed service as LICENSE_KEY: it is the
// entitlement the bot will present. It was not checked at all, so anyone could
// deploy a bot carrying an invented one.
//
// A licence is not proof of identity for anything else. This endpoint deploys
// the caller's own bot into the caller's own account with the caller's own
// token, and grants nothing beyond that.
app.post('/api/railway-deploy', _authLimiter, async (req, res) => {
  const { railwayToken, licenseKey, product } = req.body || {};
  if (!railwayToken || !licenseKey) return res.status(400).json({ error: 'railwayToken and licenseKey required' });

  // Check the HMAC before touching either API: a key that was never minted
  // here should cost a rejection, not a round trip.
  if (!verifyLicenseKeyHmac(licenseKey).valid) {
    return res.status(403).json({ error: 'Invalid or inactive licence.' });
  }
  if (!supabase) return res.status(503).json({ error: 'Service unavailable.' });
  let lic = null;
  try {
    const r = await supabase.from('licenses')
      .select('active, revoked_at, expires_at')
      .eq('key', licenseKey).eq('active', true).single();
    lic = r.data;
  } catch (e) {
    // Fail closed: a database that cannot answer is not permission to deploy.
    console.error('[RAILWAY-DEPLOY] licence lookup failed', _errId(e));
    return res.status(503).json({ error: 'Service unavailable. Try again shortly.' });
  }
  const licenceOk = lic && !lic.revoked_at
    && (!lic.expires_at || new Date(lic.expires_at).getTime() > Date.now());
  // One message for every rejection reason, so probing cannot map which keys
  // exist, which are expired and which were revoked.
  if (!licenceOk) return res.status(403).json({ error: 'Invalid or inactive licence.' });

  const RAILWAY_API = 'https://backboard.railway.com/graphql/v2';
  // One image. The apex-trade-bot image was the retired crypto product; it is
  // no longer built or published, so defaulting an unknown `product` to it
  // would deploy an image that does not exist.
  if (product && product !== 'apex-forex') {
    return res.status(400).json({ error: 'Unknown product — this deploys the Forex bot only.' });
  }
  const image = 'ghcr.io/alexgabriel225sefu-dotcom/apex-forex-bot:latest';
  const projectName = 'apex-forex-bot';

  async function gql(query, variables) {
    const r = await fetch(RAILWAY_API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${railwayToken}` },
      body: JSON.stringify({ query, variables }),
    });
    const t = await r.text();
    try { return JSON.parse(t); } catch { return { parseError: t.slice(0, 500) }; }
  }

  try {
    // 0) Validate token + get teamId (needed for team Railway accounts)
    const meRes = await gql(`query{ me{ id teams{ edges{ node{ id } } } } }`, {});
    const userId = meRes?.data?.me?.id;
    if (!userId) return res.status(400).json({ error: 'That Railway token was not accepted. Generate one at railway.com/account/tokens.', id: _errId(new Error('railway: me query returned no user')) });
    const teamId = meRes?.data?.me?.teams?.edges?.[0]?.node?.id;

    // 1) Create project (include teamId if team account)
    const projInput = teamId ? { name: projectName, teamId } : { name: projectName };
    const proj = await gql(
      `mutation($input:ProjectCreateInput!){ projectCreate(input:$input){ id } }`,
      { input: projInput }
    );
    const projectId = proj?.data?.projectCreate?.id;
    if (!projectId) return res.status(500).json({ error: 'Could not create the Railway project.', id: _errId(new Error('railway: projectCreate returned no id')) });

    // 1b) Fetch environment ID separately (Railway does not return it inline at creation)
    const envRes = await gql(
      `query($id:String!){ project(id:$id){ environments{ edges{ node{ id name } } } } }`,
      { id: projectId }
    );
    const envId = envRes?.data?.project?.environments?.edges?.[0]?.node?.id;
    if (!envId) return res.status(500).json({ error: 'Could not read the Railway environment.', id: _errId(new Error('railway: environment query returned no id')) });

    // 2) Create service (name only — Docker image set separately via serviceInstanceUpdate)
    const svc = await gql(
      `mutation($projectId:String!,$input:ServiceCreateInput!){ serviceCreate(projectId:$projectId, input:$input){ id } }`,
      { projectId, input: { name: projectName } }
    );
    const serviceId = svc?.data?.serviceCreate?.id;
    if (!serviceId) return res.status(500).json({ error: 'Could not create the Railway service.', id: _errId(new Error('railway: serviceCreate returned no id')) });

    // 3) Set Docker image via serviceInstanceUpdate
    await gql(
      `mutation($serviceId:String!,$environmentId:String!,$input:ServiceInstanceUpdateInput!){ serviceInstanceUpdate(serviceId:$serviceId, environmentId:$environmentId, input:$input) }`,
      { serviceId, environmentId: envId, input: { dockerImage: image } }
    );

    // 4) Set variables
    const vars = [
      { name: 'LICENSE_KEY', value: licenseKey },
      { name: 'PORT', value: '3000' },
      { name: 'PAPER_TRADING', value: 'true' },
    ];
    for (const v of vars) {
      await gql(`mutation($input:VariableUpsertInput!){ variableUpsert(input:$input) }`,
        { input: { projectId, environmentId: envId, serviceId, name: v.name, value: v.value } });
    }

    // 5) Create public domain
    await gql(`mutation($input:ServiceDomainCreateInput!){ serviceDomainCreate(input:$input){ domain } }`,
      { input: { environmentId: envId, serviceId, targetPort: 3000 } });

    // 6) Deploy
    await gql(`mutation($serviceId:String!,$environmentId:String!){ serviceInstanceDeploy(serviceId:$serviceId, environmentId:$environmentId) }`,
      { serviceId, environmentId: envId });

    res.json({ ok: true, projectId, serviceId, message: 'Bot deployed! Check Railway dashboard for your URL in ~2 minutes.' });
  } catch (e) {
    // e.message can carry the upstream GraphQL body, and this route holds the
    // caller's Railway token in scope — an exception raised anywhere inside it
    // is the wrong thing to hand back.
    res.status(500).json({ error: 'Deploy failed.', id: _errId(e) });
  }
});


// ════════════════════════════════════════
// SOCIAL MEDIA INTEGRATIONS — Facebook / Instagram (Meta Graph API) + TikTok
// ════════════════════════════════════════
// Legit, official-API-only automation: scheduled/manual posting to Alex's own
// Page/Business accounts, and auto-reply to inbound DMs on Facebook/Instagram.
// Deliberately does NOT do outbound cold-DM/mass-messaging — that violates
// every platform's ToS and gets accounts banned. See social_accounts,
// social_posts, social_dm_log tables (Supabase).
//
// Required env vars (set in Render once the Meta/TikTok apps exist):
//   META_APP_ID, META_APP_SECRET, META_PAGE_ACCESS_TOKEN, META_PAGE_ID,
//   META_IG_BUSINESS_ID, META_WEBHOOK_VERIFY_TOKEN (any string you pick)
//   TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET, TIKTOK_REDIRECT_URI
// Admin endpoints are protected by the owner secret (BOT_EMAIL_SECRET),
// sent as the X-Owner-Secret header. A ?secret= query is refused: the
// licence-signing key is derived from that value, so a URL copy of it is a
// copy in every proxy log. See _ownerSecretOk.

const _AUTO_REPLY_TEXT = "Hey! Thanks for reaching out 🙌 We're running a free Apex Trading Bot demo for the first testers — no cost, no risk (demo account only). Want in? Reply here and I'll get you set up.";

// ── Facebook/Instagram: post to the Page or IG Business account ──
async function _metaPost(platform, content, mediaUrl) {
  const token = process.env.META_PAGE_ACCESS_TOKEN;
  if (!token) throw new Error('META_PAGE_ACCESS_TOKEN not configured');
  if (platform === 'facebook') {
    const pageId = process.env.META_PAGE_ID;
    if (!pageId) throw new Error('META_PAGE_ID not configured');
    const endpoint = mediaUrl
      ? `https://graph.facebook.com/v20.0/${pageId}/photos`
      : `https://graph.facebook.com/v20.0/${pageId}/feed`;
    const body = mediaUrl
      ? { url: mediaUrl, caption: content, access_token: token }
      : { message: content, access_token: token };
    const r = await fetch(endpoint, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const data = await r.json();
    if (data.error) throw new Error(data.error.message || 'Facebook post failed');
    return data.post_id || data.id;
  }
  if (platform === 'instagram') {
    const igId = process.env.META_IG_BUSINESS_ID;
    if (!igId) throw new Error('META_IG_BUSINESS_ID not configured');
    if (!mediaUrl) throw new Error('Instagram posts require an image/video URL (media_url)');
    // Two-step: create a media container, then publish it.
    const createR = await fetch(`https://graph.facebook.com/v20.0/${igId}/media`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ image_url: mediaUrl, caption: content || '', access_token: token }),
    });
    const created = await createR.json();
    if (created.error) throw new Error(created.error.message || 'IG media container failed');
    const pubR = await fetch(`https://graph.facebook.com/v20.0/${igId}/media_publish`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ creation_id: created.id, access_token: token }),
    });
    const pub = await pubR.json();
    if (pub.error) throw new Error(pub.error.message || 'IG publish failed');
    return pub.id;
  }
  throw new Error('Unknown platform: ' + platform);
}

// POST /api/admin/social/post — { platform: 'facebook'|'instagram', content, media_url? }
app.post('/api/admin/social/post', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  const { platform, content, media_url } = req.body || {};
  if (!['facebook', 'instagram'].includes(platform)) return res.status(400).json({ error: "platform must be 'facebook' or 'instagram'" });
  let postRow = null;
  try {
    if (supabase) {
      const { data } = await supabase.from('social_posts').insert([{ platform, content, media_url: media_url || null, status: 'queued' }]).select().single();
      postRow = data;
    }
    const externalId = await _metaPost(platform, content, media_url);
    if (supabase && postRow) {
      await supabase.from('social_posts').update({ status: 'posted', external_post_id: externalId, posted_at: new Date().toISOString() }).eq('id', postRow.id);
    }
    res.json({ ok: true, external_post_id: externalId });
  } catch (e) {
    if (supabase && postRow) await supabase.from('social_posts').update({ status: 'failed', error: e.message }).eq('id', postRow.id);
    res.status(500).json({ error: 'Request failed.', id: _errId(e) });
  }
});

// ── Meta webhook: verification handshake + inbound DM auto-reply ──
// GET is Meta's one-time subscription verification (hub.challenge echo).
app.get('/webhooks/meta', (req, res) => {
  const mode = req.query['hub.mode'];
  const token = req.query['hub.verify_token'];
  const challenge = req.query['hub.challenge'];
  // An unset token must refuse: `undefined === undefined` is true, so with the
  // variable missing a request with no token used to pass.
  const expected = process.env.META_WEBHOOK_VERIFY_TOKEN || '';
  if (expected && mode === 'subscribe' && typeof token === 'string' && _safeEq(token, expected)) {
    // Meta sends a number. Anything else is not reflected, and what is echoed
    // goes out as text/plain so a browser never renders it.
    if (typeof challenge !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(challenge)) return res.sendStatus(400);
    return res.status(200).type('text/plain').send(challenge);
  }
  res.sendStatus(403);
});

// POST carries real events (messages, comments). Signature-verified so only
// Meta can trigger auto-replies — mirrors the payment webhook's
// approach (HMAC over the raw body, compared to the header Meta sends).
function _metaVerifySignature(req) {
  const sig = req.headers['x-hub-signature-256'];
  const secret = process.env.META_APP_SECRET;
  if (!sig || !secret || !req.rawBody) return false;
  const expected = 'sha256=' + crypto.createHmac('sha256', secret).update(req.rawBody).digest('hex');
  try { return crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(expected)); } catch (e) { return false; }
}

app.post('/webhooks/meta', async (req, res) => {
  if (!_metaVerifySignature(req)) return res.sendStatus(401);
  res.sendStatus(200); // ack immediately — Meta retries on timeout/non-200
  try {
    const entries = (req.body && req.body.entry) || [];
    for (const entry of entries) {
      const messaging = entry.messaging || [];
      for (const evt of messaging) {
        const senderId = evt.sender && evt.sender.id;
        const text = evt.message && evt.message.text;
        if (!senderId || !text) continue;
        const platform = entry.messaging_product === 'instagram' || req.body.object === 'instagram' ? 'instagram' : 'facebook';
        const token = process.env.META_PAGE_ACCESS_TOKEN;
        try {
          await fetch(`https://graph.facebook.com/v20.0/me/messages?access_token=${token}`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ recipient: { id: senderId }, message: { text: _AUTO_REPLY_TEXT } }),
          });
          if (supabase) await supabase.from('social_dm_log').insert([{ platform, sender_id: senderId, message_text: text, reply_text: _AUTO_REPLY_TEXT }]);
        } catch (e) { console.error('[Meta webhook] auto-reply failed:', e.message); }
      }
    }
  } catch (e) { console.error('[Meta webhook] processing error:', e.message); }
});

// ── TikTok: OAuth connect + Content Posting API ──
// TikTok requires a real OAuth2 authorization-code flow (no manual long-lived
// token like Meta's Graph API Explorer) — Alex opens /auth/tiktok/start once,
// approves, and the token lands in social_accounts.
// The `state` is the proof that a callback belongs to a flow THIS server started.
// It is random, kept in memory, valid for ten minutes and spent on first use.
// (A restart or a second instance forgets it, and the failure is a refused
// connect, never an accepted one.)
const _tiktokStates = new Map();   // state -> expiry (ms since epoch)
const _TIKTOK_STATE_TTL_MS = 10 * 60 * 1000;
const _TIKTOK_STATE_MAX = 100;
function _tiktokIssueState() {
  const now = Date.now();
  for (const [k, exp] of _tiktokStates) if (exp <= now) _tiktokStates.delete(k);
  while (_tiktokStates.size >= _TIKTOK_STATE_MAX) _tiktokStates.delete(_tiktokStates.keys().next().value);
  const state = crypto.randomBytes(16).toString('hex');
  _tiktokStates.set(state, now + _TIKTOK_STATE_TTL_MS);
  return state;
}
function _tiktokConsumeState(state) {
  if (typeof state !== 'string' || !/^[0-9a-f]{32}$/.test(state)) return false;
  const exp = _tiktokStates.get(state);
  _tiktokStates.delete(state);                 // spent whether or not it was still valid
  return typeof exp === 'number' && exp > Date.now();
}

// Starting the flow needs the owner secret (header only). A browser tab cannot
// send that header, so this answers with the TikTok URL as JSON: fetch it with
//   curl -H "X-Owner-Secret: $BOT_EMAIL_SECRET" https://<host>/auth/tiktok/start
// and open the `url` it returns in the browser where you approve.
app.get('/auth/tiktok/start', (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  const clientKey = process.env.TIKTOK_CLIENT_KEY;
  const redirectUri = process.env.TIKTOK_REDIRECT_URI;
  if (!clientKey || !redirectUri) return res.status(500).json({ error: 'TikTok not configured' });
  const state = _tiktokIssueState();
  const url = `https://www.tiktok.com/v2/auth/authorize/?client_key=${encodeURIComponent(clientKey)}&scope=video.publish,video.upload&response_type=code&redirect_uri=${encodeURIComponent(redirectUri)}&state=${state}`;
  res.json({ url });
});

app.get('/auth/tiktok/callback', _webhookLimiter, async (req, res) => {
  const { code, state } = req.query;
  if (!code) return res.status(400).send('Missing code');
  // Checked before anything is sent to TikTok: no issued state, no token exchange.
  if (!_tiktokConsumeState(state)) return res.status(400).send('Invalid or expired state. Start again.');
  try {
    const r = await fetch('https://open.tiktokapis.com/v2/oauth/token/', {
      method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        client_key: process.env.TIKTOK_CLIENT_KEY,
        client_secret: process.env.TIKTOK_CLIENT_SECRET,
        code: String(code),
        grant_type: 'authorization_code',
        redirect_uri: process.env.TIKTOK_REDIRECT_URI,
      }),
    });
    const data = await r.json();
    if (data.error) {
      console.error('[TikTok] token exchange refused:', String(data.error).slice(0, 80));
      return res.status(502).send('TikTok auth failed.');
    }
    if (supabase) {
      await supabase.from('social_accounts').upsert([{
        platform: 'tiktok', account_id: data.open_id,
        access_token: data.access_token,
        token_expires_at: new Date(Date.now() + (data.expires_in || 0) * 1000).toISOString(),
      }], { onConflict: 'platform,account_id' });
    }
    res.send('TikTok connected! You can close this tab.');
  } catch (e) { res.status(500).send('TikTok auth error. Ref: ' + _errId(e)); }
});

// POST /api/admin/social/tiktok/post — { content } — posts a text-caption video
// draft is NOT supported here (needs a video file upload, not just a URL, per
// TikTok's Content Posting API) — this posts via PULL_FROM_URL for a hosted
// video file. { video_url, content }
app.post('/api/admin/social/tiktok/post', async (req, res) => {
  if (!_ownerSecretOk(req)) return _denyOwner(req, res);
  const { video_url, content } = req.body || {};
  if (!video_url) return res.status(400).json({ error: 'video_url is required (TikTok posts video, not text/images)' });
  let postRow = null;
  try {
    if (!supabase) return res.status(500).json({ error: 'Supabase not configured' });
    const { data: acct } = await supabase.from('social_accounts').select('access_token').eq('platform', 'tiktok').order('connected_at', { ascending: false }).limit(1).maybeSingle();
    if (!acct) return res.status(400).json({ error: 'No TikTok account connected — visit /auth/tiktok/start first' });
    const { data } = await supabase.from('social_posts').insert([{ platform: 'tiktok', content, media_url: video_url, status: 'queued' }]).select().single();
    postRow = data;
    const r = await fetch('https://open.tiktokapis.com/v2/post/publish/video/init/', {
      method: 'POST',
      headers: { 'Authorization': `Bearer ${acct.access_token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        post_info: { title: content || '', privacy_level: 'SELF_ONLY' },
        source_info: { source: 'PULL_FROM_URL', video_url },
      }),
    });
    const result = await r.json();
    if (result.error && result.error.code !== 'ok') throw new Error(result.error.message || 'TikTok post init failed');
    const publishId = result.data && result.data.publish_id;
    await supabase.from('social_posts').update({ status: 'posted', external_post_id: publishId, posted_at: new Date().toISOString() }).eq('id', postRow.id);
    res.json({ ok: true, publish_id: publishId, note: 'privacy_level is SELF_ONLY (TikTok default for unaudited apps) — switch to PUBLIC_TO_EVERYONE once your app passes Content Posting API review.' });
  } catch (e) {
    if (supabase && postRow) await supabase.from('social_posts').update({ status: 'failed', error: e.message }).eq('id', postRow.id);
    res.status(500).json({ error: 'Request failed.', id: _errId(e) });
  }
});

// ════════════════════════════════════════
// CATCH-ALL 404  (must be after ALL routes)
// ════════════════════════════════════════
app.use((req, res) => {
  res.status(404).json({ error: 'route not found', path: req.path, method: req.method });
});

// GLOBAL ERROR HANDLER — catches any unhandled async throws
app.use((err, req, res, next) => {
  console.error('EXPRESS ERROR:', err.stack || err.message || err);
  if (res.headersSent) return next(err);
  res.status(500).json({ error: 'Internal server error' });
});

// ════════════════════════════════════════
// START SERVER
// ════════════════════════════════════════
// Exported so the security tests can exercise the licence and configuration
// primitives directly instead of re-implementing them — a test that carries
// its own copy of the crypto proves only that the copy works.
module.exports = {
  app,
  _internal: {
    generateForexKey, verifyLicenseKeyHmac,
    encryptBotConfig, decryptBotConfig,
    _issueBotSession, _botSession, _revokeBotSessionsFor,
    assertPublicHttpUrl, _isPublicIp,
    _ownerSecretOk, _ownerSecretPresentInUrl,
    _maskLicence, _maskEmail,
    _newAccessCode, _renderReplyHtml, _plainEmailAddress, _emailRelayAllowed, _publicOnlyLookup,
    _filterBotConfig, _BOT_CONFIG_FIELDS,
    _stripe: stripe,
    _processStripeEvent,
    _claimStripeFulfillment,
    _resetStripeClaims: () => _stripeClaims.clear(),
    SCOPE_READ, SCOPE_WRITE,
    BOT_SESSION_TTL_MS,
  },
};

// APEX_NO_LISTEN lets a test require this file without binding a port or
// firing the self-test request. It is checked here and nowhere else, so it
// cannot affect how the service behaves when it IS listening.
const PORT = process.env.PORT || 3000;
if (process.env.APEX_NO_LISTEN === 'true') {
  console.log('APEX_NO_LISTEN=true — routes registered, not listening.');
} else
app.listen(PORT, '0.0.0.0', () => {
  console.log(`Blueprint Studio server running on port ${PORT} (0.0.0.0)`);
  addLog('Server started', 'system', 'success');
  // Self-test so we can see in Render logs if routes work
  fetch(`http://localhost:${PORT}/ping`)
    .then(r => r.json())
    .then(d => console.log('SELF-TEST OK:', JSON.stringify(d)))
    .catch(e => console.error('SELF-TEST FAIL:', e.message));
});
