# Authorization for a defensive self-audit of Apex4Traders

Complete this form before any network scan. Copy it to `security-audits/<run-id>/AUTHORIZATION.md`.

- **Date (Europe/Bucharest):**
- **Authorized by (owner name):**
- **Organization / product:** Apex4Traders
- **Purpose:** defensive self-assessment and hardening of systems I own, not exploitation of third parties

## In-scope assets

The scripts will still refuse any host that is not `apex4traders.com` or a subdomain of it.

- [ ] `apex4traders.com`
- [ ] `www.apex4traders.com`
- [ ] Other confirmed subdomains of `apex4traders.com` (name them):
- [ ] Local repository path:

## Out-of-scope assets (do not test)

- Stripe, Supabase, Render, cTrader/Spotware, and other vendor infrastructure
- Customer accounts and production data (except a named test tenant, if any)
- Any domain I do not own

Extras:

## Mode

- [ ] `passive` (default): TLS/headers, passive discovery, local CVE/secret-presence scans, source review
- [ ] `active-safe`: also OWASP ZAP baseline and other non-destructive, rate-limited scanners
- [ ] `authenticated`: also logged-in checks with the test account named below

## Test account (authenticated mode only)

- Username or email of a **disposable test** account:
- Environment: staging / demo / production test tenant (circle one)
- Do not store the password in this file. Provide a cookie or header file to the script if a logged-in GET is required.

## Constraints

- Rate-limited, non-destructive testing only
- Stop on WAF / 429 / instability
- No exploit payloads, no live trading, no real charges, no secret values in the report
- Authorization ends: __________________ (default: end of today, Europe/Bucharest)

## Confirmation

I confirm I own or am authorized to test the in-scope Apex4Traders assets, and I approve this run in the mode checked above.

Signature / typed name:

Date:
