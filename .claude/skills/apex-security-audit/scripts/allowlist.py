#!/usr/bin/env python3
"""Hardcoded allowlist for the Apex4Traders defensive self-audit skill.

Ceiling: only apex4traders.com and its subdomains may ever be targeted.
Confirmed hosts: a smaller list that actually gets scanned. Discovery
results are candidates until the owner confirms them.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlparse

CEILING_DOMAIN = "apex4traders.com"
DEFAULT_CONFIRMED_HOSTS = (
    "apex4traders.com",
    "www.apex4traders.com",
)
DEFAULT_TARGET_URL = "https://www.apex4traders.com"


class AllowlistError(ValueError):
    """Raised when a host or URL is not allowed."""


def normalize_host(value: str) -> str:
    if value is None:
        raise AllowlistError("Empty host")
    host = value.strip().lower()
    if not host:
        raise AllowlistError("Empty host")
    if "://" in host:
        host = extract_host(host)
    # Strip credentials, trailing dots, and ports
    if "@" in host:
        host = host.rsplit("@", 1)[-1]
    host = host.rstrip(".")
    if host.startswith("[") and "]" in host:
        # IPv6 literal — never allowed
        raise AllowlistError(f"IP addresses are not allowed as targets: {value}")
    if ":" in host:
        host, _port = host.rsplit(":", 1)
        host = host.rstrip(".")
    if not host:
        raise AllowlistError(f"Could not parse host from: {value}")
    # Reject IP literals (v4)
    if all(part.isdigit() for part in host.split(".")) and host.count(".") == 3:
        raise AllowlistError(f"IP addresses are not allowed as targets: {value}")
    return host


def extract_host(url_or_host: str) -> str:
    raw = (url_or_host or "").strip()
    if not raw:
        raise AllowlistError("Empty URL or host")
    if "://" not in raw:
        return normalize_host(raw)
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise AllowlistError(f"Only http and https URLs are allowed: {url_or_host}")
    if not parsed.hostname:
        raise AllowlistError(f"Could not parse host from: {url_or_host}")
    return normalize_host(parsed.hostname)


def under_ceiling(host: str) -> bool:
    h = normalize_host(host)
    return h == CEILING_DOMAIN or h.endswith("." + CEILING_DOMAIN)


def load_extra_hosts(path: Path | None) -> list[str]:
    if path is None or not path.is_file():
        return []
    hosts: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        hosts.append(normalize_host(line))
    return hosts


def confirmed_hosts(extra: list[str] | None = None, confirmed_file: Path | None = None) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for host in list(DEFAULT_CONFIRMED_HOSTS) + load_extra_hosts(confirmed_file) + list(extra or []):
        h = normalize_host(host)
        if not under_ceiling(h):
            raise AllowlistError(
                f"Refusing host not under {CEILING_DOMAIN}: {host}"
            )
        if h not in seen:
            seen.add(h)
            items.append(h)
    return items


def is_confirmed(host_or_url: str, extras: list[str] | None = None, confirmed_file: Path | None = None) -> bool:
    host = extract_host(host_or_url)
    if not under_ceiling(host):
        return False
    return host in confirmed_hosts(extras, confirmed_file)


def require_confirmed(host_or_url: str, extras: list[str] | None = None, confirmed_file: Path | None = None) -> str:
    host = extract_host(host_or_url)
    if not under_ceiling(host):
        raise AllowlistError(
            f"Refusing host not under {CEILING_DOMAIN}: {host_or_url}"
        )
    allowed = confirmed_hosts(extras, confirmed_file)
    if host not in allowed:
        raise AllowlistError(
            f"Host {host} is under {CEILING_DOMAIN} but is not confirmed for this run. "
            f"Treat it as a candidate. Confirm it first (confirmed-hosts.txt or --confirm-host)."
        )
    return host


def _parse_extras(values: list[str] | None) -> list[str]:
    extras: list[str] = []
    for raw in values or []:
        for part in raw.split(","):
            part = part.strip()
            if part:
                extras.append(part)
    return extras


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check that a host is an authorized Apex4Traders target."
    )
    parser.add_argument("--check", metavar="HOST", help="Exit 0 if host is confirmed, 2 if refused")
    parser.add_argument("--check-url", metavar="URL", help="Same as --check, but parse a URL")
    parser.add_argument("--under-ceiling", metavar="HOST", help="Exit 0 if host is under apex4traders.com")
    parser.add_argument("--list", action="store_true", help="Print confirmed hosts")
    parser.add_argument("--confirmed-file", type=Path, help="Optional extra confirmed-hosts.txt")
    parser.add_argument("--confirm-host", action="append", default=[], help="Extra confirmed host (repeatable)")
    args = parser.parse_args(argv)

    extras = _parse_extras(args.confirm_host)
    try:
        if args.list:
            for host in confirmed_hosts(extras, args.confirmed_file):
                print(host)
            return 0
        if args.under_ceiling:
            host = extract_host(args.under_ceiling)
            if under_ceiling(host):
                print(host)
                return 0
            print(f"Refusing host not under {CEILING_DOMAIN}: {host}", file=sys.stderr)
            return 2
        target = args.check or args.check_url
        if not target:
            parser.print_help()
            return 1
        host = require_confirmed(target, extras, args.confirmed_file)
        print(host)
        return 0
    except AllowlistError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
