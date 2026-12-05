# Plan — defensive owner self-audit of Apex4Traders

**Default target (still requires authorization every run):** Apex4Traders.

- Public site: `https://www.apex4traders.com`
- Hardcoded ceiling: `apex4traders.com` and confirmed subdomains only
- Typical stack to review in the owner's repo and config (not by attacking vendors): web app, API (`/api/v1/`), Supabase/Postgres + RLS, Stripe billing/webhooks, cTrader integration, Render hosting

**Purpose:** find and fix weaknesses before attackers do, using standard open-source scanners in **read-only / non-destructive** mode.

**Not in scope:** exploitation, exploit proofs of concept, password spraying, denial of service, attacks on third-party services, live trading, real payments, or reading secret values.

## Modes

| Mode | When | What runs | Extra confirmation |
| --- | --- | --- | --- |
| `passive` (default) | First run, or anytime the owner has not opted in | Public TLS/header checks, passive asset discovery, local dependency/CVE and secret-*presence* scans, source review | Written authorization + allowlist |
| `active-safe` | Owner explicitly opts in | Rate-limited, non-destructive scanners (OWASP ZAP **baseline**, safe Nuclei tags) against confirmed hosts | `--i-confirm-active` |
| `authenticated` | Owner supplies a **dedicated test account** (staging/demo preferred) | Same as active-safe, plus logged-in read-only checks that do not mutate real customer or payment data | `--i-confirm-active` and a test cookie/header file, never a password on the command line |

If the owner asks for a "full pentest" or "try to break in," stay in `passive` until they pick a mode and confirm the allowlist. Do not escalate automatically.

## Pre-flight

1. Record the run id, date, mode, and confirmed hosts.
2. Copy [../templates/AUTHORIZATION.md](../templates/AUTHORIZATION.md) into `security-audits/<run-id>/AUTHORIZATION.md` and complete it.
3. Confirm out of scope: Stripe, Supabase management, Render dashboard, cTrader/Spotware, Google, email providers, third-party CDN origins, any domain the owner does not control.
4. Prefer staging or demo when the owner has confirmed that host. If only production is available, keep rate limits conservative.
5. Create `security-audits/<YYYYMMDD-HHMMSS>-<mode>/`. Do not commit it unless asked. Never write secret values into it.

Orchestrate with `scripts/run_scan.sh` and finish with `scripts/report.py`.

## Phases

### Phase 0 — Scope lock

Write down the confirmed hosts, URL prefixes, and in-scope repo. Note high-value assets: authentication, tenant isolation, billing/webhooks, the live-vs-demo trading boundary, and secrets handling. No network attack surface.

### Phase 1 — Asset discovery (own domain)

**Default:** [subfinder](https://github.com/projectdiscovery/subfinder) (passive), certificate-transparency lookup for `apex4traders.com`, `dig`/dnsx-style resolution, [httpx](https://github.com/projectdiscovery/httpx) GET/HEAD on **confirmed** hosts only.

**Opt-in:** Amass in passive mode; DNS brute force is usually unnecessary and must stay off production unless separately approved.

**Rule:** discovered names are candidates. Only confirmed hosts are scanned. Drop vendor CNAMEs.

### Phase 2 — TLS and HTTP security headers

**Default:** [testssl.sh](https://github.com/drwetter/testssl.sh), `curl -sI` / httpx header capture, [Nuclei](https://github.com/projectdiscovery/nuclei) with **safe tags only** (`ssl`, `headers`). Optional: sslyze.

**Never** enable Nuclei exploit, intrusive, or DoS tags. Rate-limit everything.

### Phase 3 — Dependency and CVE scan (local)

**Default, against the owner's checkout or owner-built images:** [Trivy](https://github.com/aquasecurity/trivy), [OSV-Scanner](https://github.com/google/osv-scanner), [Gitleaks](https://github.com/gitleaks/gitleaks) or Trivy secret (report path + secret *type* only). Optional: [Grype](https://github.com/anchore/grype).

Do not scan third-party registry images you do not own. Never print secret values.

### Phase 4 — OWASP Top 10 web checks (non-destructive)

Prefer source review plus safe scanners over probes that send attack payloads.

**Default in `active-safe`:** [OWASP ZAP](https://www.zaproxy.org/) **baseline** (`zap-baseline.py`); Nuclei tags `misconfig,exposures,headers,ssl` (still excluding exploit/intrusive/DoS).

**Opt-in:** [Nikto](https://github.com/sullo/nikto) (noisy); light nmap (`-Pn -sV --top-ports 100`, no exploit NSE) of a confirmed host; small-wordlist content discovery on staging. ZAP full/attack mode is not provided by the helpers and must not be used against production.

**Out of scope:** sqlmap in dump/file-write/OS-command modes, browser exploit packs, and any scanner whose purpose is to extract data or get a shell. If source review or a baseline scanner *suggests* injection, record the finding with route/file evidence and a fix. Do not "confirm" it with exploit payloads against production.

### Phase 5 — Authentication and session

**Default:** cookie flags (`Secure`, `HttpOnly`, `SameSite`), session lifetime, token storage (no tokens in URLs), password-reset / email-change / logout design, CSRF on cookie sessions, JWT/session validation, lockout *design* (do not password-spray), tenant binding in code.

**Opt-in `authenticated`:** one owner-provided test account; read-oriented checks only. No Hydra, no password lists, no OTP interception, no changes to real users, no live-trading enablement.

### Phase 6 — API checks

**Default:** route inventory from the repo (OpenAPI, `/api/v1/`); safe GET/HEAD/OPTIONS of public or documented health/docs endpoints; review authorization on billing, webhooks, admin, tenant data, and trading; confirm Stripe webhook signature verification, event allowlisting, and idempotency **in code**; CORS review.

**Opt-in, staging preferred:** OpenAPI-informed ZAP baseline or contract tests. Do not send injection payloads, oversized bodies, or forged billing events to production.

### Phase 7 — Supabase / RLS and Stripe configuration review

Source and configuration review only. Do not scan `*.supabase.co` management surfaces or Stripe's infrastructure.

**Supabase / Postgres:** RLS on tables with user or tenant data; `anon` / `authenticated` privileges; storage bucket policies; edge functions must not ship secrets to the client; service-role key remains server-only. Name leak *locations*, never print keys.

**Stripe:** webhook signature secret present as a config *reference*, allowed events, authorized idempotent fulfillment/refund paths, no client-side trust of price or entitlement, no live charges from the audit.

### Phase 8 — Findings report

`scripts/report.py` writes `REPORT.md` plus raw outputs in `raw/`. Each finding: ID, title, severity, asset, evidence (safe), impact, remediation, confidence/status. Include coverage (ran / skipped / failed) and rate-limit or WAF events. No working exploit instructions.

## Suggested run order

```
Phase 0  Scope lock
Phase 3  Local dependency / secret-presence scan
Phase 1  Passive asset discovery
Phase 2  TLS + headers
Phase 7  Supabase/RLS + Stripe source review
Phase 5  Auth/session source + header review
Phase 6  API inventory + safe public GETs
Phase 4  OWASP ZAP baseline        [requires active-safe confirmation]
Phase 8  Report
```

## Rate limits

- One scan process at a time against production.
- Conservative concurrency (about 5 requests per second or slower).
- Stop immediately on repeated 429, 503, WAF blocks, or unusual error spikes.
- No load tests or parallel full-port sweeps of production.

## Tool policy

**Default after authorization:** subfinder, crt.sh, dig, httpx (GET/HEAD on confirmed hosts), testssl.sh, curl header capture, Trivy, OSV-Scanner, Gitleaks (redacted), source review, OWASP ZAP **baseline** (in `active-safe` only).

**Opt-in:** Nikto, light nmap of confirmed hosts, authenticated read-only checks with a test account.

**Never:** Metasploit, exploit templates, sqlmap exfiltration/shell modes, Hydra, load testers, scanning hosts outside the ceiling or confirmed list, live order placement, or printing production secrets.
