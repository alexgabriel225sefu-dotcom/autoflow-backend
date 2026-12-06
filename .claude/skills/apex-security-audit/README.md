# apex-security-audit

Claude Code skill for a **defensive, owner-only** security self-assessment of [Apex4Traders](https://www.apex4traders.com). Claude Code is the reasoning engine. Scanners run locally or in Docker. **No Anthropic or OpenAI API key is required.**

This package is ready to drop into the product repo at:

```
.claude/skills/apex-security-audit/
```

Do not use it against any host that is not `apex4traders.com` or a confirmed subdomain of that domain. It is not a red-team exploit framework and is not a port of PentAGI.

## Install (manual)

Copy this folder (the directory that contains `SKILL.md`) to `.claude/skills/apex-security-audit/` in `autoflow-backend`. Then, in Claude Code:

```
/apex-security-audit
```

Or ask: "Run a defensive self-audit of www.apex4traders.com. I own it. Passive mode first."

## Contents

| Path | Role |
| --- | --- |
| `SKILL.md` | Skill instructions and YAML frontmatter |
| `references/GUARDRAILS.md` | Binding safety rules |
| `references/PLAN.md` | Phases and tools |
| `templates/AUTHORIZATION.md` | Written authorization required before network scans |
| `scripts/run_scan.sh` | Docker orchestrator (default mode: `passive`) |
| `scripts/report.py` | Builds `REPORT.md` from raw tool output |
| `scripts/allowlist.py` | Hardcoded apex4traders.com ceiling and confirmed-host checks |
| `scripts/lib.sh` | Shared shell helpers |

## Quick start (after authorization)

```bash
RUN=security-audits/$(date +%Y%m%d-%H%M%S)-passive
mkdir -p "$RUN"
cp .claude/skills/apex-security-audit/templates/AUTHORIZATION.md "$RUN/AUTHORIZATION.md"
# Fill AUTHORIZATION.md, then:
.claude/skills/apex-security-audit/scripts/run_scan.sh \
  --mode passive --audit-dir "$RUN" --repo .
```

See `scripts/run_scan.sh --help` for flags. Use `--dry-run` to print the plan without calling scanners.
