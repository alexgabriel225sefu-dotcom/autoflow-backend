#!/usr/bin/env python3
"""Build a redacted defensive self-audit report from run_scan.sh outputs."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

SECRET_PATTERNS = [
    re.compile(r"sk_live_[A-Za-z0-9]+"),
    re.compile(r"sk_test_[A-Za-z0-9]+"),
    re.compile(r"rk_live_[A-Za-z0-9]+"),
    re.compile(r"whsec_[A-Za-z0-9]+"),
    re.compile(r"xsmtpsib-[A-Za-z0-9_-]+"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?i)(api[_-]?key|secret|password|token|authorization)\s*[:=]\s*['\"]?[^\s'\"]+"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
]


def redact(text: str | None) -> str:
    if not text:
        return ""
    redacted = text
    for pat in SECRET_PATTERNS:
        redacted = pat.sub("[REDACTED]", redacted)
    return redacted


def load_json(path: Path):
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None


def load_events(audit_dir: Path) -> list[dict]:
    path = audit_dir / "raw" / "events.jsonl"
    if not path.is_file():
        return []
    events = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def new_finding(fid: str, title: str, severity: str, asset: str, evidence: str, impact: str, remediation: str, confidence: str) -> dict:
    return {
        "id": fid,
        "title": title,
        "severity": severity,
        "asset": asset,
        "evidence": redact(evidence),
        "impact": impact,
        "remediation": remediation,
        "confidence": confidence,
    }


def next_id(findings: list[dict]) -> str:
    return f"F-{len(findings) + 1:03d}"


HEADER_CHECKS = [
    ("strict-transport-security", "Strict-Transport-Security", "Medium",
     "Browsers may not be instructed to keep this site on HTTPS.",
     "Send a Strict-Transport-Security header with a long max-age (and includeSubDomains once all subdomains are ready)."),
    ("content-security-policy", "Content-Security-Policy", "Medium",
     "Missing CSP makes XSS and unwanted script loads easier to exploit if a markup bug exists.",
     "Add a Content-Security-Policy that allows only the script and style origins the app needs."),
    ("x-content-type-options", "X-Content-Type-Options", "Low",
     "Browsers may MIME-sniff responses.",
     "Send X-Content-Type-Options: nosniff."),
    ("referrer-policy", "Referrer-Policy", "Low",
     "Referrers may leak path or query data to third parties.",
     "Send a Referrer-Policy such as strict-origin-when-cross-origin or no-referrer."),
    ("permissions-policy", "Permissions-Policy", "Info",
     "Browser features are not explicitly restricted.",
     "Add a Permissions-Policy that disables unused features (camera, microphone, geolocation, and similar)."),
]


def parse_headers(audit_dir: Path, findings: list[dict]) -> None:
    tls_dir = audit_dir / "raw" / "tls"
    if not tls_dir.is_dir():
        return
    for path in sorted(tls_dir.glob("headers-*.txt")):
        host = path.stem.removeprefix("headers-")
        raw = redact(path.read_text(encoding="utf-8", errors="replace"))
        # If the file is a docker log, still search for header lines.
        lower = raw.lower()
        asset = f"https://{host}"
        for key, label, sev, impact, fix in HEADER_CHECKS:
            if key not in lower:
                findings.append(new_finding(
                    next_id(findings),
                    f"Missing {label} header",
                    sev,
                    asset,
                    f"No {label} header observed in {path.relative_to(audit_dir)}.",
                    impact,
                    fix,
                    "confirmed from response headers",
                ))
        cookie_lines = [ln for ln in raw.splitlines() if ln.lower().startswith("set-cookie:")]
        for line in cookie_lines:
            cl = line.lower()
            missing = [flag for flag in ("secure", "httponly", "samesite") if flag not in cl]
            if missing:
                findings.append(new_finding(
                    next_id(findings),
                    "Set-Cookie missing security flags",
                    "Medium",
                    asset,
                    f"Cookie in {path.name} is missing: {', '.join(missing)}. Value redacted.",
                    "A stolen or injected cookie may be easier to misuse.",
                    "Set Secure, HttpOnly, and an explicit SameSite attribute on session cookies.",
                    "confirmed from response headers",
                ))


def _trivy_results(data) -> list[dict]:
    if not data:
        return []
    if isinstance(data, dict) and "Results" in data:
        return data.get("Results") or []
    if isinstance(data, list):
        return data
    return []


def parse_trivy(audit_dir: Path, findings: list[dict]) -> None:
    data = load_json(audit_dir / "raw" / "deps" / "trivy-fs.json")
    results = _trivy_results(data)
    for result in results:
        target = result.get("Target") or "repository"
        for vuln in result.get("Vulnerabilities") or []:
            sev = (vuln.get("Severity") or "UNKNOWN").title()
            if sev == "Unknown":
                sev = "Info"
            # Cap noise: include HIGH/CRITICAL always; MEDIUM too; skip LOW unless small run
            if sev not in {"Critical", "High", "Medium"}:
                continue
            vid = vuln.get("VulnerabilityID") or "advisory"
            pkg = vuln.get("PkgName") or "dependency"
            findings.append(new_finding(
                next_id(findings),
                f"{vid} in {pkg}",
                sev,
                target,
                f"Installed {vuln.get('InstalledVersion') or '?'}; fixed version {vuln.get('FixedVersion') or 'n/a'}.",
                vuln.get("Title") or vuln.get("Description") or "Known vulnerable dependency.",
                f"Upgrade {pkg} to {vuln.get('FixedVersion') or 'a patched version'} and rebuild.",
                "confirmed by Trivy (advisory match)",
            ))
        for mis in result.get("Misconfigurations") or []:
            sev = (mis.get("Severity") or "LOW").title()
            if sev not in {"Critical", "High", "Medium"}:
                continue
            findings.append(new_finding(
                next_id(findings),
                mis.get("Title") or mis.get("ID") or "Misconfiguration",
                sev,
                target,
                redact(mis.get("Message") or mis.get("ID") or ""),
                "A misconfiguration may weaken isolation or exposure controls.",
                mis.get("Resolution") or "Follow the scanner remediation and re-scan.",
                "confirmed by Trivy misconfig scan",
            ))
        for secret in result.get("Secrets") or []:
            findings.append(new_finding(
                next_id(findings),
                f"Possible secret: {secret.get('Title') or secret.get('RuleID') or 'secret'}",
                "High",
                f"{target}:{secret.get('StartLine') or '?'}",
                "A secret-like string was detected. The value is not included in this report.",
                "A leaked credential can be reused against the platform or a vendor account.",
                "Rotate the credential, remove it from the repo and history, and load it from a secret store instead.",
                "needs owner verification (secret presence only)",
            ))


def parse_osv(audit_dir: Path, findings: list[dict]) -> None:
    data = load_json(audit_dir / "raw" / "deps" / "osv.json")
    if not data:
        return
    results = data.get("results") if isinstance(data, dict) else None
    if not results:
        return
    seen = set()
    for result in results:
        source = (result.get("source") or {}).get("path") or "lockfile"
        for pkg in result.get("packages") or []:
            name = (pkg.get("package") or {}).get("name") or "package"
            for vuln in pkg.get("vulnerabilities") or []:
                vid = vuln.get("id") or "OSV"
                key = (vid, name, source)
                if key in seen:
                    continue
                seen.add(key)
                sev = "Medium"
                for s in vuln.get("severity") or []:
                    score = str(s.get("score") or "")
                    if score.startswith("9") or score.startswith("10"):
                        sev = "Critical"
                    elif score[:1] in {"7", "8"}:
                        sev = "High"
                findings.append(new_finding(
                    next_id(findings),
                    f"{vid} in {name}",
                    sev,
                    source,
                    vuln.get("summary") or "Advisory reported by OSV-Scanner.",
                    "A known-vulnerable dependency may be reachable from the application.",
                    f"Upgrade {name} to a patched version and re-run the dependency scan.",
                    "confirmed by OSV-Scanner",
                ))


def parse_gitleaks(audit_dir: Path, findings: list[dict]) -> None:
    data = load_json(audit_dir / "raw" / "deps" / "gitleaks.json")
    if not data:
        return
    if isinstance(data, dict):
        data = data.get("findings") or data.get("Findings") or []
    if not isinstance(data, list):
        return
    for item in data:
        if not isinstance(item, dict):
            continue
        path = item.get("File") or item.get("FilePath") or "repository"
        rule = item.get("RuleID") or item.get("Description") or "secret rule"
        findings.append(new_finding(
            next_id(findings),
            f"Possible secret ({rule})",
            "High",
            f"{path}:{item.get('StartLine') or item.get('Line') or '?'}",
            "Gitleaks reported a secret-like match. The secret value is not included.",
            "A leaked credential can be reused against the platform or a vendor account.",
            "Rotate the credential, remove it from the repo and history, and load it from a secret store instead.",
            "needs owner verification (secret presence only)",
        ))


def parse_nuclei_file(path: Path, asset_fallback: str, findings: list[dict]) -> None:
    if not path.is_file():
        return
    text = redact(path.read_text(encoding="utf-8", errors="replace"))
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("[INF]") or line.startswith("[DBG]"):
            continue
        sev = "Info"
        low = line.lower()
        for label in ("critical", "high", "medium", "low", "info"):
            if f"[{label}]" in low or f'"{label}"' in low:
                sev = label.title()
                break
        if sev == "Info" and not any(tok in low for tok in ("[", "cve-", "ssl", "header", "expos", "misconfig")):
            continue
        findings.append(new_finding(
            next_id(findings),
            line[:160],
            sev if sev in {"Critical", "High", "Medium", "Low", "Info"} else "Info",
            asset_fallback,
            f"Nuclei output in {path.name}: {line[:300]}",
            "A known misconfiguration or exposure template matched. Confirm before treating it as exploitable.",
            "Review the matched control, apply the standard hardening fix, and re-run the safe Nuclei tags.",
            "needs owner verification",
        ))


def parse_nuclei(audit_dir: Path, manifest: dict, findings: list[dict]) -> None:
    default_asset = manifest.get("target_url") or "https://www.apex4traders.com"
    tls_dir = audit_dir / "raw" / "tls"
    if tls_dir.is_dir():
        for path in sorted(tls_dir.glob("nuclei-tls-*.txt")):
            host = path.stem.removeprefix("nuclei-tls-")
            parse_nuclei_file(path, f"https://{host}", findings)
    parse_nuclei_file(audit_dir / "raw" / "web" / "nuclei-web.txt", default_asset, findings)


def parse_zap(audit_dir: Path, manifest: dict, findings: list[dict]) -> None:
    data = load_json(audit_dir / "raw" / "web" / "zap-baseline.json")
    if not data:
        return
    site = manifest.get("target_url") or "https://www.apex4traders.com"
    risk_map = {"0": "Info", "1": "Low", "2": "Medium", "3": "High", "4": "Critical",
                "informational": "Info", "low": "Low", "medium": "Medium", "high": "High"}
    sites = data.get("site") if isinstance(data, dict) else None
    if not sites:
        return
    for s in sites:
        alerts = s.get("alerts") or []
        for alert in alerts:
            risk = str(alert.get("riskcode") or alert.get("risk") or "1").lower()
            sev = risk_map.get(risk, "Low")
            if sev == "Info":
                continue
            name = alert.get("name") or alert.get("alert") or "ZAP alert"
            evidence = alert.get("desc") or alert.get("description") or ""
            # Keep evidence short and redacted; no payloads.
            evidence = re.sub(r"<[^>]+>", " ", evidence)
            findings.append(new_finding(
                next_id(findings),
                name,
                sev,
                s.get("@name") or site,
                redact(evidence)[:400] or f"OWASP ZAP baseline alert in zap-baseline.json ({alert.get('pluginid') or 'plugin n/a'}).",
                "A baseline DAST check flagged this control. Confirm in source before assuming exploitability.",
                redact(alert.get("solution") or "Follow the ZAP remediation and re-run the baseline scan."),
                "needs owner verification",
            ))


def parse_testssl(audit_dir: Path, findings: list[dict]) -> None:
    tls_dir = audit_dir / "raw" / "tls"
    if not tls_dir.is_dir():
        return
    interesting = {
        "LOW": "Low",
        "MEDIUM": "Medium",
        "HIGH": "High",
        "CRITICAL": "Critical",
        "WARN": "Medium",
        "FATAL": "High",
    }
    for path in sorted(tls_dir.glob("testssl-*.json")):
        data = load_json(path)
        if not data:
            continue
        host = path.stem.removeprefix("testssl-")
        entries = data if isinstance(data, list) else data.get("scanResult") or data.get("findings") or []
        # testssl --jsonfile is often a list of objects with id/severity/finding
        if isinstance(data, dict) and "scanResult" in data:
            nested = []
            for block in data.get("scanResult") or []:
                if isinstance(block, dict):
                    for key, val in block.items():
                        if isinstance(val, list):
                            nested.extend(val)
            if nested:
                entries = nested
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict):
                continue
            sev_raw = str(item.get("severity") or "").upper()
            sev = interesting.get(sev_raw)
            if not sev:
                continue
            finding = item.get("finding") or item.get("id") or "TLS issue"
            findings.append(new_finding(
                next_id(findings),
                f"TLS: {item.get('id') or finding}"[:160],
                sev,
                host,
                redact(str(finding))[:400],
                "A TLS configuration weakness can allow downgrade or interception in some networks.",
                "Disable weak protocols and ciphers, use a current certificate chain, and re-run testssl.sh.",
                "confirmed by testssl.sh",
            ))


def coverage_table(events: list[dict]) -> list[tuple[str, str, str, str]]:
    rows = []
    for ev in events:
        rows.append((
            ev.get("phase") or "",
            ev.get("tool") or "",
            ev.get("status") or "",
            ev.get("reason") or ev.get("output") or "",
        ))
    return rows


def write_report(audit_dir: Path, manifest: dict, events: list[dict], findings: list[dict], dry_run: bool) -> Path:
    out = audit_dir / "REPORT.md"
    counts = Counter(f["severity"] for f in findings)
    order = ["Critical", "High", "Medium", "Low", "Info"]
    started = manifest.get("started_at") or datetime.now().astimezone().isoformat(timespec="seconds")
    lines = [
        "# Apex4Traders defensive self-audit report",
        "",
        f"- **Product:** {manifest.get('product') or 'Apex4Traders'}",
        f"- **Mode:** {manifest.get('mode') or 'passive'}",
        f"- **Target:** {manifest.get('target_url') or ''}",
        f"- **Ceiling domain:** {manifest.get('ceiling_domain') or 'apex4traders.com'}",
        f"- **Confirmed hosts:** {', '.join(manifest.get('confirmed_hosts') or [])}",
        f"- **Started:** {started} (Europe/Bucharest when the box clock is in that zone)",
        f"- **LLM API keys:** not used and not required",
        "",
        "## Executive summary",
        "",
        "This is a defensive, non-destructive self-assessment of the owner's platform. "
        "Findings are leads to confirm and fix; they are not exploit proofs.",
        "",
        "| Severity | Count |",
        "| --- | --- |",
    ]
    for sev in order:
        lines.append(f"| {sev} | {counts.get(sev, 0)} |")
    lines += ["", "## Coverage", "", "| Phase | Tool | Status | Notes |", "| --- | --- | --- | --- |"]
    for row in coverage_table(events):
        notes = redact(row[3]).replace("|", "\\|")
        lines.append(f"| {row[0]} | {row[1]} | {row[2]} | {notes} |")
    if dry_run:
        lines += ["", "_This report was generated from a dry run. No live scanners were executed._"]
    lines += ["", "## Findings", ""]
    if not findings:
        lines.append("No automated findings were generated from the outputs present in this run folder.")
    for sev in order:
        group = [f for f in findings if f["severity"] == sev]
        if not group:
            continue
        lines.append(f"### {sev}")
        lines.append("")
        for f in group:
            lines += [
                f"#### {f['id']} — {f['title']}",
                "",
                f"- **Severity:** {f['severity']}",
                f"- **Asset:** {f['asset']}",
                f"- **Confidence:** {f['confidence']}",
                f"- **Evidence:** {f['evidence']}",
                f"- **Impact:** {f['impact']}",
                f"- **Remediation:** {f['remediation']}",
                "",
            ]
    lines += [
        "## Gaps and next steps",
        "",
        "- Source review of authentication, tenant isolation, `/api/v1/` authorization, Supabase RLS, and Stripe webhook signatures is still required; the scripts do not replace that review.",
        "- Discovered subdomains stay candidates until the owner confirms them.",
        "- Active checks (OWASP ZAP baseline, broader Nuclei tags) stay off until `--mode active-safe --i-confirm-active`.",
        "- This report is not a certification and does not include exploit instructions.",
        "",
    ]
    out.write_text("\n".join(lines), encoding="utf-8")
    (audit_dir / "findings.json").write_text(json.dumps(findings, indent=2) + "\n", encoding="utf-8")
    return out


def build(audit_dir: Path, dry_run: bool = False) -> Path:
    manifest = load_json(audit_dir / "manifest.json") or {
        "product": "Apex4Traders",
        "mode": "passive",
        "target_url": "https://www.apex4traders.com",
        "ceiling_domain": "apex4traders.com",
        "confirmed_hosts": ["apex4traders.com", "www.apex4traders.com"],
    }
    events = load_events(audit_dir)
    findings: list[dict] = []
    parse_headers(audit_dir, findings)
    parse_testssl(audit_dir, findings)
    parse_trivy(audit_dir, findings)
    parse_osv(audit_dir, findings)
    parse_gitleaks(audit_dir, findings)
    parse_nuclei(audit_dir, manifest, findings)
    parse_zap(audit_dir, manifest, findings)
    return write_report(audit_dir, manifest, events, findings, dry_run)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a redacted Apex4Traders self-audit report.")
    parser.add_argument("--audit-dir", required=True, type=Path, help="Run folder created by run_scan.sh")
    parser.add_argument("--dry-run", action="store_true", help="Mark the report as a dry run")
    args = parser.parse_args(argv)
    audit_dir = args.audit_dir.resolve()
    if not audit_dir.is_dir():
        raise SystemExit(f"Audit directory not found: {audit_dir}")
    path = build(audit_dir, dry_run=args.dry_run)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
