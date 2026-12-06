#!/usr/bin/env bash
# Defensive, non-destructive scanner orchestrator for Apex4Traders.
# Default mode is passive. Needs no Anthropic or OpenAI API key.
# Refuses any host that is not apex4traders.com or a confirmed subdomain.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
export PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}"
ALLOWLIST_PY="$SCRIPT_DIR/allowlist.py"

MODE="passive"
AUDIT_DIR=""
REPO=""
TARGET_URL="https://www.apex4traders.com"
TARGET_DOMAIN="apex4traders.com"
DRY_RUN=0
PULL_IMAGES=0
CONFIRM_ACTIVE=0
OWN_ATTESTATION=0
ENABLE_NMAP=0
ENABLE_NIKTO=0
COOKIE_FILE=""
RATE_LIMIT=5
PHASE="all"
CONFIRM_HOSTS_CLI=()
CONFIRM_HOST_ARGS=()
CONFIRMED_FILE=""

usage() {
  cat <<'USAGE'
Usage: run_scan.sh [options]

Defensive self-audit of Apex4Traders. Default mode is passive.
Only apex4traders.com and confirmed subdomains may be targeted.
No Anthropic or OpenAI API key is used or required.

Options:
  --mode MODE              passive (default), active-safe, or authenticated
  --audit-dir DIR          Run output directory (required)
  --repo DIR               Local checkout for dependency / secret-presence scans
  --target-url URL         Default: https://www.apex4traders.com
  --phase NAME             preflight|discovery|tls|deps|web|nmap|nikto|report|all
  --confirm-host HOST      Add a confirmed subdomain of apex4traders.com (repeatable)
  --confirmed-file FILE    Extra confirmed hosts, one per line (default: DIR/confirmed-hosts.txt)
  --cookie-file FILE       Optional Cookie header file for authenticated GETs (never logged)
  --i-confirm-active       Required for active-safe or authenticated modes
  --i-own-apex4traders     Attest ownership if AUTHORIZATION.md is not yet in the run folder
                           (still required that the owner confirmed this in chat)
  --enable-nmap            Opt-in light service discovery of confirmed hosts (active modes)
  --enable-nikto           Opt-in Nikto (active modes; noisy)
  --rate-limit N           Requests per second for httpx/nuclei (default: 5)
  --pull                   Pull missing Docker images
  --dry-run                Print the plan; do not run scanners
  -h, --help               Show this help

Exit status: 0 ok, 1 usage/preflight error, 2 allowlist refusal, 3 tool failures (report still written).
USAGE
}

die() {
  local code="$1"
  shift
  printf 'ERROR: %s\n' "$*" >&2
  exit "$code"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode) MODE="${2:-}"; shift 2 ;;
    --audit-dir) AUDIT_DIR="${2:-}"; shift 2 ;;
    --repo) REPO="${2:-}"; shift 2 ;;
    --target-url) TARGET_URL="${2:-}"; shift 2 ;;
    --phase) PHASE="${2:-}"; shift 2 ;;
    --confirm-host)
      CONFIRM_HOSTS_CLI+=("$2")
      CONFIRM_HOST_ARGS+=(--confirm-host "$2")
      shift 2
      ;;
    --confirmed-file) CONFIRMED_FILE="${2:-}"; shift 2 ;;
    --cookie-file) COOKIE_FILE="${2:-}"; shift 2 ;;
    --i-confirm-active) CONFIRM_ACTIVE=1; shift ;;
    --i-own-apex4traders) OWN_ATTESTATION=1; shift ;;
    --enable-nmap) ENABLE_NMAP=1; shift ;;
    --enable-nikto) ENABLE_NIKTO=1; shift ;;
    --rate-limit) RATE_LIMIT="${2:-}"; shift 2 ;;
    --pull) PULL_IMAGES=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die 1 "Unknown option: $1" ;;
  esac
done

case "$MODE" in
  passive|active-safe|authenticated) ;;
  *) die 1 "Invalid --mode: $MODE (use passive, active-safe, or authenticated)" ;;
esac

case "$PHASE" in
  preflight|discovery|tls|deps|web|nmap|nikto|report|all) ;;
  *) die 1 "Invalid --phase: $PHASE" ;;
esac

[[ -n "$AUDIT_DIR" ]] || die 1 "--audit-dir is required"
AUDIT_DIR="$(mkdir -p "$AUDIT_DIR" && cd "$AUDIT_DIR" && pwd)"
mkdir -p "$AUDIT_DIR/raw"/{discovery,tls,deps,web,api,report}

if [[ -z "$CONFIRMED_FILE" ]]; then
  CONFIRMED_FILE="$AUDIT_DIR/confirmed-hosts.txt"
fi

# Persist CLI confirmed hosts into the run folder so later report.py sees them.
if [[ ${#CONFIRM_HOSTS_CLI[@]} -gt 0 ]]; then
  touch "$CONFIRMED_FILE"
  for host in "${CONFIRM_HOSTS_CLI[@]}"; do
    python3 "$ALLOWLIST_PY" --under-ceiling "$host" >/dev/null
    if ! grep -qxF "$(python3 "$ALLOWLIST_PY" --under-ceiling "$host")" "$CONFIRMED_FILE" 2>/dev/null; then
      python3 "$ALLOWLIST_PY" --under-ceiling "$host" >> "$CONFIRMED_FILE"
    fi
  done
fi

# Source helpers after AUDIT_DIR exists so logging works.
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

want_phase() {
  [[ "$PHASE" == "all" || "$PHASE" == "$1" ]]
}

# --- preflight ---
phase_preflight() {
  info "Preflight: mode=$MODE dry-run=$DRY_RUN target=$TARGET_URL"
  if ! python3 "$ALLOWLIST_PY" --check-url "$TARGET_URL" \
      --confirmed-file "$CONFIRMED_FILE" \
      ${CONFIRM_HOST_ARGS[@]+"${CONFIRM_HOST_ARGS[@]}"} >/dev/null; then
    die 2 "Target URL is not a confirmed Apex4Traders host: $TARGET_URL"
  fi
  TARGET_HOST="$(python3 "$ALLOWLIST_PY" --check-url "$TARGET_URL" \
      --confirmed-file "$CONFIRMED_FILE" \
      ${CONFIRM_HOST_ARGS[@]+"${CONFIRM_HOST_ARGS[@]}"})"

  if [[ "$MODE" != "passive" && "$CONFIRM_ACTIVE" != "1" ]]; then
    die 1 "Mode $MODE requires --i-confirm-active (active tests are opt-in)."
  fi
  if [[ "$ENABLE_NMAP" == "1" || "$ENABLE_NIKTO" == "1" ]]; then
    if [[ "$MODE" == "passive" || "$CONFIRM_ACTIVE" != "1" ]]; then
      die 1 "Opt-in nmap/nikto require an active mode and --i-confirm-active."
    fi
  fi
  if [[ -n "$COOKIE_FILE" && ! -f "$COOKIE_FILE" ]]; then
    die 1 "Cookie file not found: $COOKIE_FILE"
  fi
  if [[ -n "$REPO" ]]; then
    REPO="$(cd "$REPO" && pwd)" || die 1 "Cannot open --repo: $REPO"
  fi

  if [[ ! -f "$AUDIT_DIR/AUTHORIZATION.md" ]]; then
    if [[ "$OWN_ATTESTATION" == "1" ]]; then
      warn "AUTHORIZATION.md is missing; continuing because --i-own-apex4traders was set."
    elif [[ "$DRY_RUN" == "1" ]]; then
      warn "AUTHORIZATION.md is missing (allowed for --dry-run only)."
    else
      die 1 "Missing $AUDIT_DIR/AUTHORIZATION.md. Copy templates/AUTHORIZATION.md, fill it in, or pass --i-own-apex4traders after the owner confirmed scope in chat."
    fi
  fi

  python3 "$ALLOWLIST_PY" --list --confirmed-file "$CONFIRMED_FILE" \
      ${CONFIRM_HOST_ARGS[@]+"${CONFIRM_HOST_ARGS[@]}"} \
      > "$AUDIT_DIR/allowlist.txt"

  python3 - "$AUDIT_DIR/manifest.json" <<PY
import json, sys, datetime, pathlib
audit = pathlib.Path(sys.argv[1] if False else "$AUDIT_DIR")
hosts = [line.strip() for line in (audit / "allowlist.txt").read_text().splitlines() if line.strip()]
manifest = {
    "product": "Apex4Traders",
    "ceiling_domain": "apex4traders.com",
    "mode": "$MODE",
    "target_url": "$TARGET_URL",
    "target_host": "$TARGET_HOST",
    "confirmed_hosts": hosts,
    "repo": "$REPO" or None,
    "dry_run": bool($DRY_RUN),
    "rate_limit": int("$RATE_LIMIT"),
    "started_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "timezone_label": "Europe/Bucharest (box-local)",
    "llm_keys_required": False,
    "notes": "Defensive self-audit. No Anthropic or OpenAI API key is used.",
}
(audit / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\\n", encoding="utf-8")
PY
  info "Confirmed hosts: $(tr '\n' ' ' < "$AUDIT_DIR/allowlist.txt")"
  append_event "preflight" "preflight" "ran" "manifest.json" ""
}

confirmed_hosts_list() {
  python3 "$ALLOWLIST_PY" --list --confirmed-file "$CONFIRMED_FILE" \
    ${CONFIRM_HOST_ARGS[@]+"${CONFIRM_HOST_ARGS[@]}"}
}

https_url_for_host() {
  local host="$1"
  if [[ "$host" == "$TARGET_HOST" ]]; then
    printf '%s\n' "$TARGET_URL"
  else
    printf 'https://%s\n' "$host"
  fi
}

# --- discovery (passive) ---
phase_discovery() {
  info "Phase 1: asset discovery (candidates only; scans stay on confirmed hosts)"
  local out="$AUDIT_DIR/raw/discovery"

  # subfinder against the registrable domain (passive sources)
  docker_run_logged discovery subfinder projectdiscovery/subfinder:latest discovery/subfinder.txt \
    -v "$out:/out" \
    projectdiscovery/subfinder:latest \
    -d "$TARGET_DOMAIN" -silent -o /out/subfinder.txt || true

  # crt.sh (public CT for the owner's domain)
  if [[ "$DRY_RUN" == "1" ]]; then
    info "DRY-RUN: crt.sh query for %.$TARGET_DOMAIN"
    append_event discovery crt.sh dry-run discovery/crtsh.json ""
  else
    if command -v curl >/dev/null 2>&1; then
      if curl -fsS --max-time 45 "https://crt.sh/?q=%25.${TARGET_DOMAIN}&output=json" \
          -o "$out/crtsh.json"; then
        append_event discovery crt.sh ran discovery/crtsh.json ""
      else
        warn "crt.sh query failed or timed out"
        append_event discovery crt.sh failed discovery/crtsh.json "curl failed"
      fi
    else
      append_event discovery crt.sh skipped "" "curl not available"
    fi
  fi

  # Build candidate list (informational) and confirmed list (scanned).
  python3 - "$out" "$AUDIT_DIR/allowlist.txt" "$TARGET_DOMAIN" <<'PY'
import json, pathlib, re, sys
out = pathlib.Path(sys.argv[1])
allow = {line.strip().lower() for line in pathlib.Path(sys.argv[2]).read_text().splitlines() if line.strip()}
domain = sys.argv[3]
names = set()
sf = out / "subfinder.txt"
if sf.is_file():
    names.update(line.strip().lower().rstrip(".") for line in sf.read_text().splitlines() if line.strip())
crt = out / "crtsh.json"
if crt.is_file():
    try:
        data = json.loads(crt.read_text() or "[]")
    except json.JSONDecodeError:
        data = []
    if isinstance(data, list):
        for row in data:
            value = (row.get("name_value") or "") if isinstance(row, dict) else ""
            for part in re.split(r"[\s,]+", value):
                part = part.strip().lower().rstrip(".")
                if part.startswith("*."):
                    part = part[2:]
                if part:
                    names.add(part)
suffix = "." + domain
candidates = sorted(n for n in names if n == domain or n.endswith(suffix))
(out / "candidates.txt").write_text("\n".join(candidates) + ("\n" if candidates else ""), encoding="utf-8")
confirmed = sorted(allow)
(out / "confirmed-to-scan.txt").write_text("\n".join(confirmed) + ("\n" if confirmed else ""), encoding="utf-8")
PY

  # Resolve confirmed hosts with dig when available
  if command -v dig >/dev/null 2>&1 && [[ "$DRY_RUN" != "1" ]]; then
    : > "$out/dig.txt"
    while read -r host; do
      [[ -z "$host" ]] && continue
      {
        echo "== $host =="
        dig +short "$host" A
        dig +short "$host" AAAA
        dig +short "$host" CNAME
      } >> "$out/dig.txt" || true
    done < "$out/confirmed-to-scan.txt"
    append_event discovery dig ran discovery/dig.txt ""
  else
    append_event discovery dig skipped "" "dig missing or dry-run"
  fi

  # httpx GET/HEAD on confirmed hosts only
  if [[ -s "$out/confirmed-to-scan.txt" ]]; then
    docker_run_logged discovery httpx projectdiscovery/httpx:latest discovery/httpx.txt \
      -v "$out:/out" \
      projectdiscovery/httpx:latest \
      -l /out/confirmed-to-scan.txt \
      -title -status-code \
      -threads 5 -rate-limit "$RATE_LIMIT" \
      -o /out/httpx.txt || true
  else
    append_event discovery httpx skipped "" "no confirmed hosts"
  fi
}

# --- TLS / headers ---
phase_tls() {
  info "Phase 2: TLS and security headers"
  local out="$AUDIT_DIR/raw/tls"
  mkdir -p "$out"
  while read -r host; do
    [[ -z "$host" ]] && continue
    require_allowlisted_host "$host" >/dev/null
    docker_run_logged tls "testssl:$host" drwetter/testssl.sh:latest "tls/testssl-$host.json" \
      -v "$out:/out" \
      drwetter/testssl.sh:latest \
      --jsonfile "/out/testssl-$host.json" --htmlfile "/out/testssl-$host.html" \
      --quiet "$host" || true

    local url
    url="$(https_url_for_host "$host")"
    if [[ "$DRY_RUN" == "1" ]]; then
      info "DRY-RUN: curl -sI $url"
      append_event tls "curl-headers:$host" dry-run "tls/headers-$host.txt" ""
    elif command -v curl >/dev/null 2>&1; then
      if curl -sI --max-time 20 "$url" -o "$out/headers-$host.txt"; then
        append_event tls "curl-headers:$host" ran "tls/headers-$host.txt" ""
      else
        append_event tls "curl-headers:$host" failed "tls/headers-$host.txt" "curl failed"
      fi
    elif have_docker && ensure_image curlimages/curl:latest; then
      docker_run_logged tls "curl-headers:$host" curlimages/curl:latest "tls/headers-$host.txt" \
        -v "$out:/out" \
        curlimages/curl:latest \
        -sI --max-time 20 "$url" || true
      if [[ -f "$out/headers-$host.txt.docker.log" && ! -s "$out/headers-$host.txt" ]]; then
        # curl image prints headers to stdout, captured in the docker log
        cp "$out/headers-$host.txt.docker.log" "$out/headers-$host.txt" || true
      fi
    else
      append_event tls "curl-headers:$host" skipped "" "curl not available"
    fi

    docker_run_logged tls "nuclei-tls:$host" projectdiscovery/nuclei:latest "tls/nuclei-tls-$host.txt" \
      -v "$out:/out" \
      projectdiscovery/nuclei:latest \
      -u "$url" \
      -tags ssl,headers \
      -etags exploit,intrusive,dos \
      -rate-limit "$RATE_LIMIT" \
      -o "/out/nuclei-tls-$host.txt" || true
  done < "$AUDIT_DIR/allowlist.txt"
}

# --- dependencies (local repo) ---
phase_deps() {
  info "Phase 3: local dependency and secret-presence scans"
  if [[ -z "$REPO" ]]; then
    warn "No --repo given; skipping dependency scans"
    append_event deps trivy skipped "" "no --repo"
    append_event deps osv-scanner skipped "" "no --repo"
    append_event deps gitleaks skipped "" "no --repo"
    return 0
  fi
  local out="$AUDIT_DIR/raw/deps"
  mkdir -p "$out"

  docker_run_logged deps trivy aquasec/trivy:latest deps/trivy-fs.json \
    -v "$REPO:/src:ro" -v "$out:/out" \
    aquasec/trivy:latest \
    fs --scanners vuln,secret,misconfig \
    --exit-code 0 \
    --format json -o /out/trivy-fs.json /src || true

  docker_run_logged deps osv-scanner ghcr.io/google/osv-scanner:latest deps/osv.json \
    -v "$REPO:/src:ro" -v "$out:/out" \
    ghcr.io/google/osv-scanner:latest \
    --recursive /src --output /out/osv.json --format json || true

  # Gitleaks: redact is handled later by report.py. Do not print matches here.
  docker_run_logged deps gitleaks zricethezav/gitleaks:latest deps/gitleaks.json \
    -v "$REPO:/src:ro" -v "$out:/out" \
    zricethezav/gitleaks:latest \
    detect --source /src --report-path /out/gitleaks.json --report-format json --no-git --exit-code 0 || true
}

# --- web (active-safe) ---
phase_web() {
  if [[ "$MODE" == "passive" ]]; then
    info "Phase 4: skipping active web scanners (mode=passive)"
    append_event web zap-baseline skipped "" "passive mode"
    append_event web nuclei-web skipped "" "passive mode"
    return 0
  fi
  info "Phase 4: non-destructive web scanners (ZAP baseline, safe Nuclei tags)"
  local out="$AUDIT_DIR/raw/web"
  mkdir -p "$out"
  require_allowlisted_url "$TARGET_URL" >/dev/null

  docker_run_logged web zap-baseline ghcr.io/zaproxy/zaproxy:stable web/zap-baseline.json \
    -v "$out:/zap/wrk" \
    ghcr.io/zaproxy/zaproxy:stable \
    zap-baseline.py -t "$TARGET_URL" \
    -J zap-baseline.json -r zap-baseline.html -w zap-baseline.md || true

  docker_run_logged web nuclei-web projectdiscovery/nuclei:latest web/nuclei-web.txt \
    -v "$out:/out" \
    projectdiscovery/nuclei:latest \
    -u "$TARGET_URL" \
    -tags misconfig,exposures,headers,ssl \
    -etags exploit,intrusive,dos \
    -rate-limit "$RATE_LIMIT" \
    -o /out/nuclei-web.txt || true

  # Optional authenticated GET of the target only (read-only).
  if [[ "$MODE" == "authenticated" && -n "$COOKIE_FILE" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      info "DRY-RUN: authenticated curl GET of target URL (cookie file not logged)"
      append_event web auth-curl dry-run web/auth-get-status.txt ""
    elif command -v curl >/dev/null 2>&1; then
      # Use the cookie file as a header file (-H @file) only if it starts with Cookie:;
      # otherwise treat it as a Netscape cookie jar.
      local status_file="$out/auth-get-status.txt"
      if head -n 1 "$COOKIE_FILE" | grep -qi '^cookie:'; then
        curl -sI --max-time 20 -H @"$COOKIE_FILE" "$TARGET_URL" -o "$status_file" || true
      else
        curl -sI --max-time 20 -b "$COOKIE_FILE" "$TARGET_URL" -o "$status_file" || true
      fi
      append_event web auth-curl ran web/auth-get-status.txt "cookie file used; value not logged"
    else
      append_event web auth-curl skipped "" "curl not available"
    fi
  fi
}

phase_nmap() {
  if [[ "$ENABLE_NMAP" != "1" ]]; then
    return 0
  fi
  info "Opt-in: light nmap service discovery of confirmed hosts"
  local out="$AUDIT_DIR/raw/discovery"
  mkdir -p "$out"
  while read -r host; do
    [[ -z "$host" ]] && continue
    require_allowlisted_host "$host" >/dev/null
    docker_run_logged nmap "nmap:$host" instrumentisto/nmap:latest "discovery/nmap-$host.txt" \
      instrumentisto/nmap:latest \
      -Pn -sV --top-ports 100 --host-timeout 10m \
      "$host" -oN "/dev/stdout" || true
    if [[ -f "$out/nmap-$host.txt.docker.log" && ! -f "$AUDIT_DIR/raw/discovery/nmap-$host.txt" ]]; then
      cp "$out/../discovery/nmap-$host.txt.docker.log" "$AUDIT_DIR/raw/discovery/nmap-$host.txt" 2>/dev/null || \
        cp "$AUDIT_DIR/raw/discovery/nmap-$host.txt.docker.log" "$AUDIT_DIR/raw/discovery/nmap-$host.txt" || true
    fi
  done < "$AUDIT_DIR/allowlist.txt"
}

phase_nikto() {
  if [[ "$ENABLE_NIKTO" != "1" ]]; then
    return 0
  fi
  info "Opt-in: Nikto (noisy; stop if a WAF trips)"
  local out="$AUDIT_DIR/raw/web"
  mkdir -p "$out"
  require_allowlisted_url "$TARGET_URL" >/dev/null
  docker_run_logged nikto nikto sullo/nikto:latest web/nikto.txt \
    -v "$out:/out" \
    sullo/nikto:latest \
    -h "$TARGET_URL" -Tuning 1 -maxtime 15m -output /out/nikto.txt || true
}

phase_report() {
  info "Phase 8: building report"
  if [[ "$DRY_RUN" == "1" ]]; then
    python3 "$SCRIPT_DIR/report.py" --audit-dir "$AUDIT_DIR" --dry-run
  else
    python3 "$SCRIPT_DIR/report.py" --audit-dir "$AUDIT_DIR"
  fi
  append_event report report.py ran REPORT.md ""
}

TOOL_FAILURES=0
note_fail() { TOOL_FAILURES=$((TOOL_FAILURES + 1)); }

# Preflight always runs except for report-only, which reads an existing manifest.
if [[ "$PHASE" != "report" ]]; then
  phase_preflight
fi
want_phase discovery && phase_discovery
want_phase tls && phase_tls
want_phase deps && phase_deps
want_phase web && phase_web
want_phase nmap && phase_nmap
want_phase nikto && phase_nikto
if want_phase report || [[ "$PHASE" == "all" ]]; then
  phase_report
fi

info "Done. Report: $AUDIT_DIR/REPORT.md"
if grep -q '"status": "failed"' "$AUDIT_DIR/raw/events.jsonl" 2>/dev/null; then
  exit 3
fi
exit 0
