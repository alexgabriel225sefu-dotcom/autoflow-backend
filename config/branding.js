'use strict';

/**
 * White-label tenant branding resolution.
 *
 * Each tenant is a JSON record in config/tenants/*.json (or supplied inline
 * below for the default/demo presets). A tenant is matched by `custom_domains`
 * against the request's Host header, or by `?brand=<slug>` for a live preview
 * link brokers can be sent before they own a domain.
 *
 * TENANT_CONFIG_JSON lets one tenant's record be overridden per-deployment
 * (e.g. a broker's logo_url or support_email changed without a redeploy)
 * without touching the files checked into the repo.
 *
 * No match, no query param, or an invalid override: the default Apex4Traders
 * record below — unchanged from the product's existing branding.
 */

const fs = require('fs');
const path = require('path');

const DEFAULT_TENANT = Object.freeze({
  tenant_id: 'default',
  brand_name: 'Apex4Traders',
  logo_url: '/og-image.png',
  primary_color: '#B21E35',
  accent_color: '#D62B45',
  support_email: 'support@aicashsystem.space',
  custom_domains: ['aicashsystem.space', 'www.aicashsystem.space', 'aicashsystem.onrender.com'],
  default_broker_platform: 'ctrader',
  hide_apex_footer: false,
});

const TENANTS_DIR = path.join(__dirname, 'tenants');

// Keys a tenant record may set. Anything else in a JSON file or an env
// override is dropped rather than merged, so a tenant file can never smuggle
// a new field into the sanitized /api/branding response.
const TENANT_FIELDS = [
  'tenant_id', 'brand_name', 'logo_url', 'primary_color', 'accent_color',
  'support_email', 'custom_domains', 'default_broker_platform', 'hide_apex_footer',
];

function _loadTenantFiles() {
  let names;
  try {
    names = fs.readdirSync(TENANTS_DIR).filter((n) => n.endsWith('.json'));
  } catch (_) {
    return [];
  }
  const tenants = [];
  for (const name of names) {
    try {
      const raw = fs.readFileSync(path.join(TENANTS_DIR, name), 'utf8');
      const parsed = JSON.parse(raw);
      tenants.push(parsed);
    } catch (e) {
      console.error(`[branding] skipping unreadable tenant file ${name}:`, e.message);
    }
  }
  return tenants;
}

function _applyEnvOverrides(tenants) {
  // WHITE_LABEL_TENANT_OVERRIDES is a JSON object keyed by tenant_id, each
  // value a partial record merged over the matching file-backed tenant.
  const raw = process.env.WHITE_LABEL_TENANT_OVERRIDES;
  if (!raw) return tenants;
  let overrides;
  try {
    overrides = JSON.parse(raw);
  } catch (e) {
    console.error('[branding] WHITE_LABEL_TENANT_OVERRIDES is not valid JSON, ignoring:', e.message);
    return tenants;
  }
  if (!overrides || typeof overrides !== 'object') return tenants;
  return tenants.map((t) => {
    const o = overrides[t.tenant_id];
    if (!o || typeof o !== 'object') return t;
    return { ...t, ...o };
  });
}

function _pick(record) {
  const out = {};
  for (const key of TENANT_FIELDS) {
    if (Object.prototype.hasOwnProperty.call(record, key)) out[key] = record[key];
  }
  return out;
}

function _listTenants() {
  const fromFiles = _loadTenantFiles().map(_pick);
  const withOverrides = _applyEnvOverrides(fromFiles);
  return [DEFAULT_TENANT, ...withOverrides];
}

// ── Sanitization ─────────────────────────────────────────────────────────
// A tenant record ultimately comes from a config file a non-developer may
// edit (onboarding a broker), so every field the browser renders or links to
// is validated before it leaves resolveBranding. Anything invalid falls back
// to the default tenant's value rather than being passed through.

const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;

function _sanitizeColor(value, fallback) {
  return typeof value === 'string' && HEX_COLOR_RE.test(value.trim()) ? value.trim() : fallback;
}

function _sanitizeUrl(value, fallback) {
  if (typeof value !== 'string' || !value.trim()) return fallback;
  const v = value.trim();
  if (v.startsWith('/')) return v; // same-origin relative path, always safe
  try {
    const u = new URL(v);
    if (u.protocol !== 'https:' && u.protocol !== 'http:') return fallback;
    return u.toString();
  } catch (_) {
    return fallback;
  }
}

function _sanitizeEmail(value, fallback) {
  // Deliberately simple: this is a display/mailto value, not an SMTP
  // envelope, so it only has to reject XSS-unsafe input (quotes, angle
  // brackets, whitespace) rather than fully validate RFC 5322.
  if (typeof value !== 'string') return fallback;
  const v = value.trim();
  if (!/^[^\s<>"'`]+@[^\s<>"'`]+\.[^\s<>"'`]+$/.test(v)) return fallback;
  return v;
}

function _sanitizeText(value, fallback, maxLen = 80) {
  if (typeof value !== 'string' || !value.trim()) return fallback;
  const v = value.trim().slice(0, maxLen);
  // Strip anything that could break out of an HTML attribute/text node if a
  // caller ever interpolates this without escaping.
  if (/[<>"'`]/.test(v)) return fallback;
  return v;
}

function sanitizeBranding(record) {
  const d = DEFAULT_TENANT;
  return {
    tenant_id: _sanitizeText(record.tenant_id, d.tenant_id, 64),
    brand_name: _sanitizeText(record.brand_name, d.brand_name, 80),
    logo_url: _sanitizeUrl(record.logo_url, d.logo_url),
    primary_color: _sanitizeColor(record.primary_color, d.primary_color),
    accent_color: _sanitizeColor(record.accent_color, d.accent_color),
    support_email: _sanitizeEmail(record.support_email, d.support_email),
    default_broker_platform: _sanitizeText(record.default_broker_platform, d.default_broker_platform, 32),
    hide_apex_footer: record.hide_apex_footer === true,
  };
}

function _hostMatches(tenant, host) {
  if (!host || !Array.isArray(tenant.custom_domains)) return false;
  const h = String(host).toLowerCase().split(':')[0];
  return tenant.custom_domains.some((d) => typeof d === 'string' && d.toLowerCase() === h);
}

/**
 * Resolve the active tenant for a request.
 *
 * @param {object} opts
 * @param {string} [opts.host] - the request's Host header
 * @param {string} [opts.brandSlug] - the `?brand=` query param, for live demos
 * @returns {object} a sanitized, public-safe branding record (never throws)
 */
function resolveBranding({ host, brandSlug } = {}) {
  const tenants = _listTenants();

  if (brandSlug) {
    const slug = String(brandSlug).trim().toLowerCase();
    const bySlug = tenants.find((t) => String(t.tenant_id || '').toLowerCase() === slug);
    if (bySlug) return sanitizeBranding(bySlug);
    // Unknown ?brand= falls through to host/default rather than erroring —
    // a mistyped preview link should still render the site, just as itself.
  }

  const byHost = tenants.find((t) => t.tenant_id !== 'default' && _hostMatches(t, host));
  if (byHost) return sanitizeBranding(byHost);

  return sanitizeBranding(DEFAULT_TENANT);
}

module.exports = {
  resolveBranding,
  sanitizeBranding,
  DEFAULT_TENANT,
  TENANT_FIELDS,
  _listTenants,
};
