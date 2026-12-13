# White-Label Tenant Branding

Apex4Traders can be re-branded per broker without a fork or a redeploy of
the frontend. A broker gets their own name, logo, brand colors and support
address, either on their own domain or on an instant preview link you can
send them before any DNS work exists.

The default — no tenant matches — is the unchanged Apex4Traders branding.
Nothing about the product's own domain or styling changes because this
feature exists.

## How it works

1. **Backend** (`config/branding.js`, mounted at `GET /api/branding` in
   `server.js`): resolves the active tenant by the request's `Host` header,
   or by a `?brand=<slug>` query param, and returns a sanitized JSON record.
   Every color, URL, name and email in the response is validated before it
   leaves the server — an unknown or XSS-unsafe value in a tenant file falls
   back to the matching default field rather than being passed through.
2. **Frontend** (`web/src/components/brand/branding-provider.tsx`): fetches
   `/api/branding` once on load, forwarding the page's own `?brand=`
   parameter, and sets `--brand-primary` / `--brand-accent` as CSS custom
   properties on `<html>`. `useBranding()` exposes the resolved record (name,
   logo, support email, etc.) to any component.

## Onboarding a new white-label broker (under 5 minutes)

1. Copy an existing preset as a starting point:

   ```bash
   cp config/tenants/demo-broker.json config/tenants/<broker-slug>.json
   ```

2. Edit the new file:

   ```json
   {
     "tenant_id": "<broker-slug>",
     "brand_name": "Broker Display Name",
     "logo_url": "https://broker-cdn.example.com/logo.png",
     "primary_color": "#0E7490",
     "accent_color": "#0891B2",
     "support_email": "support@broker.example",
     "custom_domains": ["trading.broker.example"],
     "default_broker_platform": "ctrader",
     "hide_apex_footer": true
   }
   ```

   - `tenant_id` is the slug used in `?brand=<slug>` preview links. Keep it
     lowercase, short, and unique.
   - `custom_domains` lists every hostname (no scheme, no port) that should
     resolve to this tenant once the broker points DNS at the platform.
   - `primary_color` / `accent_color` must be hex colors (`#RGB` or
     `#RRGGBB`); anything else is rejected and the default color is served
     instead.
   - `logo_url` must be an `https://` (or same-origin `/relative`) URL.
     `javascript:` / `data:` URLs are rejected.
   - `hide_apex_footer: true` drops the "Powered by Apex4Traders" line for
     brokers who want to present the platform as fully their own.

3. Commit the file. No restart is required to pick up *most* broker
   onboarding changes to an already-deployed tenant file in dev, but a normal
   deploy is how a new file reaches production, same as any other code
   change.

4. **Send the broker a live preview before their domain is ready:**

   ```
   https://www.apex4traders.com/?brand=<broker-slug>
   ```

   This renders the whole site with their branding applied, with no DNS
   changes needed. It's the fastest way to demo the white-label offering to a
   prospective broker (e.g. VT Markets, ConnextFX) on a call.

5. Once the broker's domain points at the platform (their `custom_domains`
   entry resolves here), the branding applies automatically from the `Host`
   header — no `?brand=` needed.

## Overriding a tenant without touching the repo

Set `WHITE_LABEL_TENANT_OVERRIDES` as an environment variable: a JSON object
keyed by `tenant_id`, each value a partial record merged over the matching
file. Useful for rotating a broker's logo or support email on a live
deployment without a code change:

```bash
WHITE_LABEL_TENANT_OVERRIDES='{"<broker-slug>":{"support_email":"new-support@broker.example"}}'
```

Invalid JSON, or an override for a `tenant_id` that has no file, is ignored
(logged, not thrown) — a bad override never takes the branding endpoint down.

## Demo presets

`config/tenants/demo-broker.json` and `config/tenants/demo-connextfx.json`
are example tenants, clearly marked as demo presets, meant for showing a
prospective broker what their own white-label instance would look like. They
are not real tenants and resolve on no real domain.

## API reference

```
GET /api/branding
GET /api/branding?brand=<slug>
```

Public, read-only, unauthenticated. Returns:

```json
{
  "tenant_id": "default",
  "brand_name": "Apex4Traders",
  "logo_url": "/og-image.png",
  "primary_color": "#B21E35",
  "accent_color": "#D62B45",
  "support_email": "support@aicashsystem.space",
  "default_broker_platform": "ctrader",
  "hide_apex_footer": false
}
```
