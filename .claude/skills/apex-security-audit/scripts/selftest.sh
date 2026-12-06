#!/usr/bin/env bash
# Offline checks for allowlist, dry-run preflight, and report generation.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "OK: $*"; }

# Allowlist: default hosts
for host in apex4traders.com www.apex4traders.com https://www.apex4traders.com/api/v1/health; do
  python3 "$SCRIPT_DIR/allowlist.py" --check "$host" >/dev/null || fail "should allow $host"
done
pass "default confirmed hosts allowed"

# Ceiling: subdomain not yet confirmed
if python3 "$SCRIPT_DIR/allowlist.py" --check staging.apex4traders.com >/dev/null 2>&1; then
  fail "unconfirmed subdomain should be refused"
fi
python3 "$SCRIPT_DIR/allowlist.py" --under-ceiling staging.apex4traders.com >/dev/null || fail "staging should be under ceiling"
python3 "$SCRIPT_DIR/allowlist.py" --check staging.apex4traders.com --confirm-host staging.apex4traders.com >/dev/null \
  || fail "confirmed staging should be allowed"
pass "unconfirmed vs confirmed subdomain"

# Hard refuse other domains and IPs
for bad in example.com https://evil.com evileapex4traders.com apex4traders.com.evil.com 1.2.3.4; do
  if python3 "$SCRIPT_DIR/allowlist.py" --check "$bad" >/dev/null 2>&1; then
    fail "should refuse $bad"
  fi
done
pass "foreign domains and IPs refused"

# Dry-run passive preflight + report
AUDIT="$TMP/run-passive"
mkdir -p "$AUDIT"
# dry-run may warn about missing authorization
"$SCRIPT_DIR/run_scan.sh" --mode passive --audit-dir "$AUDIT" --dry-run --phase all >/dev/null
[[ -f "$AUDIT/REPORT.md" ]] || fail "REPORT.md missing after dry-run"
[[ -f "$AUDIT/allowlist.txt" ]] || fail "allowlist.txt missing"
grep -q 'apex4traders.com' "$AUDIT/allowlist.txt" || fail "allowlist content"
grep -q 'www.apex4traders.com' "$AUDIT/allowlist.txt" || fail "www missing from allowlist"
pass "passive dry-run writes report"

# Refuse foreign target
AUDIT2="$TMP/run-bad"
mkdir -p "$AUDIT2"
if "$SCRIPT_DIR/run_scan.sh" --mode passive --audit-dir "$AUDIT2" --dry-run --target-url https://example.com; then
  fail "should refuse example.com"
fi
pass "run_scan refuses example.com"

# Active mode without confirmation flag
AUDIT3="$TMP/run-active"
mkdir -p "$AUDIT3"
if "$SCRIPT_DIR/run_scan.sh" --mode active-safe --audit-dir "$AUDIT3" --dry-run; then
  fail "active-safe without --i-confirm-active should fail"
fi
pass "active-safe requires confirmation flag"

# Active dry-run with confirmation
AUDIT4="$TMP/run-active-ok"
mkdir -p "$AUDIT4"
"$SCRIPT_DIR/run_scan.sh" --mode active-safe --i-confirm-active --audit-dir "$AUDIT4" --dry-run >/dev/null
grep -q 'zap-baseline' "$AUDIT4/raw/events.jsonl" || fail "expected zap-baseline event"
pass "active-safe dry-run records ZAP baseline"

# report.py parses sample headers
AUDIT5="$TMP/run-headers"
mkdir -p "$AUDIT5/raw/tls"
printf '%s\n' '{"mode":"passive","target_url":"https://www.apex4traders.com","ceiling_domain":"apex4traders.com","confirmed_hosts":["www.apex4traders.com"],"product":"Apex4Traders"}' > "$AUDIT5/manifest.json"
printf 'HTTP/2 200\nContent-Type: text/html\nSet-Cookie: session=supersecretvalue\n\n' > "$AUDIT5/raw/tls/headers-www.apex4traders.com.txt"
python3 "$SCRIPT_DIR/report.py" --audit-dir "$AUDIT5" >/dev/null
grep -q 'Missing Strict-Transport-Security' "$AUDIT5/REPORT.md" || fail "expected missing HSTS finding"
grep -q 'Set-Cookie missing security flags' "$AUDIT5/REPORT.md" || fail "expected cookie flag finding"
grep -qv 'supersecretvalue' "$AUDIT5/REPORT.md" || fail "cookie value leaked into report"
pass "report.py header findings and redaction"

echo "All self-tests passed."
