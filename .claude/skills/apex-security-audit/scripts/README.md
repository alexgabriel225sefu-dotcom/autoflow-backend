# Scripts

- `run_scan.sh` — Docker orchestrator. Default mode is `passive`. Run `--help` for flags.
- `report.py` — Builds a redacted `REPORT.md` from a run folder.
- `allowlist.py` — Hardcoded ceiling: only `apex4traders.com` and confirmed subdomains.
- `lib.sh` — Shared logging and Docker helpers (sourced by `run_scan.sh`).
- `selftest.sh` — Offline checks for the allowlist, dry-run, and report redaction.

No Anthropic or OpenAI API key is required. The scripts refuse any host that is not under `apex4traders.com`.
