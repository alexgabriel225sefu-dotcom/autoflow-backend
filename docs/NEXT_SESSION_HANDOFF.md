# Apex4Traders — handoff

## MT5 live-demo bug hunt: candles and positions only (2026-12-14)

Branch `claude/mt5-live-bugfixes` from `claude/apex4traders-platform-v1` at `7a7dd2e` (after PR #253 and #254 merged). Draft PR [#256](https://github.com/alexgabriel225sefu-dotcom/autoflow-backend/pull/256) opened against `claude/apex4traders-platform-v1`. Not merged, not deployed, no `main`/Render env var changes.

0. **Scope change mid-session**: the original bug report also covered a slow session takeover after an EA restart and a stale "why no trade" dashboard panel. The user reassigned those two (session/lease code and the health-score/decision-log panel) to Codex on a separate branch into the same base, and told me to avoid that code so the two PRs don't conflict. Commit `0eb8c30`/`076c2cb` on this branch originally included a `RELEASE_SESSION` session-lease handoff (`_check_session`, `_cas_queue`, EA `OnDeinit`/`OnInit`) and a `health-score` broker-kind routing fix for that reason — commit `e8a5dda` reverts both back out, leaving only the candle and Market Watch fixes below. If reviewing this PR, read from `e8a5dda` onward as the real scope; the earlier commits are superseded.
1. **Trigger**: a live demo test on production (commit `7a7dd2ea`, ApexBridge.mq5 v2.21, MetaQuotes-Demo 10014103377, GBPUSD H1) reported candles never arriving ("no candle data received from the EA yet", forever) and positions flipping 200/503.
2. **Root causes found, each with its own regression test** (see PR #256 body for full file:line detail):
   - **Candles**: `mt5/ApexBridge.mq5`'s `CopyRates()` fills its array newest-first (`AS_SERIES`); the EA sent `BAR=` lines in that order, and `apex/brokers/mt5_bridge.py`'s `_market_watch()` discards any window that isn't strictly oldest-to-newest — silently discarding every sync's candles forever. Fixed with `ArraySetAsSeries(rates, false);` right after `CopyRates()`. EA bumped to v2.22.
   - **Positions flapping 200/503** (also explains the AUTH_FAILED/503 "candles" noise the report lumped in with bug 1): `_market_watch()` aborted the ENTIRE sync (400) on a single malformed record anywhere in a multi-symbol Market Watch snapshot — one symbol's momentary bad tick took every other symbol's quotes, candles AND open positions down with it. Fixed by validating each `WATCH=`/`HOLD=`/`BAR=` record independently; a bad quote/position/candle value is now dropped on its own, while genuinely structural errors (duplicate/invalid symbol, bad trade mode) still void the whole sync.
3. **Files changed** (final, post-rescope): `apex-forex-bot/apex/brokers/mt5_bridge.py` (`_market_watch` per-record resilience only — `_check_session`/`_cas_queue` untouched), `apex-forex-bot/apex/platform/mt5_link.py` (expectedEaVersion → 2.22), `apex-forex-bot/mt5/ApexBridge.mq5` (ArraySetAsSeries fix, → v2.22, no session-handoff code); extended `test_mt5_market_watch.py`; bumped the `"2.21"` EA-version-string assertion in 8 other test files (`test_mt5_session_lease.py`, `test_mt5_cutover_safety.py`, `test_mt5_decision_recovery.py`, `test_mt5_parity_fixes.py`, `test_mt5_round4/5/6/7_security_followups.py`, `test_news_filter_mt5.py`) to `"2.22"` — those files are otherwise unchanged. `apex/platform/api.py` is back to its pre-this-branch state.
4. **Tests**: every MT5-related test file passes; the Market Watch fixes were confirmed genuine by stashing them and rerunning to see the predicted failure, then restoring. Full suite `python apex-forex-bot/tests/run_all.py`: 309/315 pass; the 6 failures (`test_attribution.py`, `test_copilot_scope.py`, `test_integration_live.py`, `test_platform_payment_lease.py`, `test_stream.py`, `test_trade_events.py`) are pre-existing environment-only failures (missing `redis` module in this sandbox), unrelated to this change. `web/` was not touched and not re-run.
5. **After this deploys**: the Market Watch resilience fix (backend-only) takes effect on deploy alone. The candle-ordering fix needs **ApexBridge.mq5 v2.22 recompiled and reattached** in MetaTrader before it takes effect.
6. **Not done / open**: the EA itself could not be compiled or run against a live terminal from this sandbox (no MetaEditor/MT5 terminal here) — the fix is proven correct by static source assertions and by the Python-side contract tests, not by an actual EA run. A live demo re-test on the account from the original bug report (MetaQuotes-Demo 10014103377) after recompiling v2.22 is the real end-to-end verification still outstanding.
7. **Next concrete task**: review PR #256 (subscribed to its activity — comments/CI will arrive automatically) alongside Codex's session-takeover/health-score PR into the same base; once both are satisfied and the EA is recompiled, re-run the original live demo scenario before considering a merge of either.
8. **Blockers**: none. Left as a draft per explicit instruction.

## cTrader connection & execution reliability audit (2026-12-13)

Branch `claude/ctrader-stability-fixes` from `claude/apex4traders-platform-v1` at `79382784` (after PR #252 merged). Commit `46f35c9`. PR opened as a draft against `claude/apex4traders-platform-v1`. Scope was deliberately restricted to cTrader code paths only — `apex-forex-bot/mt5/ApexBridge.mq5` and the MT5 bridge/adapter files were not touched, to avoid colliding with the parallel Codex MT5 work.

1. **Current branch and commits in order**: `claude/ctrader-stability-fixes`, one commit `46f35c9` ("fix: serialize cTrader token refresh per user to stop a false reconnect-required race") on top of `79382784`.
2. **Changed files**: `apex-forex-bot/apex/platform/ctrader_link.py` (modified, +72/-25); `apex-forex-bot/tests/test_ctrader_concurrent_refresh.py` (new).
3. **Tests**: `python apex-forex-bot/tests/test_platform_ctrader_link.py` and `test_platform_token_refresh.py` both pass unchanged; new `test_ctrader_concurrent_refresh.py` passes, and was confirmed to genuinely catch the bug by temporarily reverting the fix (5 explicit FAILs) and restoring it (all pass); full backend suite `python apex-forex-bot/tests/run_all.py` — same 14 pre-existing environment-only failures as the unmodified baseline (missing `redis` module / `TOKEN_ENCRYPTION_KEY` in this sandbox), no new failures; `web/` — `npx vitest run` 1365/1365 passed, `npx tsc --noEmit` clean, `npx eslint .` clean, `npm run build` succeeded.
4. **Failures**: none caused by this change. The 14 pre-existing `test_mt5_*`/`test_platform_payment_lease.py`/`test_integration_live.py`/`test_stream.py`/`test_trade_events.py`/`test_attribution.py`/`test_copilot_scope.py` failures are sandbox-environment-only (missing `redis`, missing encryption-key declarations), confirmed present on a clean checkout with no changes applied. Root `node --test tests/*.test.js` fails for all 6 files due to missing `node_modules`/`express` — pre-existing, unrelated sales-site product (`server.js`), not touched.
5. **Unverified integrations**: no `config-drift` script was found anywhere in the repo (`grep` for `config.drift`/`config_drift` only matched doc prose, not a runnable check) — this requirement from the task could not be executed because no such script exists; no Python lint config (`.flake8`/`ruff.toml`/`pyproject.toml`/`.pylintrc`) exists either, so no Python lint step was run.
6. **Security concerns**: none introduced. The fix narrows a race window; it does not change authorization, encryption, or broker-call semantics.
7. **Not-done / flagged items**: Only one bug was found and fixed (the OAuth refresh-token race in `access_token_for()`). The other lifecycle areas named in the task — WebSocket disconnect/heartbeat/auto-reconnect without duplicating subscriptions/orders, account selection/switching edge cases, Stop/Stop-and-close-all/single Close reliability, order placement/SL-TP modification/partial-fill/rejection/duplicate-submission-on-network-error — were read and audited in `apex/brokers/ctrader.py` (`_rpc`, `place_order`, `close_position`, connection pooling via `_conn_for`/`_drop_conn`) and `apex/user_loop.py` (`force_close`, ledger-claim-before-broker-call idempotency, `broker_result_ambiguous`) and found to already have mature, correct handling (idempotent ledger claims, safety-close on unprotectable positions, one-shot transparent reconnect only for read-only RPCs, never for order/close). No additional bugs were found there, so no further changes were made — this is an audit-passed, not an audit-skipped, result.
8. **The bug and the fix**: `access_token_for(user_id, ...)` in `apex/platform/ctrader_link.py` read-checked-refreshed the cTrader OAuth token with no locking. cTrader rotates (single-use) refresh tokens on every use, so two concurrent callers for the same user (two tabs, or a dashboard poll racing the background automation loop) near expiry could both read the same about-to-expire refresh token and both call the broker; the loser gets `invalid_grant`, which becomes `LinkError("REFRESH_FAILED")`, which `broker_read._open()` turns into a client-facing "reconnect the account" message AND calls `_link.mark_reconnect_required(user_id)` — a **sticky** flag never cleared except by a full reconnect. So ordinary concurrent polling could permanently lock a healthy connection. Fixed with a per-user lock (`_refresh_lock_for`) around the refresh critical section; the lock loser re-reads the record after acquiring the lock and returns the winner's fresh token instead of making a second, doomed broker call.
9. **Next concrete task**: review/merge the draft PR for `claude/ctrader-stability-fixes` once the parallel Codex MT5 PR has also landed on `claude/apex4traders-platform-v1`, to avoid a rebase race; if a real config-drift or Python-lint tool is ever added to the repo, re-run this branch against it.
10. **Blockers**: none. The PR was intentionally left as a draft, not merged, and nothing was deployed, per explicit instruction.

## MT5 Market Watch and platform labels (2026-12-13)

Branch `codex/mt5-multi-symbol-ui-audit` from `claude/apex4traders-platform-v1` at `0d80c1fb`. Implementation `d20d530e`.

- Under `apex-forex-bot/`, `mt5/ApexBridge.mq5` 2.20 reports visible instruments, quotes, specs and tickets. `apex/brokers/mt5_bridge.py` replaces each snapshot, requests candles on demand and checks raw symbols, volume, account and tickets. `apex/platform/broker_read.py` flags ambiguous variants. `apex/user_loop.py` passes the symbol into sizing.
- `tests/test_mt5_market_watch.py` exercises two contracts, watch changes and queued commands. Updated version checks in `test_mt5_{cutover_safety,decision_recovery,parity_fixes,round4_security_followups,round5_security_followups,round6_security_followups,round7_security_followups,session_lease}.py` and `test_news_filter_mt5.py`.
- Under `web/src/`, the accounts, connect/mt5, dashboard, positions, orders and trade pages, trade-model, accounts-duo, first-run, setup-summary, shell, state, status-bar, market-panel and use-api now follow the selected platform and its catalog. The landing page, waitlist-form and llms copy distinguish the MT5 demo bridge from cTrader. Regression tests cover connect/mt5, dashboard, trade, trade-model, first-run, shell, status-bar, landing and landing-identity.

Verification passed with 314 pytest cases, 314 standalone scripts, 135 Node tests, 1,365 web tests, config drift, lint, TypeScript and the Next.js build. The new bridge test failed as expected when quote routing was changed to always return the first symbol in a temporary copy. No remaining test failures. Google Fonts access was blocked, so the build used local Fontsource copies.

No deployment or broker interaction. No live settings changed. Duplicate canonical symbols block new entries and the engine allowlist still applies. The EA requires MetaEditor and an isolated MT5 demo terminal for compilation and end-to-end verification. Next, verify cross-symbol routing and Market Watch removal on that terminal before release.

## PR #248 conflict resolution (2026-12-13)

On `codex/ctrader-order-safety`, `9677420e` integrates platform base `96d6b063` with `52c35e7e`. Risk previews respect allocated capital and cTrader volume steps. Automatic and manual entries retain both brokers' volume and daily loss checks. The preview regression failed as expected when sizing used the full balance. Commit `e3e65a97` isolates the callback DNS test from public DNS and covers mixed answers.

Local verification passed with CI test settings for Python (313 pytest cases and 313 standalone files), 135 Node tests, 1,361 web tests, config drift, ESLint and TypeScript. The Next.js build passed using local Fontsource copies because Google Fonts was unreachable. No broker or terminal was exercised. No deployment or live settings changed. Next, review the PR and hosted CI results before any merge.

## MT5 order safety (2026-12-13)

Implementation `c64e06ed` on `codex/mt5-order-safety` targets `claude/apex4traders-platform-v1`.

- Under `apex-forex-bot/`, `apex/user_loop.py` checks daily headroom and passes stable open IDs. `apex/brokers/mt5_bridge.py` floors volume and checks stop and emergency state before queueing and delivery. `mt5/ApexBridge.mq5` reports finer steps and rejects undersized opens.
- `tests/test_mt5_order_safety.py` covers the four protections. `tests/test_mt5_lot_floor.py` now requires rejection below minimum. The full runner passed all 308 files. MT5 pytest passed 34 with 274 deselected and one AnyIO deprecation warning. No failures.
- A stop cannot recall a command already sent to the terminal. The EA has not been compiled or exercised against a broker here. Next, a reviewer with MetaEditor and an isolated demo terminal should verify the updated EA on a fractional-step symbol. No backend test blockers.

## MT5 pre-merge review fixes (2026-12-06)

- Branch: `claude/apex4traders-platform-v1`, based on `e7c870f3`.
- The four automatic MT5 exits defer bookkeeping to broker reconciliation.
  A resolved non-flat attempt can be renewed on a fresh matching snapshot.
  The queue CAS excludes parallel closes for the same ticket.
- Command IDs are globally reserved before assignment. Outcomes are bound
  to user, generation, account and decision. Drain before upgrading MT5 API
  workers and consult the [lifecycle](../apex-forex-bot/docs/mt5-command-id-lifecycle.md).
- Licensed cTrader containers still refuse unsafe startup. Follow the
  [migration guide](../apex-forex-bot/docs/CTRADER_CONTAINER_MIGRATION.md).
  The merge remains gated on protecting the old `latest` consumers.
  Publish an opt-in versioned tag or pin and migrate those consumers first.

## MT5 round 11 (2026-12-06)

- Branch: `claude/apex4traders-platform-v1`, based on `a7ba5b03`.
- ApexBridge v2.16 sends an attachment-specific session nonce. Queue CAS
  serializes lease admission with delivery. An expired lease cannot move
  while any previous delivery lacks a confirmed outcome.
- The trading assistant stores a ticket- and account-bound close proposal.
  Exact chat confirmation reuses its durable intent on retry.
- Verification: 297 Python test files, 1,335 web tests across 123 files, and
  TypeScript checking passed. MetaEditor compilation and a real VPS
  migration remain unverified.
- For cutover and recovery, use the [MT5 lifecycle](../apex-forex-bot/docs/mt5-command-id-lifecycle.md)
  and [VPS runbook](../apex-forex-bot/docs/MT5_VPS_MIGRATION.md).
  The release and live gate remain operator-owned.

## Claude research handoff to Codex (2026-11-30)

Owner's instruction: Codex takes over the remaining research and review work.
**The goal is correct evidence, not a number.** "Good results" is not a target and
nothing may be tuned until one appears. A finding of "no reliable advantage
demonstrated after modelled costs" is a valid, final result.

1. **Current branch:** `claude/research-sim-v2`, on top of `claude/session-gate-fix`
   (`0946f23c8`), on top of `claude/apex4traders-platform-v1` (`3e56e72d5`).
   Also pushed, no PR: `claude/skills-deps-dockerfile-nonroot` (`c4d8d6ba8`, skill
   dependency bumps and a non-root bot image). Throw-away `claude/security-scan-once`
   is still on the remote; the owner deletes it from his laptop.
2. **Current commit:** `3c8c23db2` (earlier: `fd3598aa2`, `d6ca2e65f`). All commits
   are unsigned, made only on the owner's explicit approval per batch.
3. **Completed:**
   - Session gate: `session_breakout` and `opening_range` no longer read the risk
     state in `strat["session"]`. The session is judged at the DECISION moment
     (bar open + timeframe) through `apex.market.session(hour)`, fail-closed on a
     bad timestamp, with an explicit fallback to the bar-open hour when the
     timeframe is unknown (live passes `cfg.TIMEFRAME`).
   - Research simulator `apex-forex-bot/research/`: mid series, ask/bid fills,
     pessimistic and optimistic intrabar bounds, costs in R per trade (normal,
     adverse, stress), fixed-geometry cost sensitivity (monotone) separate from full
     execution scenarios, walk-forward by year with purge and embargo of 200 bars,
     censored positions reported, per-trade export with exit time, week-block
     bootstrap, random baseline paired per strategy (symbol, side, entry session,
     year; one-position rule; 2000 seeded draws), complete H4 bars only on fixed UTC
     hours, counted exceptions, keyed signal cache, one-shot holdout guard for bars
     after 2026-11-30.
   - Result on 2020-2026 data (inspected many times, NOT a clean holdout): 28 cells
     "no reliable advantage demonstrated after modelled costs", 2 not testable (`evc`,
     no volume), 0 inconclusive. Largest cost-sensitivity t is 1.23 (H1 `fvg`) against
     a pre-registered bar of 3.79 over 336 cells.
4. **Changed files:** `apex-forex-bot/apex/strategy_extra.py` (gate);
   `apex-forex-bot/research/*` (simulator, 14 modules);
   `apex-forex-bot/tests/test_session_gate.py`, `tests/test_research_sim.py`.
   Not touched: `user_loop.py`, risk state, `live_gate`, `render.yaml`.
5. **Tests:** `test_session_gate.py` 156 checks; `test_research_sim.py` 161 checks
   plus 4 real-file checks (need `A4T_RESEARCH_DATA`, `_CACHE`, `_OUT`; otherwise
   skipped); both pass under `PYTHONIOENCODING=cp1252`. Backend suite 265 files, all
   pass except the known sandbox failure below.
6. **Failures:** `tests/test_fernet_compat.py` fails in the Claude sandbox only
   (known, not investigated here). No other failure.
7. **Unverified:** cost numbers are assumptions, not broker data; the quote type of
   the Twelve Data series (mid or other) is undocumented; H4 bars are UTC-aligned
   from that feed and not compared with real cTrader H4 bars; that live
   `candles[-1]` is the last CLOSED bar is inferred from logs, not read from code;
   the holdout guard has never run on real future data; the gate change makes these
   two strategies judge the last New York bar at 21:00 (closed), a live behaviour
   change for them; no volume, so volume-based inputs are untested.
8. **Security:** a Twelve Data API key was pasted into a chat during this work and
   must be rotated (it is not in the repo). Open from the earlier audit, owner-side:
   enable HSTS on the apex in Cloudflare; remove the unused `ORACLE_SSH_KEY` secret;
   rotate old-project secrets only if that project is still in use.
9. **Next concrete task (step 3):** for every signal of each strategy, measure the
   return after 1, 3, 6, 12 and 24 bars with no stop/target optimisation, on the
   same data and with the same cost, purge and baseline rules. If direction carries
   no information there, stop. Only then write at most 3-5 independent hypotheses
   with an economic rationale (volatility compression then expansion; a UTC-defined
   session breakout with the range built from the real session hours; pullback in an
   H4/D1 trend; mean reversion only in an identified range regime), freeze them in
   writing, and test each once. `_session_range()` still uses a rolling 16-bar window,
   not a real session range.
10. **Blockers:** (a) real spreads: a read-only collector on a cTrader demo account,
    by symbol, hour and session, labelled demo (the owner must run it; the assistant
    does not operate his broker); commission from broker metadata; slippage stays a
    conservative assumption. (b) a clean holdout only exists in data after
    2026-11-30. (c) the four frozen forward-test hypotheses are `vol_regime` H4,
    `breakout` H4, `opening_range` H4, `fvg` H1: do not optimise them.

### Update: step 3a done (forward returns, no exit rule)
- Module `research/forward.py` (+ `forward_run.py`, `forward_report.py`), 51 checks in
  `tests/test_research_forward.py`. Run: 140 cells (14 strategies x H1/H4 x horizons
  1, 3, 6, 12, 24). All 140: "no reliable information in the signal direction after
  modelled costs". 0 candidates, 0 inconclusive. Largest t +2.67 (H1 `vol_regime`, h=1,
  +0.006 R); bar for 140 cells is t >= 3.57. Three cells have naive t > 2 against
  about 3.2 expected by chance. H1 `zscore` is negative at every horizon from h=3.
- Conclusion for the next task: the signals carry no measurable direction
  information, so no exit design is worth building on them. New work should start
  from NEW, economically motivated hypotheses (item 9), not from these 14 signals.
- Unchanged caveats: costs are assumptions, no clean holdout, feed quote type
  undocumented, H4 bars are not the broker's.

### Owner decisions already taken
- `mean_reversion`, `trend`, `zscore` stay in code and the internal catalogue, marked
  "No reliable advantage demonstrated after modelled costs". Not shown to clients as
  validated strategies. No further parameter rounds without a structurally new idea.
- `zscore` on the demo test account (user `2dfcc8a6`, XAUUSD 1h) is a frozen,
  pre-registered forward test: 2026-11-30 to 2027-01-25, minimum 20 signals (fewer is
  "inconclusive"), no parameter change after losses, weeks without trades reported,
  the existing 2% daily stop is the only stop, any owner intervention logged as a
  deviation. Do not stop or modify the automation without the owner.
- Standing rules: demo only, live trading stays closed, no profit claims or invented
  numbers, no design change without the owner, never the owner's main account.

## Current Codex security-fix session (2026-11-09)

1. **Current branch:** `codex/security-findings-fix`, based on
   `claude/apex4traders-platform-v1`.
2. **Current commits:** `30f34407` (migration and backup rewrap) and
   `cb0d3805` (fail-closed broker runtime reads and structural backup checks);
   CI for this branch is not yet run.
3. **Completed:** added explicit, optimistic-concurrency migration for legacy
   plaintext user secrets; production reads now fail closed for unmigrated
   user and platform broker values; backup dumps rewrap legacy plaintext and
   verification rejects plaintext string/JSON sensitive fields; added
   regression coverage and a maintenance script for both namespaces.
4. **Changed files:** `apex-forex-bot/apex/user_store.py`,
   `apex-forex-bot/apex/backup.py`,
   `apex-forex-bot/apex/platform/ctrader_link.py`,
   `apex-forex-bot/apex/platform/admin_audit.py`,
   `apex-forex-bot/tests/test_accounts_at_rest.py`,
   `apex-forex-bot/tests/test_backup_restore.py`,
   `apex-forex-bot/scripts/migrate_sensitive_records.py`.
5. **Tests:** `tests/test_accounts_at_rest.py`,
   `tests/test_backup_restore.py`, `tests/test_platform_ctrader_link.py`,
   and `tests/test_platform_admin_audit.py` passed; the migration script
   `--help` also passed with UTF-8 output settings. A local UTF-8-compatible per-file sweep
   passed `225/225` files with no failures or timeouts. The official
   `tests/run_all.py` first hit the Windows child-output decoding bug in
   `test_access_gates_loop.py`; the UTF-8 rerun was stopped after the long
   suite remained in progress. Do not call the full gate green until CI
   confirms it.
6. **Failures:** the legacy Stripe webhook finding remains unpatched because
   it is in `server.js`, the separate legacy bot/sales service that this
   platform branch is forbidden to edit. The source finding is confirmed:
   `checkout.session.completed` does not require paid status, exact amount,
   currency, or a payment intent.
7. **Unverified integrations:** no production migration was run; no provider
   dashboard, Redis data, Stripe secret, or account token was read. Stripe
   provider connectivity is not verified.
8. **Security:** the platform-side plaintext exposure is fail-closed after an
   explicit migration. The legacy Stripe finding and the old Telegram/sales
   service remain owner/legacy-stream work; do not deploy this patch until CI
   is green and the owner authorises it.
9. **Next task:** commit/push this patch, run all four CI jobs, and open a PR;
   separately route the `server.js` Stripe fix to its allowed legacy branch.
10. **Blockers:** production migration requires the owner/operator to run the
    new script with the existing Fernet key; the Stripe fix requires an
    explicit exception/legacy branch because `server.js` is out of scope here.


## This branch merged origin/claude/apex4traders-platform-v1

This branch merged `origin/claude/apex4traders-platform-v1`, which includes the live hard gate (PR #34, merge `f9daa69`) and the live rule guard (PR #35, `4931d53ef`). This merge does not change or loosen the live gate. Live trading is not available.

## This is the live-gate session's record

The text under this heading is that session's record, written before merge. Its blockers stay as that session wrote them.

## Current session (2026-10-24)

The sections below this one are historical. Several of them still say live
trading is not implemented and that the founder price is 499 USD. Those lines
are not the current state. This section is. The price is **497 USD** (49700
minor units); the single source of truth is `billing.APPROVED_PRICE_MINOR` (49700 minor units, usd) in `apex-forex-bot/apex/platform/billing.py`.

1. **Branch:** `cursor/live-trading-hard-gate-fa29`, opened off `claude/apex4traders-platform-v1` at `89e040e177d14e7be242fb4b14d8d26b539e123f`. Not merged. Not deployed.
2. **Commit assessed:** `4c2b53e73395796a82b83f9dd3070eee67349683`. The commit that adds this section is documentation only.
3. **Completed:** A fail-closed live gate. A live order is refused unless the existing locks still allow it and the server has all of: published legal, refund and tax terms that the client accepted at the current versions; a confirmed lifetime licence (49700 cents, `founder_lifetime`) written by a confirmed payment or an operator; and an operator approval of that client's live-account request. Unknown reads are closed. The checks run in `live_execution.authorize_order` (the door `gates.authorize_order` already calls), in `place()`, in `entitlement.capability` (`me.execution.liveGate`), and in `automation._preflight` when the broker says the account is live. Checkout still returns 501. `public_offer().checkoutImplemented` is false. A client can accept terms and request a connection at `/live`. An operator listed in `A4T_OPERATOR_USER_IDS` (empty by default) can publish, decide and record a licence at `/live/review`. Consent uses `audit.record_consent_change`.
4. **Changed files:**
   - `apex-forex-bot/apex/platform/live_gate.py` — the gate, the records, and the HTTP routes.
   - `apex-forex-bot/apex/platform/live_execution.py` — `order_block` on both doors, after entitlement and before the pilot.
   - `apex-forex-bot/apex/platform/entitlement.py` — `live_readiness` and `liveGate` on every capability. Live `canAutomate` requires the gate.
   - `apex-forex-bot/apex/platform/automation.py` — a live start asks the gate after the broker mode.
   - `apex-forex-bot/apex/platform/billing.py` — `checkoutImplemented`; a signed 49700 usd lifetime charge writes the paid record; a missing amount does not; a full revoke clears it.
   - `apex-forex-bot/apex/platform/api.py` — authenticated `/live` routes.
   - `apex-forex-bot/tests/test_platform_live_gate.py` — each condition alone, default closed, existing founder licence, redaction, operator versus client, payment.
   - `apex-forex-bot/tests/test_platform_entitlement.py`, `test_platform_live_execution.py`, `test_platform_billing.py`, `test_platform_mode_verify.py` — the new refusal, and the harnesses that already walk past it.
   - `web/src/lib/api.ts`, `web/src/components/app/live-access.tsx`, `web/src/app/(app)/live/page.tsx`, `web/src/app/(app)/live/review/page.tsx`, dashboard, licence, pricing, nav, routes — the server verdict, and "Live purchase is not yet open" while checkout is 501.
5. **Tests:** `python3 apex-forex-bot/tests/run_all.py` — `ALL 219 TEST FILES PASSED` (exit 0). `cd web && npm test` — `Test Files 47 passed (47)`, `Tests 722 passed | 7 skipped (729)` (exit 0). `npx tsc --noEmit` — exit 0. `npx eslint src` — exit 0, `5 problems (0 errors, 5 warnings)` in files this change did not touch (`connect/page.tsx`, `starter-condition.test.ts`, `logo.tsx`, `e2e.test.ts`). `npm run build` — exit 0, Next.js 16.4.2, routes include `/live` and `/live/review`.
6. **Failures:** none in that run.
7. **Unverified:** no browser walk of `/live` or `/live/review`. No real cTrader order. No real Stripe charge. No Render env. `A4T_LIVE_EXECUTION` and `APEX_ALLOW_LIVE_ACCOUNTS` were not set.
8. **Security:** live stays closed by default. `licence.revoke` does not stop a loop that is already running. The thirteen `risk_gates` still run only in `place()`, which has no production caller; the engine path does not run them. Checkout cannot charge. Operator ids are an env list, empty means nobody.
9. **Next task:** do not open live. The next owner decision is the legal text (L1–L8) and the tax position (D5–D6), not another code path.
10. **Blockers before live can be switched on,** each owner-only unless noted:
    - Legal pages L1–L8 are still drafts with `[TO BE CONFIRMED]`. Unblocks when the owner publishes real text and an operator records those versions.
    - Tax D5–D6 is not settled. Unblocks when the owner confirms the tax position and an operator publishes the tax terms.
    - No payment provider. Checkout creation is now implemented in `stripe_checkout.py` but ships dark: it answers 503 until both gates are set and 501 until Stripe variables are set. Unblocks with the sandbox pass in `docs/STRIPE_SANDBOX_RUNBOOK.md`, then the owner's decision to set the gates.
    - Real-broker smoke X1 has not been run for a live order. Unblocks with a smoke on the operator's own live account at minimum size, after the gate is actually open.
    - Monitoring X7 and a restore drill X8 are not done.
    - The release switch and `APEX_ALLOW_LIVE_ACCOUNTS` stay off until the owner flips them, on the operator's own account first.
    - `licence.revoke` does not stop a running loop. A kill that reaches the loop is still separate work.
    - `risk_gates` are not on the engine path. Wiring them was deliberately not part of this change.

**State at:** `94c6c0b` on `claude/apex4traders-platform-v1`

## This is the demo-journey session's record

## This session (2026-10-24) — demo client journey

The ten protocol fields for this session only. The historical body below is unchanged.

1. **Current branch:** `cursor/demo-e2e-audit-37c1` (off `claude/apex4traders-platform-v1`).
2. **Current commit:** `ea5bcba14` (audit and this section). Code tip underneath is `f17921fc9`. Test counts were taken there; this documentation does not change them. A later commit that only records this SHA does not change the counts either.
3. **Completed work:** Client fixes for the demo journey: PKCE exchange on `/auth/callback`, sign-up when a session already exists, confirm-page states, unconfirmed-email notice, failed sign-out, settings broker error and confirmation resend, `invalidateBrokerViews` after account changes, dashboard refresh set, failed notification marks, and a 720px wrap rule for `.seg`. Audit: `docs/DEMO_E2E_AUDIT.md`.
4. **Changed files:** `web/src/app/auth/callback/page.tsx` (+ test), `web/src/app/signup/page.tsx` (+ test), `web/src/app/auth/confirm/page.tsx` (+ test), `web/src/components/app/shell.tsx` (+ test), `web/src/app/globals.css`, `web/src/app/(app)/settings/page.tsx` (+ test), `web/src/lib/use-api.ts` (+ test), `web/src/app/(app)/accounts/page.tsx`, `web/src/app/(app)/connect/page.tsx` (+ test), `web/src/app/(app)/dashboard/page.tsx` (+ test), `web/src/app/(app)/notifications/page.tsx` (+ test), `docs/DEMO_E2E_AUDIT.md`, this file. `.claude/helpers/hook-handler.cjs` was edited locally so Cursor hooks return JSON and was **not** committed.
5. **Tests and exact results:** `python3 tests/run_all.py` in `apex-forex-bot`: `ALL 218 TEST FILES PASSED`. That script globs `tests/test_*.py` only (not subfolders); every `test_*.py` in the tree is in that directory, so none were skipped. `npm test` in `web`: 50 files, **740 passed, 7 skipped, 0 failed**. The 7 skips are pre-existing cases in `web/src/app/content.test.ts` (privacy-policy statements), not new skips. `npx tsc --noEmit`: exit 0. `npx eslint src`: exit 0, 0 errors (pre-existing warnings only). `npm run build`: compiled, 26 static pages.
6. **Failures:** none in those commands after Python dependencies from `requirements.txt` were installed. The first `npm test` failed only because `web/src/test/e2e.test.ts` could not import `requests`; after `pip install -r apex-forex-bot/requirements.txt` the suite passed.
7. **Unverified integrations:** real Supabase SMTP, real cTrader demo OAuth, and any browser render at 390×844 or 1440×900. No screenshots.
8. **Security concerns:** the local hook file prints `{"permission":"allow"}` for safe commands and `{"permission":"deny",...}` for the existing dangerous patterns. It is uncommitted on purpose. Do not commit it, and do not treat exit code 1 as a deny — Cursor fail-opens on that code; deny has to be JSON on exit 0.
9. **Next concrete task:** the owner sends one real confirmation email and completes one cTrader demo OAuth, then checks the status strip, positions, and orders on that account at 390px and 1440px.
10. **Blockers:** SMTP and a cTrader demo app the owner controls. Nothing in this session can send mail or log into the broker.

---

**State at:** `f17921fc9` on `cursor/demo-e2e-audit-37c1` (code). Historical body below still says `94c6c0b`; that line is the old session, not this one.
**Date:** 2026-10-04 (body written 2026-09-30; corrected in place since)

> **Where this file is NOT the authority.** `docs/RELEASE_READINESS.md` owns
> the status of blocker X1 and of every gate. This file restated that status
> once, went stale within two days, and a later session acted on the stale
> copy. Status that moves lives in one place; this file links to it.
> **What "assessed at" means here.** The commit named is the one the tree was in
> when these numbers were produced. The commit that updates this line changes
> only documentation, so the numbers still hold at it — that is the convention,
> and it is the reason the SHA is a commit rather than "latest".


Read **`docs/CODEX_CLAUDE_PROTOCOL.md`** first — it is the normative working
agreement and it defines the contract this document has to satisfy. Then this
file, then `docs/RELEASE_READINESS.md`. Everything else is detail.

---

## 1. Where this actually is

A rule-driven trading automation platform, connected to cTrader, that runs on
**demo accounts only**.

**As of 2026-09-27 this platform has spoken to the real cTrader.** A real
broker demo account (`47765456`) was authorised, its authorization code
exchanged, its account list read, and the connection written — repeatedly,
from a phone and a PC, against the deployed services. The sentence that stood
here for two days, "nothing has ever run against a real broker", is no longer
true and has been removed rather than softened.

What that closes and what it does not is in §1g.

| | |
|---|---|
| Tests | 168 backend files, 255 web tests, build clean, lint 0 errors, 0 npm vulnerabilities |
| Private demo beta | **NOT YET**, but narrower than this line used to say. Reads, preview on real bars and the controls are all proven against the real broker; the screens were walked on 2026-10-04 with nothing connected. `docs/RELEASE_READINESS.md` gate 1 is the authority; see §2 |
| Public beta | **NO** |
| Taking money | **NO** — 497 USD one-time founder offer recorded, checkout still off |
| Live trading | **NO**, and not implemented |

## 1b. What phases A–E of 2026-09-25 changed

Four audits were run that had never been run. Each found something real.

| Audit | Finding |
|---|---|
| `npm audit` | **1 critical + 5 high.** Two unauthenticated RCEs in `next`, plus a middleware/proxy bypass — and this app enforces auth in middleware, so that one was an authentication bypass here. Fixed: next 16.2.7 → 16.3.6, now 0 vulnerabilities. |
| Route audit | **`/configurator` was gated.** It is the previous checkout's return URL, kept so an old receipt does not 404, and it was redirecting those visitors to a login page for an account they do not have. Fixed. |
| Copy-audit self-audit | **The allowlist was a hole 25 files wide.** Per-file exemptions meant `/terms` was exempt from the rule banning the old brand's support address. 14 of 25 entries needed no exemption at all. Restructured to per-rule. |
| `pip-audit` | Advisories in `cryptography`, `protobuf`, `pyOpenSSL`, `Twisted` — **all hard-pinned by `ctrader-open-api==0.9.2`**, whose newest release is 0.9.2 (0.9.3 was yanked). **Resolved since:** the generated `_pb2` stubs were vendored (`apex/ctrader_proto/`, MIT, provenance recorded) and the SDK dependency dropped, which freed four pins, not two. `protobuf==6.33.5` clears all three advisories; measured with pip-audit rather than assumed. |

And the deployment picture was read from the live Render account for the first
time. There was no service for this platform. **There is now** — see §1c.

## 1c. Deployment: this branch IS deployed, as of 2026-09-26

Two services were created for the platform and deploy this branch:

| Service | ID | URL |
|---|---|---|
| `apex4traders-api` | `srv-das11onlk1mc73dtj1fg` | <https://apex4traders-api.onrender.com> |
| `apex4traders-web` | `srv-das11tfavr4c738irjv0` | <https://apex4traders-web.onrender.com> |

Plus a Key Value store, `apex4traders-store` (`red-das1cb59fdbs73bf68g0`,
noeviction). `autoDeploy` is **off** on both: every deploy is triggered
deliberately, and a push is therefore not a release.

`/readyz` reports all checks `ok`, shared store Redis (not the memory
fallback), live trading off.

**The legacy the web app bot service is untouched and must stay that way.** It
deploys a different branch. The Fernet-token masking in `apex/redact.py`
protects that bot's logs and is still not live, because it is on the wrong
branch for the service that runs it — that has not changed.

`docs/DEPLOYMENT_READINESS.md` has the full picture: what two services would be
needed, every variable as a name and a placeholder, and the fact that the health
check path is empty on all three existing services so Render has no signal to
restart on.

No service was created or changed. That is an owner decision with a cost.

## 1d. How to re-run the browser pass

The audit harness lives in the scratchpad, not the repository, and it survives
between sessions in this container:

```
scratchpad/audit/serve.py    real apex.platform.api.handle() + a GoTrue stand-in, port 3001
scratchpad/audit/shoot.js    21 routes at 1440x900, 7 at 390x844
scratchpad/audit/verify.js   signed-OUT public/protected classification
```

```bash
export AUDIT_DATA_DIR=<scratchpad>/audit/data
cd <scratchpad>/audit && python3 serve.py &          # 3001
cd web && NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:3001 \
  NEXT_PUBLIC_SUPABASE_ANON_KEY=audit-anon-key \
  NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:3001 \
  npm run build && PORT=3000 npm run start &
cd <scratchpad>/audit && node shoot.js && node verify.js
```

Chromium is at `/opt/pw-browsers/chromium-1194/chrome-linux/chrome`. Do **not**
run `playwright install`. Run `verify.js` too, not only `shoot.js`: `shoot.js`
signs in first, so it cannot see a public route that has been wrongly gated —
which is exactly the bug that was found.

## 1e. Session of 2026-09-26 — deployment prepared, TLS answered, scrub done

### The TLS question is settled, and it corrected me

Yesterday's assessment said the pinned-dependency exposure was "the TLS session
to cTrader". **Wrong.** `apex/brokers/ctrader.py` opens its own socket with
`ssl.create_default_context()` — CERT_REQUIRED, check_hostname, `server_hostname`
passed — against the SYSTEM OpenSSL, not the wheel's. pyOpenSSL and Twisted are
not on any path this product executes; they are dragged in because the SDK's
`__init__.py` imports its client eagerly.

Separate finding: **the SDK's own `Client` is `VERIFY_NONE`** (measured —
`trustRoot=None`, `verify=False`). We do not use it.
`tests/test_broker_tls_posture.py` now keeps it that way, because switching to
the SDK's client looks like a simplification and silently turns certificate
verification off. Four mutations killed.

Tested combinations are in `docs/DEPLOYMENT_READINESS.md` §6. The one that
matters: **pyOpenSSL 26 + newest cryptography is BROKEN** (`AttributeError:
GEN_EMAIL`), which is what "fix the advisory" would have produced if applied
blind. Recommended minimal change is `protobuf==3.20.2`, tested, **not applied**
because requirements.txt is the live bot's and this branch is not deployed, so
it would take effect whenever the branches converge without anybody deciding.

### Deployment prepared, not applied

`docs/deploy/render-apex4traders.yaml` — `apex4traders-api` (root
`apex-forex-bot`, `/healthz`) and `apex4traders-web` (root `web`, `npm ci`).
Deliberately not the root `render.yaml`, which Render reads and would act on.
Both name the platform branch with `autoDeploy: false`, so nothing here can
restart the legacy trading loop. `tests/test_platform_blueprint.py` validates it
against the repository — the bot's own blueprint already failed exactly this way
by omitting `rootDir`.

### The legacy identifiers are scrubbed, on the bot's own branch

`claude/arcads-external-api-gexx7-6n4pr9`, commits `fd1acb491` and `f566c6629`.
28 files, synthetic same-shape values, 142/142 bot tests still pass. That branch
is **not** the one Render deploys (`…-gExX7` is), checked before switching.

One file deliberately untouched: `nova/config/nova.json5` — `allowFrom:
["7585109158"]` is live configuration deciding who may use the tool. Scrubbing
it would revoke access, not scrub an identifier. Moving it to an environment
variable is the right fix and a separate change.

**History not rewritten.** Purging needs a force push over shared history.

**My error, recorded:** `git add -A` on that branch swept in 113 `ui-audit/`
screenshots (15 MB). Untracked and gitignored in `f566c6629`; the previous
commit's history still holds them. The platform branch already gitignored
`ui-audit/`, which is why it never happened here.

## 1f. Codex review decisions — settled, do not re-open

Review of handoff #2, 2026-09-26. These are decided; a next session that
re-litigates them is wasting the review.

| Question | Decision |
|---|---|
| `protobuf` 3.20.1 → 3.20.2 | Decided **apply**, and it turned out **not implementable** — `ctrader-open-api==0.9.2` pins `protobuf==3.20.1`, so the bump makes `pip install -r requirements.txt` fail with ResolutionImpossible. Reverted, guarded by a test, and the only real route (vendor the `_pb2` stubs) is written up in `docs/DEPLOYMENT_READINESS.md` §6. **Back to Codex.** |
| pyOpenSSL / cryptography | **Do not raise now.** Off our execution path; the 26 + newest-cryptography pairing is broken. |
| Render topology | **Two separate services** for the platform. Do **not** merge the platform into the the web app bot's service. |
| Git history rewrite for the scrubbed identifiers | **Not now.** |
| `nova/config/nova.json5` `allowFrom` → env var | **Later**, as a separate change on the bot's branch. |
| Empty health check path on the three existing services | **Fixed separately** on the legacy deployment, not from here. |

Two required fixes came with it and are done:

1. **`tests/test_broker_tls_posture.py` missed three spellings** of reaching the
   SDK's `Client` — the submodule import, `from … import client` then
   `client.Client`, and `import … as c` then `c.Client`. All three were
   confirmed by mutation before the fix. It now resolves aliases rather than
   matching names, catches nine variants including `getattr`, and is itself
   tested against five legitimate constructs so it cannot be deleted for crying
   wolf. Commit `495fed056`.
2. **Stale release docs** — this file said `c95e5d7df` and
   `RELEASE_READINESS.md` said `6f35dcd7f` with `160 / 160`. Both now name
   `495fed056` with the current counts, and both state what "assessed at" means
   so the next reader can tell a deliberate SHA from a forgotten one.

## 1g. Session of 2026-09-27 — the OAuth flow met the real cTrader

Deployed to `apex4traders-api` and `apex4traders-web` throughout. Five defects,
each found in production, each with the evidence that found it.

| # | Defect | How it was found |
|---|---|---|
| 1 | **cTrader's authorization code expires in ONE MINUTE.** The flow parked it at the callback and exchanged it on a second, human-timed click. Rate-limited on that button, the owner waited for the window to roll and came back to a dead code — answered `ACCESS_DENIED`, which names credentials and means nothing of the kind. A day went into suspecting a correct client secret. | cTrader's own docs, after the guess-and-check had been exhausted. The deprecated the web app module exchanges in its callback, which is why the legacy bot works on the same application and the same credentials. |
| 2 | `RATE_LIMITED` reported the WINDOW LENGTH (a flat 60) whichever second of the minute it was, and the message said only "wait a moment". | Reading the limiter after the owner hit it twice. |
| 3 | **The nonce was lost at login.** The middleware put only the pathname in `next=`, and cTrader opens in a new tab whose `sessionStorage` is empty — so `?n=` was the only record of the attempt. A lapsed session during the round trip lost it. Fixing it exposed a pre-existing **open redirect**: `next` went straight into `router.push`. | Reading the middleware while implementing observability. |
| 4 | A finished connection still showed **"Step 1 — authorise"**, because the heading was chosen from `pending`, which is cleared on success. The owner pressed Connect again five seconds after succeeding. | **The server log.** First defect in this flow found without a photograph of a phone. |
| 5 | Finishing an **already-finished** attempt answered `NOT_READY` — "this connection has not come back from cTrader yet" — about one that had come back, been exchanged and been written. | The server log, by the diagnostic id the owner read off the screen. |

**The instrument that made 4 and 5 possible:** `apex/platform/linklog.py`.
Every step of the link now says what happened, keyed by an attempt id —
`HMAC(nonce)[:8]`, surfaced to the client as `diagnosticId` — so a failure is
reported by reading eight characters aloud instead of sending a screenshot of
a page with a live session on it. `tests/test_platform_linklog.py` drives the
real flow with sentinel credentials and greps everything the process printed;
five deliberate leaks were planted and all five failed it.

**Also shipped:** `docs/MT5_CLOUD_CONNECTOR_SPIKE.md` and
`apex/platform/brokers/` — a platform-neutral provider contract plus
read-only MT4 and MT5 skeletons behind env flags, wired to nothing. See §1h.

**A pre-existing hole closed:** `test_platform_live_invariants.py` enumerated
modules with `os.listdir`, so anything in a subpackage escaped every check in
it. It now walks.

### What is still open on the flow

The owner reports pressing "I have approved — finish" with **no request
reaching the server** — `ctrader/status` polls from the same page keep
arriving, so the page is alive and authenticated. `complete()` opened with a
bare `if (!nonce) return;`, the only path through that function that produces
neither a request nor a message; it now reports `NO_PENDING`. Whether that was
the cause is **not yet confirmed by evidence**, and must not be written up as
if it were.

Independently, the connect page now offers an escape route that does not go
through that button: when an account is already connected, the step-2 card
says so, names it, and links to `/accounts`.

### Follow-up on PR #6 — connected state and smoke selection

Codex could not post an inline GitHub review comment from this environment:
the GitHub connector returned `403 Resource not accessible by integration`.
The review finding was applied directly in two commits on this branch:

| Commit | Change |
|---|---|
| `214fe94` | The Connect page now lets the server's `connected` verdict beat a local `pending` nonce. `sessionStorage` is a recovery aid, not the source of truth, so a stale pending attempt can no longer keep an already-linked client in the finish flow. The cTrader smoke script also accepts optional `SMOKE_SELECT_CTID` and selects that account through `ctrader_link.select_account` before read checks. |
| `0965cfa` | `SMOKE_SELECT_CTID` now refuses unless the selected account actually becomes the selected demo account. A mismatch or live selected mode stops with exit 2 before any broker reads. |

Tests run after these commits:

| Command | Result |
|---|---|
| `python tests/test_smoke_harness.py` | Pass |
| `python tests/test_platform_live_invariants.py` | Pass, live execution remains unreachable across 28 platform modules |

Web tests were not run in this environment. `npm ci` repeatedly failed or
stalled on network package download (`ECONNRESET`), before `vitest`, `next` or
`eslint` were installed. That is a verification gap, not a claim that web tests
pass.

### Follow-up on 2026-09-29 — missing completion nonce is no longer ambiguous

Commit `d144ace` moves `NO_PENDING` into the backend as well as the browser.
If `ctrader/complete` is reached without a nonce, it now logs
`complete.no_pending` with only the redacted user reference and returns
`NO_PENDING` instead of collapsing into `STATE_UNKNOWN`. That separates a
client/page state problem from a stale, guessed, expired or lost pending record
when reading production logs.

Tests run after this commit:

| Command | Result |
|---|---|
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_ctrader_link.py` | Pass |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_linklog.py` | Pass, no OAuth code/token/secret/nonce/user-id leaks in link logs |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_live_invariants.py` | Pass, live execution remains unreachable across 28 platform modules |

The same commit also makes `test_platform_ctrader_link.py` read the deprecated
legacy OAuth module as UTF-8 explicitly, so the Windows test run does not fail
on source text before it reaches the platform assertions.

### Follow-up on 2026-09-30 — release identity and MT4/MT5 skeletons

Commits after the real broker-read pass:

| Commit | Change |
|---|---|
| `50eae57` | `/healthz`, `/readyz` and authenticated system diagnostics include safe release metadata when Render exposes it, so a smoke test can confirm which commit is deployed. |
| `65ddd67` | The smoke-test and Render setup docs now require checking the deployed commit before interpreting broker smoke results. |
| `cdbe833` | Adds an MT4 cloud-provider skeleton beside MT5. Both are read-only, hidden from routes and UI, unverified by default, and cannot place orders. |

Tests run after `cdbe833`:

| Command | Result |
|---|---|
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_provider_safety.py` | Pass, MT4/MT5 providers stay hidden and read-only |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_live_invariants.py` | Pass, live execution remains unreachable across 29 platform modules |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_http.py` | Pass |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_entitlement.py` | Pass |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_smoke_harness.py` | Pass |

Web tests were still not runnable in this Windows worktree because
`web/node_modules` exists without `vitest`; earlier `npm ci` attempts stalled or
failed on network package download. Treat that as a verification gap, not a
pass.


### Follow-up on 2026-09-30 — browser walkthrough contract

Commit after `a36e234`:

| Commit | Change |
|---|---|
| `5fb0a1a` | Adds a static cTrader browser-walkthrough contract test. It verifies the repo still exposes UI anchors for connect diagnostics, account selection, live-account blocking, server execution verdict, chart evidence, preview, and journal no-order states. It does not replace the real browser/phone smoke pass. |

Tests run after `5fb0a1a`:

| Command | Result |
|---|---|
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_ctrader_browser_walkthrough_contract.py` | Pass |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_provider_safety.py` | Pass, MT4/MT5 providers remain hidden and read-only |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_live_invariants.py` | Pass, live execution remains unreachable across 29 platform modules |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_smoke_harness.py` | Pass |

### Follow-up on 2026-09-30 — web dependency restore and verification

Commit after `1fe3498`:

| Commit | Change |
|---|---|
| `cec3771` | Removes an unused connected-account variable from the cTrader connect page, after local ESLint surfaced it. No product behavior changes. |

Verification after `cec3771`:

| Command | Result |
|---|---|
| `npm ci --prefer-offline --fetch-retries=2` in `web/` | Pass; 540 packages installed, 541 audited, 0 vulnerabilities. Warned that `unrs-resolver@1.12.2` has an install script not covered by `allowScripts`; no approval or policy change was made. |
| `npm run build` in `web/` | Pass; Next 16.3.6 generated 24 routes. Warned that the `middleware` file convention is deprecated in favor of `proxy`. |
| `npx eslint src --format stylish` in `web/` | Pass with 0 errors and 8 warnings: existing `<img>` warnings in `components/blocks/hero-section-{1,2}.tsx` and one `no-unused-expressions` warning in `src/test/e2e.test.ts`. |
| `npm test` / `npx vitest run src/app/routes.test.ts --reporter=verbose` | Not verified locally. Vitest starts under Windows Node `v24.20.0` but does not report completion before manual interruption; no product test failure was produced. |

### Follow-up on 2026-09-30 — one-time founder offer recorded, checkout still gated

Commit after `22e4bc8`:

| Commit | Change |
|---|---|
| `PENDING` | Records the owner decision that demo remains free and the paid offer is a one-time Founder Lifetime unlock at 497 USD (written as 499 at the time; corrected). Billing defaults then described `49900` / `usd` (superseded: the code and every later record use `49700`, i.e. 497 USD) / `founder_lifetime` / `one_time`, but checkout still fails readiness unless both `A4T_CHECKOUT_ENABLED` and `A4T_AUTHENTICATED_CHECKOUT_ENABLED` are explicitly set. The legacy browser checkout route also refuses before creating a Stripe PaymentIntent unless the authenticated-checkout gate is set. No payment activation was performed. A follow-up also adds the authenticated `/api/v1/billing/checkout` route shape, but it returns 503 while checkout is off and 501 even when both gates are set, so it cannot charge yet. |

Tests run after `PENDING`:

| Command | Result |
|---|---|
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_billing.py` | Pass; webhook remains the only grant path, the offer is one-time founder access, `/api/v1/billing/checkout` cannot charge yet, and the browser checkout route has the authenticated-checkout gate before Stripe PaymentIntent creation. |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_health.py` | Pass; checkout enabled without `A4T_AUTHENTICATED_CHECKOUT_ENABLED` refuses readiness. |`r`n| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_http.py` | Pass; platform HTTP routes still behave after adding the checkout route shape. |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_entitlement.py` | Pass; demo remains free and paid live still unlocks no live execution in this release. |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_platform_live_invariants.py` | Pass; live execution remains unreachable across 29 platform modules. |
| `PYTHONIOENCODING=utf-8 python apex-forex-bot/tests/test_product_copy.py` | Pass; 127 files audited, no profit promise or live-trading-available claim. |
| `npx eslint src --format stylish` in `web/` | Pass with 0 errors and 8 existing warnings. |
| `npm run build` in `web/` | Pass; Next generated 24 routes. |
## 1h. MT4/MT5: the finding that decides the approach

MetaTrader 4 and MetaTrader 5 have no first-party machine interface for third parties that fits this product. The only
approach meeting "no install, works from a phone" is a cloud vendor running
the terminals.

MetaApi's provisioning documents the password field as: *"The password can be
either investor password for read-only access or master password to enable
trading features."* An investor password **cannot place, modify or close an
order** — the broker refuses. So a read-only MT4/MT5 connector is read-only
because the credential cannot trade, not because our code says so. That
survives a bug here, a mistake in the gates, and a compromise of the vendor.

The privacy cost is real and is written down rather than managed away: the
client hands a broker credential to a third party, it cannot be revoked per
integration, and it is **worse than cTrader's OAuth** on exactly the axis
clients care about.

## 2. The one thing to do next

**Walk the eleven steps of `docs/CTRADER_DEMO_SMOKE_TEST.md` in a browser.**

The read half is done. On **2026-09-30**, from the deployed instance, against
demo account **…456**:

| Step | Result |
|---|---|
| `capability` | `canAutomate: true`, `liveExecutionEnabled: false`, badge `DEMO` |
| `balance` | read from the broker |
| `positions` | read; the empty list is a fact, not a missing key |
| `orders` | read |
| `candles` | **199 closed EURUSD 15m bars**, OHLC and a time on each, ascending, latest `1790736300` = 02:45:00 UTC, aligned to a 15m boundary |

199 of 200 is the correct answer, not a shortfall: `get_candles` asks for 200
over a 205-period window, and the 200th bar was still forming when the run
happened (~03:08 UTC, so 03:00's bar was open and 02:45's was the last closed
one).

`ctrader/select` has now been called in production, so the sentence that it
never had is no longer true.

> **STOP — this section was out of date and it misled a later session.**
>
> What follows was written on 2026-09-30 and was overtaken two days later.
> On **2026-10-04** a session read it, believed it, told the owner the
> controls had never run, and asked him to decide how to build a harness
> that already existed. **`docs/RELEASE_READINESS.md` is the authority on
> X1, not this file.** Read it first and do not restate its status here.
>
> What actually happened after this was written:
>
> | Date | What ran |
> |---|---|
> | 2026-10-02 | **Preview on real bars.** Rule `0b1c97f1`, live candles, answered `HOLD` with the condition that stopped it. 15/15, exit 0. |
> | 2026-10-02 | **The controls, against the real broker.** `scripts/smoke_ctrader_controls.py`, demo …456, **16/16**. It found three real bugs, now fixed (`0d4c973`, `8583543`). Gate 1 closed in `ec54e81`. |
> | 2026-10-04 | **The screens, in a browser.** Eleven routes at 1440px and 390px, signed in through the real login form. Three real defects found and fixed — see below. |

**What is still unproven, and it is not small:**

- **The screens WITH A CONNECTED ACCOUNT.** The 2026-10-04 walk-through ran
  against a local API with no broker connection, so every screen was walked in
  its *not-connected* state. What that proves is real — every route renders, no
  console error, no failed request, no horizontal overflow at 390px, and it
  found three defects no test could have (the app was still wearing the old
  teal palette, the phone status row hid the licence chip and the demo badge
  behind 201px of clipped overflow, and four identical filled buttons competed
  on a first visit). What it does **not** show is a chart with real bars, a
  populated positions table, a DEMO badge on a selected account, or the
  activation path with a licence. Those need a session on the deployed
  instance with a connected demo account.
- **Nobody has watched the engine evaluate a rule and report a decision.** The
  controls run logged no read errors underneath it, which is strong evidence
  the engine can see the account. It is not the same statement, and the gate
  says so.

Nothing in the code is known to be missing for either. They are **unproven**,
which is a different thing from broken, and must not be reported as the same
thing — and, as the box above shows, a stale "unproven" is just as costly as a
false "proven".

## 3. What is blocked on the owner, not on engineering

| # | Decision | Effect while unanswered |
|---|---|---|
| D5 | Tax handling | Checkout remains off until tax handling is decided |
| D6 | Is paid access part of beta at all? | Demo remains free; paid founder unlock is planned but not active |
| L1–L2 | Legal entity, address, company number, governing law | Placeholders in the product |
| L3 | Support contact address | The old one belonged to another brand and was removed, not replaced |
| L4 | Refund policy | The webhook already revokes on refund |
| L6–L8 | Hosting, data region, sub-processors, retention, data-subject rights | Placeholders |

`grep -rn "TO BE CONFIRMED" web/src` shows them in the product.
`docs/LEGAL_LAUNCH_BLOCKERS.md` and `docs/PAYMENT_AND_LICENCE_DECISIONS.md`
have the detail.

## 4. Decisions already taken, that a next session must not undo

**Demo access is free, and it is free in the code.** A client with no licence
record is `free_demo` and can build, activate and run a rule on a demo
account. A licence means `paid_live`. A **revoked** licence still blocks
everything, including demo — that is the one lever support has, and a free
tier that routed around it would be decorative.

**A paid plan unlocks nothing in this release.** `paid_live` + a live account
is refused exactly as `free_demo` + a live account is, because there is no
execution path behind it. All four combinations are tested. If somebody
"fixes" this by relaxing a check, `tests/test_platform_entitlement.py` fails.

**Live trading is refused in three independent places** — the environment
gate, the entitlement layer reading the stored link record, and the resolved
connection's own mode. Each is tested with the other two disabled, because
removing one of them left every test green the first time.

**The server decides what a client may do.** `GET /api/v1/me` carries an
`execution` block. The UI renders it. Do not reassemble that verdict in the
browser from a licence state and an account mode: it is one decision, and a
second implementation of it is one that can disagree with the server that
actually refuses.

**Nothing is invented.** No broker data, no market data, no balances, no
positions, no performance. An empty list is a fact and says so; an
unavailable read says which. `tests/test_product_copy.py` and
`src/app/content.test.ts` enforce the copy side of this.

## 5. Conventions this codebase actually follows

- **Every material change has a test, and the test is mutated to prove it
  fails.** 24 mutations in phases E–H, 24 killed. One survived the first
  round and the test was strengthened rather than the mutation dropped.
- **Refusals carry a code the UI branches on**, never English to match
  against.
- **Transport modules do transport.** `apex/platform/*` is tested with no
  socket anywhere near it; `apex/bot.py` reads a request and writes a reply.
- **Unknown is a third value.** The evaluator's three-valued logic, and
  `account_mode`'s `unknown`, are never folded into `false` or `demo`.
- **Fail closed.** `user_store._is_production()` treats anything
  unrecognised as production.
- **English in the repository**, except `AGENTS.md` and
  `docs/CODEX_REVIEW_A_B_C.md`, which are agent-coordination and historical
  records. `tests/test_product_copy.py` has the full allowlist with reasons.

## 5b. Live execution: the claim is now structural

`docs/LIVE_EXECUTION_SPECIFICATION.md` is what a live milestone must contain
before one real order is placed. Nothing in it is implemented and it authorises
nothing.

The central fact is stronger than "live trading is disabled":
`apex/platform/bridge.py`, the only module that can ask a broker to place an
order, **is imported by nothing in production** — its sole importer is its own
test. `bridge.submit` is unreachable, not gated.

`tests/test_platform_live_invariants.py` proves that on the AST, including the
transitive import closure of `automation`, the API and `preview`. It also
asserts `live_execution_enabled` returns a literal `False` with no name
referenced and nothing called, so it cannot quietly become configurable.

**When somebody wires the bridge up, that test fails. The failure is the review
gate — do not resolve it by relaxing the test.** The specification says the
file must be rewritten by that milestone, not deleted.

## 6. Known gaps, stated rather than hidden

| Gap | Where |
|---|---|
| ~~**The automation CONTROLS and the SCREENS have not been run against the broker.**~~ **Overtaken.** Controls: 16/16 against demo …456 on 2026-10-02, three real bugs found and fixed, gate 1 closed. Preview on real bars: 15/15, same day. Screens: eleven routes walked in a browser on 2026-10-04, three defects found and fixed. What remains is the screens **with a connected account** — see §2 | `docs/RELEASE_READINESS.md` is the authority; §2 here has the dates |
| ~~The real TLS handshake has not been verified~~ — **it is verified, and nobody had looked.** The deployed API logs it at every start: `[API] broker reachable: TLSv1.3 to demo.ctraderapi.com:5035, certificate verified` — seen on 2026-09-27, 2026-09-30 and 2026-10-01. It stays unverifiable from a development container, where the inspecting proxy resets raw TLS on a non-HTTP port; that is a property of the container, not of the broker path | the deployment's own startup log; `scripts/check_ctrader_tls.py` for an on-demand check |
| ~~`/readyz` has never answered from a deployed instance~~ — **it has**, 2026-10-03: supabase, encryption, shared store (redis, 8ms), rate limit, cTrader OAuth and dev flags all ok; billing skipped because checkout is off | `docs/LAUNCH_QA_REPORT.md` |
| An active rule cannot be edited; editing must create a version | same |
| No volume and no indicator overlay on the chart, both for stated reasons | same, and `docs/CHART_DEPENDENCY_DECISION.md` |
| Several rule fields are recorded but not enforced by the engine | labelled at the input in the rule builder |
| Webhook idempotency is weaker without Redis | `docs/PRODUCTION_RUNBOOK.md` §2 |
| Checkout creation is a Next.js route with no verified session | `web/src/app/api/create-payment-intent/route.ts` — must move behind the platform API before it is ever enabled |
| The broker connector pins a vulnerable TLS stack and cannot be raised | `docs/DEPLOYMENT_READINESS.md` §6 — needs X1 to verify any override |
| A POST to an `/api/` route without a session gets a 307 to `/login`, not JSON | The middleware matcher covers `/api/*`. Harmless while checkout is off; wrong contract if it is ever enabled |
| ~~Nothing on this branch is deployed~~ — **it is.** Both services deploy this branch; `/healthz` carries the live commit and `/readyz` answers from the deployed instance with every check ok (verified 2026-10-03) | §1c |

## 6b. Security concern with no fix yet: identifiers in the legacy bot

A tree-wide scan on 2026-09-26 found the owner's own cTrader account number
(`47765456`) and the web app chat ids in tracked files. Protocol §9 forbids
committing account numbers, so this is recorded rather than passed over.

| File | What |
|---|---|
| `apex-forex-bot/apex/account_mode.py` | account number in a doc comment |
| `apex-forex-bot/apex/user_loop.py` | same |
| `apex-forex-bot/apex/copilot.py` | chat id in a doc comment |
| `apex-forex-bot/scripts/backfill_trades.py` | chat id in a usage example |
| `apex-forex-bot/scripts/mark_journal_artefacts.py` | chat id in a docstring |
| `apex-forex-bot/tests/test_access_gates_loop.py` | both ids as test fixtures |
| `HANDOFF.md` (root) | chat id in prose |

**Scope:** all of these are in the **legacy the web app bot**, added between
2026-08-15 and 2026-09-03. The platform is clean — zero occurrences in
`apex-forex-bot/apex/platform/` or `web/src/`, asserted by scan.

**Not acted on, deliberately.** They are the owner's own identifiers rather
than a third party's; several are load-bearing test fixtures for the other
product; and purging them from history is a destructive rewrite that needs
approval. Changing another work stream's tests from this branch would also
conflict with whoever is working on it.

**For Codex to rule on:** whether these are acceptable (the owner's own ids, in
a private repository) or whether the bot's files should be scrubbed on its own
branch. If scrubbed, the test fixtures need synthetic ids and the history
question is separate from the working-tree question.

The secret scan itself was clean: the four pattern matches were documentation
showing regexes (`AKIA[0-9A-Z]{16}`, a Kubernetes `-----BEGIN PRIVATE KEY-----`
example, a PGP regex in an agent definition), none of them a real credential,
and none in the product.

## Roadmap, Codex items — 2026-11-09

### cTrader callback hardening — `codex/ctrader-oauth-fix`

- Done locally: the web cTrader callback now returns automatically to the
  authenticated app with the one-time nonce and finish ticket, while keeping
  a visible manual fallback. The retired Telegram callback fails closed in
  production, the legacy Telegram bot module is retired on the base branch,
  and legacy error text is HTML-escaped, length-bounded, and covered by a
  restrictive CSP meta tag.
- Branch head: `1ad55681` (rebased onto base commit `55de3d82`). Tests:
  `py -3 tests/run_all.py` — 248 test files passed; targeted OAuth,
  platform-server, cTrader and legacy-hardening scripts passed. In `web`,
  `npx tsc --noEmit`, `npx eslint .` (0 errors, 2 existing unused-directive
  warnings plus one existing unused variable), `npx vitest run` (109 files,
  1,146 passed, 7 skipped) and
  `npx next build` passed.
- Codex Security standard scan `0cbf9b8d-00fb-4564-9ed5-1b0837e657f1`
  completed on the pre-rebase snapshot with two remaining findings: HIGH
  legacy Stripe fulfillment does not verify paid status/amount (blocked by
  the no-`server.js` rule), and MEDIUM legacy plaintext broker-token
  compatibility (needs a controlled production migration and token rotation).
  A fresh head scan was attempted but could not pass the host's unknown worker
  slot preflight; do not treat the older report as a clean final-head scan.
- CI: PR #168 head `80809f287810a2a950dec7d0e8457c8e38e5e880` is green on
  run 490 (`python`, `node`, `web`, and `config-drift`).
- Partial: browser retest after this patch is still pending; no deploy or
  provider-dashboard changes were made. The production callback still needs
  the owner's approved deploy and a read-only smoke test.

- Done: PR #159 merged as `6751b16b54bf40db737c73999e15ae44758c8b80`.
  Cross-tab signup confirmation now uses the implicit Supabase flow, the
  callback imports the one-time session into the cookie-backed client, and
  Backtest only offers active rules. The Settings resend test now mocks the
  implicit client.
- CI: green on head `7787e793b6f8df65d82ca559618a93cd2bf863d7` — `node`,
  `config-drift`, `python`, and `web` all passed.
- Deploy: web service `srv-das11tfavr4c738irjv0` is live on
  `6751b16b54bf40db737c73999e15ae44758c8b80`. API was not changed or
  redeployed. `/healthz`, `/`, and `/signup` returned 200; no new Render
  error logs were found after deploy start.
- Partial: the full local Vitest run was interrupted after the targeted
  Settings suite passed; CI web passed the complete suite. `tests/run_all.py`
  remains unverified locally on Windows.
- Next: run the fresh confirmation walkthrough and demo-only cTrader smoke
  check; keep live trading and checkout closed.

## 7. Hard limits

- **Do not merge to `main`.** It is old and divergent.
- **Do not deploy publicly.**
- **Do not enable live trading**, and do not add a path towards it. It is a
  separate milestone with its own review.
- **Do not put a secret in a commit, a log, a document, a screenshot or a
  test.** `apex/redact.py` masks known shapes on the way out; that is a
  safety net, not the plan.
- **Do not invent broker data**, and do not replace a failed integration with
  a fixture.
- **Do not report something as working that has not been run.** The whole
  point of the release documents is that they distinguish *tested* from
  *unproven*, and one sentence that blurs the two undoes all of it.

## 8. Where things are

```
apex-forex-bot/apex/platform/   the platform: api, entitlement, health,
                                ctrader_link, automation, evaluator, billing,
                                licence, ratelimit, store
apex-forex-bot/scripts/         operational scripts, including the smoke test
apex-forex-bot/tests/           159 files, run with tests/run_all.py
web/src/app/                    Next.js routes; (app)/ is the signed-in shell
web/src/components/app/         shell, tables, rule builder, plain language
web/src/lib/api.ts              the one way the client talks to the backend
docs/                           decisions, runbooks, readiness
```

Read `docs/RELEASE_READINESS.md` for the gates,
`docs/PRODUCTION_RUNBOOK.md` for operating it, `docs/BETA_CONFIGURATION.md`
for standing up a beta, and `docs/CTRADER_DEMO_SMOKE_TEST.md` for the thing
to do next.

## Roadmap, Claude items (2026-11-04, tracking issue #112)

The owner's list of 20 premium-product items is split between Claude and Codex.
Codex's half and its prompt: `docs/CODEX_ROADMAP_PROMPT.md`. Status of Claude's
ten:

| # | Item | State |
|---|---|---|
| 1 | Rule versions: list, compare, go back | Done: `store.versions/revert_to_version`, `ruledoc.diff`, Version history panel (#114). Revert opens a draft; frozen versions are never rewritten. |
| 2 | Explain each decision | Done for rule previews: `platform/explain.py`, `WhyBlock` on the rule page (#115). Not yet on journal entries or live decisions. |
| 10 | Journal tags and comments | Done: `journal_notes.py`, `journal/{id}/note`, panel on the journal page (#117). Notes are erased and exported with the journal. CSV of visible rows already existed. PDF export and weekly review not built. |
| 13 | Approvals | Done: `ifApprove` / `ifIgnore` on the approval card (#116). Expiry, duplicate prevention, stale refusal and audit already existed. |
| 14 | Safe presets | Nothing to build: `strategy_catalog.py` already states what each does, decides and refuses. |
| 15 | Strategy health | Partly: evidence wording per group (#119). Deviation from backtest and regime change need Codex item 4. |
| 17 | Rearrangeable dashboard | Not started. |
| 18 | Mobile control | Partly: a Stop link in the top bar on every page (#120). Approve/refuse and incidents on mobile not reviewed. |
| 19 | Alerts by category | Partly: categories existed; added a Needs attention view (#118). |
| 20 | Audit export | Exists: Settings, Your data (`account/export`, JSON). No PDF. |

Rules kept: live switches, checkout flags and env vars untouched; every refusal
is explained or left "unknown", never guessed; a failed read is shown as failed.

# Roadmap, Codex items

## Platform bug-fix scan — 2026-11-07

Branch: `codex/platform-bugs-performance-reads`, based on
`claude/apex4traders-platform-v1`. Commits: `6d4d31a9` (cTrader read
authorization recovery), `b14fe3bf` (broker-state UI), and `cce27c2d`
(actionable reconnect flow). Not deployed and not merged. CI has not been run
for these commits yet.

Done in this slice:

- cTrader connection pooling now keys sockets by a non-secret access-token
  fingerprint as well as environment and account. Dropping an account closes
  every token-bound socket, so a refreshed token or another user's token cannot
  reuse an authenticated session. Plain-script isolation tests cover this.
- Broker authorization failures, including `INVALID_REQUEST ... not
  authorized`, persist one safe reconnect-needed state per user and return
  `reauth_required` to performance, positions, orders and candle reads. Raw
  broker errors are not stored or returned. Loop diagnostics use a state-change
  logger with capped backoff instead of flooding logs.
- `/me` now carries the server's operator decision. The app shell no longer
  probes `live/queue` on every route, so ordinary users do not create repeated
  403 responses; the review route remains protected.
- Dashboard and account status surfaces show one actionable cTrader reconnect
  step. Dependent market/positions/orders panels use compact account-selection
  copy rather than repeating connection notices.
- Health score marks broker-dependent checks as not applicable when no account
  is connected and says `Connect a cTrader account to check data and session.`
  without calling that state a failure. Web and Python regressions were added.

Verification:

- Targeted Python checks pass: connection-pool isolation, broker auth state,
  roadmap modules, platform API, cTrader link flow and token refresh.
- Required `python3 tests/run_all.py` could not start on this Windows host
  (`python3` is not installed). `python tests/run_all.py` also hit the host's
  cp1252 subprocess decoding before completion; no source or runner workaround
  was made.
- Required web checks were attempted but are blocked by the incomplete local
  `web/node_modules`: TypeScript, ESLint, Vitest and Next build dependencies
  are missing. CI must be treated as authoritative; these commits are not
  “done” until all four jobs are green.

Still partial / next:

- No connected cTrader account was available for a read-only production-like
  smoke walk of Performance, Trades, Positions, Orders and Risk. Run that only
  with the owner's already-authorized demo account, never by bypassing auth.
- Push this branch after the normal rebase, inspect all four CI jobs, and fix
  forward if needed. Do not deploy, change environment variables/flags, or
  expose multi-account controls.

Current branch: `claude/apex4traders-platform-v1`
Current commit: `abbf8b7`
CI: green on all four Tests jobs (python, node, web, config-drift) for `abbf8b7` (run `42253243668`).

Done in this slice:

- Item 4, Realistic Backtest — `ce390bc`: shared-evaluator rule runs now include net profit, drawdown, profit factor, expectancy, average win/loss, losing streak, recovery factor, equity curve, monthly results, long/short breakdown, and an honest not-modelled list. The web screen renders the equity curve and unknown metrics as unknown.
- Item 5, Forward Testing — `43be736`, `49b586b`, and `d7574a2`: the screen uses the caller's active rule and latest readable candle, records per-user hypothetical events, and separates signal, decision and execution fields. The platform server now runs a bounded read-only watcher that evaluates each active rule on closed candles, deduplicates bars, and resolves pending hypothetical executions against a later readable bid/ask with directional slippage. No order path is called.
- Item 6, Advanced Risk Guard — `43be736`: weekly loss, drawdown, consecutive losses and trades today are derived from broker trades/account reads; unreadable values block with named reasons. “Stop new entries only” is display-only.
- Item 7, Portfolio Risk Map — `ce390bc`: currency exposure, correlated pairs and loss-if-every-readable-stop-hits are reported; unreadable stops remain excluded from totals and the gap scenario remains unknown without a supplied gap.
- Item 8, Multi-account — `ce390bc`: isolation tests now exercise a `user_store` persistence adapter in addition to the in-memory reference. The UI remains off and no cross-account automation control was added.
- Item 9, Broker-agnostic rule layer — `43be736` and `49b586b`: symbol, price and balance come from the selected rule/account; minimum lot, lot step, contract size, digits and minimum stop distance are shown with sources. Unknown broker metadata stays unknown.
- Item 11, Incident Center — `ce390bc`: observed incidents persist per user with start time, affected scope, system action, trader action requirement and recovery field. They live in the owned user record and therefore follow account export/erasure.
- Item 12, Automation health — `ce390bc`: health inputs now come from token expiry, rule validation, latest candle age and the real shared-store probe; unknown dependencies lower the score.
- Item 16, Anti-overfitting — `43be736`: condition, trade and period counts are derived from the active rule, backtest/trade history and rule versions; changes after losses are flagged from stored timestamps.
- Landing product-first pass — `9482cde`, `5d734ab`: replaced the hero platform-logo stage with a static product preview showing rule conditions, account state and demo review; moved cTrader/MetaTrader cards into a discreet Platforms section; added the three-step How it works flow, audience cards, FAQ accordion, risk warning and contact placeholders; added 390px nav/layout guards and removed internal development copy from the public surface.
- Platform copy pass — `4485473`, `75e6673`, `771c43d`, `9992176`, `0c98b61`: clarified strategy selection, rule setup, dashboard and risk/stop-loss explanations, kept accessible labels and legacy contract phrases covered by tests, and cleared web lint blockers without touching live paths.

Still partial:

- Item 3, Strategy Replay — `ce390bc` and `ba587b1`: the backend and web cursor view explain met/unmet/unknown conditions, hypothetical entry and stop without look-ahead. The web screen now reads the selected bar on Step or “Explain current bar” and shows failed/unknown evidence explicitly.
- Item 5, Forward Testing — `d7574a2`: the server-owned watcher and persistence path are implemented and covered by a plain-script test. A live cTrader demo smoke check is still an operational follow-up; broker read failures remain failed/unknown and do not create events.
- Item 4, Backtest — sessions, news, partial fills, rejected orders, market impact and stale-data modelling remain explicitly listed as not modelled.

Item 3/5 UI design pass — `ba587b1` and `fd4cfc0`: shared simulation read states, replay evidence, and result cards are split into files below 500 lines and retain the Trades/Health card hierarchy at mobile widths. No multi-account UI was added.

Local verification: `test_ctrader_browser_walkthrough_contract.py` passes locally. The Windows Python runner cannot complete because the local process encoding/fixture subprocess is not compatible; the required web commands were attempted but local `node_modules` is incomplete (`tsc`, `eslint`, `vitest`, `next build` unavailable). CI is authoritative and green for all four jobs on `0c98b61`.

Next: run an operational cTrader demo smoke check for the read-only watcher and add remaining honest backtest assumptions only when the engine can actually model them. Do not deploy, change env vars/flags, or expose multi-account controls.
## Roadmap, Codex items — new-client flow (2026-11-08)

Branch: `codex/new-client-flow-signup-demo`, based on
`claude/apex4traders-platform-v1`.

Commits:

- `4c035317` — canonical confirmation/reset redirects and readable auth errors;
- `2eadbd3f` — updated resend-error contract test;
- `cbcaed85` — merged the base resend component and its canonical redirect/error
  behavior;
- `839a9113` — handoff update;
- `adac861e` — final verification/test contract update.

Files changed include the Supabase redirect/error helpers, auth screens and
resend component under `web/src/`, plus `docs/SUPABASE_OAUTH_SETUP.md`.
The base branch already contains the cTrader account refresh entry point from
PR #151; this branch does not duplicate that backend path.

What is covered:

- Signup rejects malformed email/short passwords locally, prevents duplicate
  submit, keeps the check-email state, and offers resend with a human wait
  message for rate limits.
- Confirmation, password-reset, settings resend and social auth callbacks use
  the canonical production origin (`https://www.apex4traders.com`) while
  preserving localhost for local development. Expired callback errors link to
  a new confirmation request and sign-in.
- The existing Accounts “Refresh accounts with cTrader” path remains on the
  base branch and was not replaced or bypassed.

Checks:

- Python targeted auth/platform scripts from the base branch were not changed
  in this slice; the new auth behavior is covered by the web contracts below.
- Web targeted Vitest: 6 files / 27 tests passed, including the login,
  signup, callback, settings-resend, canonical-redirect and error-message
  contracts.
- Full web Vitest: 104 files passed, 1,087 tests passed, 25 skipped; the
  existing `src/test/e2e.test.ts` is the only remaining failure because Windows
  resolved `python` to the Microsoft Store alias (exit 9009), before the API
  test could start.
- Web ESLint: 0 errors, 2 existing warnings. `npx tsc --noEmit` and
  `npx next build` completed successfully; the build completed its TypeScript
  check and generated 43 routes.
- `python tests/run_all.py` could not complete on this Windows runner: its
  subprocess text decoder hit a cp1252 byte and then the runner dereferenced a
  missing stderr value. This is a runner/encoding failure, not a failing
  assertion from the changed tests.

Not verified here: real Supabase/Brevo inbox delivery, a real confirmation link
in a second browser, a real cTrader OAuth login/account selection, provider
dashboard redirect allowlists, or deployment CI. No provider dashboard,
environment variable, secret, live account, or order was read or changed. The
owner must set/confirm Supabase Site URL and redirect allowlist entries from
`docs/SUPABASE_OAUTH_SETUP.md`, verify the Brevo sender/domain, and run the
throwaway-mail and demo-account browser walkthrough before calling the journey
complete. CI on the pushed branch is still pending.

## Rate-limit follow-up — 2026-11-08

Branch: `codex/new-client-flow-signup-demo`, based on
`claude/apex4traders-platform-v1`.

The web client previously throttled each historical endpoint independently. A
dashboard, chart and journal could therefore spend the shared candles budget
in one burst even though every individual path respected its own interval.
`web/src/lib/use-api.ts` now applies a shared 2.2-second cadence to candles,
trades, symbols and minimum-lot reads, including manual reloads. Failed reads
remain failures; a server-provided retry window is still respected. A completed
request is no longer reused as an in-flight flight during a forced refresh.

`web/src/lib/use-api.test.ts` proves that separate historical paths and a
forced reload queue behind the shared budget. The server-side 30/minute limit
was not raised and no environment variable or flag was changed. A one-second
server rate-limit window is not safe to promise: the server's retry value is
authoritative, and retrying earlier would increase the refusals.

Implementation commit: `9108faa9` (rebased onto the current base and Claude's auth review).

Verification for this follow-up: the targeted `use-api` suite passed (21/21),
TypeScript, ESLint (0 errors; the two existing connect-page warnings remain),
and `next build` passed locally. Full Vitest: 105 files passed, 1,093 tests
passed, 25 skipped; the existing `src/test/e2e.test.ts` remains the only
failure because Windows resolved `python` to the Microsoft Store alias (exit
9009), before the API test could start. CI must be treated as authoritative.
No deployment was made.

## Audit repair — 2026-11-08

Branch: `codex/new-client-flow-signup-demo`.

Repaired the read-only backtest boundary. The API now resolves the selected
active rule from the authenticated user's store and refuses with
`RULE_REQUIRED` when it cannot read one; a browser-posted rule document is no
longer accepted as the source of trading terms. The Backtest screen now sends
only `ruleDocId` and the bounded candle snapshot. Added regression coverage for
both ownership and refusal behavior in `tests/test_platform_roadmap_modules.py`.

Files changed:

- `apex-forex-bot/apex/platform/api.py` — server-owned rule resolution for
  backtests;
- `apex-forex-bot/tests/test_platform_roadmap_modules.py` — forged-rule and
  missing-rule tests;
- `web/src/components/app/simulation-views.tsx` — send the rule id, not a
  browser rule copy.
- `web/src/components/app/simulation-result-cards.tsx` — render a 200 response
  with `status: unavailable` as an explicit failed read, not a sizing card;
- `web/src/components/app/simulation-views.test.tsx` — regression coverage for
  that unavailable-data response.

Verification: `test_platform_roadmap_modules.py` (23 checks, including the two
new API checks), `test_platform_api.py`,
`test_platform_security_hardening.py`, `test_platform_ctrader_link.py` and
`test_platform_rate_limit.py` passed. The full Python runner remains blocked by
the Windows encoding/subprocess harness failure recorded above. Web `tsc`,
ESLint and Vitest could not run in this worktree because `web/node_modules/.bin`
is incomplete; no web pass is claimed. The Codex Security standard scan is
still running and has not produced a clean verdict.

Unfixed audit items: root `server.js` has dependency advisories and
unauthenticated provider-cost routes, but it is outside the allowed platform
file boundary and must be handled by the owner/Claude on the legacy service.
No deploy, provider-dashboard change, environment/flag change, live action or
order was performed.

Next: run CI on the pushed patch, then review the remaining production risk-map
and rule-layer broker-read failures with real server logs before changing any
fallback behavior. Keep unknown data failed/unknown and do not deploy from
Codex.

## New-client walkthrough repairs — 2026-11-08

Branch: `codex/new-client-flow-signup-demo-repair`, commit `6689bb10`, based on
`claude/apex4traders-platform-v1`.

The production walkthrough found two concrete client-flow defects. A signup
confirmation opened from Mailinator in a new tab showed Supabase's PKCE
verifier error, even though the account could later sign in. The signup and
resend paths now use an implicit confirmation redirect that works without the
original tab's verifier; `/auth/callback` imports that one-time session into
the normal cookie-backed client and keeps an expired/invalid link readable.
Backtest now filters the selector to active rules, matching the API's
server-owned rule boundary instead of offering draft or paused rules that
would be refused.

Files changed:

- `web/src/lib/supabase/client.ts` — explicit implicit-flow client for email
  confirmation only;
- `web/src/app/signup/page.tsx` and
  `web/src/components/auth/resend-confirmation.tsx` — use the cross-tab-safe
  confirmation path;
- `web/src/app/auth/callback/page.tsx` — import and clear implicit sessions;
- `web/src/components/app/simulation-views.tsx` — active-only Backtest rules;
- corresponding signup, callback and simulation regression tests.

The walkthrough also reached cTrader's authorization page with one live and
two demo accounts checked by default. No authorization was submitted and no
live account was changed. A follow-up should make the pre-authorization
warning and demo-first selection explicit without weakening live gates.

Local verification after these changes: targeted web Vitest (24 tests),
`npx tsc --noEmit`, `npx eslint .`, and `npx next build` passed. The five
targeted Python platform suites passed. `tests/run_all.py` was attempted with
UTF-8 but hung in the Windows subprocess harness and was interrupted; this is
not a green full-suite claim. CI has not yet been run on the new commit. The
security scan is still incomplete, and the legacy `server.js` dependency and
provider-cost findings remain outside this branch's allowed files.

No deploy, provider-dashboard change, environment/flag change, live action or
order was performed. The original Codex branch already had unrelated remote
commits, so this repair was pushed without force-updating it. Open a PR from
`codex/new-client-flow-signup-demo-repair` into the Claude base, read all four
CI jobs, then run a fresh confirmation walkthrough and a cTrader demo-only
smoke check.

## Launch-readiness test portability — 2026-11-09

Branch: `codex/launch-readiness-qa2`, based on
`claude/apex4traders-platform-v1` at `ff36fcea9bdf5567e88ece20f177757437869570`.

This pass fixes two local test-harness failures that blocked a trustworthy
Windows pre-launch run without changing production trading behavior:

- `web/src/test/e2e.test.ts` uses the Windows Python launcher (`py -3`) and
  passes `PYTHONUTF8=1` to the backend fixture; Unix CI remains on `python3`.
- `apex-forex-bot/scripts/loadtest_loops.py` reads current and peak RSS through
  `GetProcessMemoryInfo` on Windows, while keeping `/proc` and `resource`
  behavior on Unix.

Targeted verification: load-test harness passed; real backend e2e passed 18/18;
web TypeScript, ESLint (0 errors, 2 existing warnings) and Next build passed.
The full Vitest run passed: 109 files, 1,146 tests passed and 7 skipped.
No deploy, environment/flag, provider-dashboard, live action or order was
performed.

The full Python runner passed: all 280 test files passed under the Windows
UTF-8 launcher. Commit `6b564473` was pushed and its GitHub Tests workflow
run 475 is green across all four jobs: web, python, node and config-drift.
Production email confirmation and cTrader OAuth still need a real end-to-end
smoke test.

## Deploy record — 2026-11-09

Owner explicitly authorized deploy. PR #163 was squash-merged into
`claude/apex4traders-platform-v1` as `5bb8b4f99053555db6d42bfd265b99be364afec0`.
Render workspace `tea-d7i5tnaqqhas738sjhf0` deployed that commit manually to
`apex4traders-web` (`dep-dbovjc6i0phs73eussd0`) and `apex4traders-api`
(`dep-dbovjcjm8hqs73f5l6p0`); both reached `live`.

Post-deploy checks: API `/healthz`, public homepage, signup page and Render
web URL all returned HTTP 200. Web logs had no errors. API startup logged one
`revival_failed` / `ENGINE_REFUSED` ownership handoff event while the previous
instance was still active; the service remained healthy and no further error
was observed. Live execution remained disabled and no order or environment
setting was changed.

## Supabase and Render handoff follow-up — 2026-11-10

Branch: `codex/render-lease-shutdown-fix`, based on
`claude/apex4traders-platform-v1` at `b5e1dbb058b36cb71508efb1187f9c30c1ab6ac7`.

Supabase was checked read-only. The project reports healthy; the site URL is
`https://www.apex4traders.com`; the allowlist contains the production web
origins; email confirmation is enabled; and custom SMTP through Brevo is
enabled. No dashboard setting, secret, environment variable, or provider
configuration was changed.

Render API deployment of `b5e1dbb` was live and `/healthz` returned 200. The
single startup `ENGINE_REFUSED` record was the expected overlap while the old
instance still owned the durable automation lease. This patch keeps that
cross-instance handoff refusal retry-safe but prevents it from creating an
error alert; other engine refusals remain actionable.

Files changed:

- `apex-forex-bot/apex/platform/automation.py` — classify only the explicit
  “another instance already owns this loop” refusal as a quiet handoff state;
- `apex-forex-bot/tests/test_ops_alerts.py` — regression coverage for that
  refusal and safe redaction.

Targeted local verification passed: `test_ops_alerts.py`,
`test_supervisor_revive_stale_lease.py`, and `test_platform_shutdown_release.py`.
The repository runner was also started with UTF-8; the stock Windows runner
hit its existing subprocess/encoding and shutdown-harness limitations, so no
full-suite green claim is made until CI runs. No deploy was made for this
branch.

Next: rebase before push, open a PR into the Claude base, and read all four CI
jobs. If CI is green and the owner explicitly requests deploy, deploy only the
API service and verify its live state, `/healthz`, public pages, and post-deploy
logs. Keep live trading, checkout, provider settings, and environment values
unchanged.

## Landing hero video — 2026-11-10

Branch: `codex/landing-hero-video`, based on
`claude/apex4traders-platform-v1` at `f5ed49044027bb1bbbeef16a036c06a079010cfe`.

The generated Apex4Traders intro is now a local, muted, looping hero video at
`web/public/video/apex4traders-hero.mp4`. The opening visual uses the same
graphite, lilac and orchid family as the dashboard, keeps the existing product
preview and all product, platform, pricing and FAQ sections, and hides the
secondary screenshot on narrow screens to keep the first view clear at 390px.
The hero pill no longer uses a blur filter. Reduced-motion users receive the
static branded card instead of autoplaying video.

Files changed:

- `web/src/components/marketing/hero-intro-video.tsx`;
- `web/src/components/marketing/hero-intro-video.module.css`;
- `web/src/components/marketing/hero-stage.tsx`;
- `web/src/components/marketing/hero-stage.module.css`;
- `web/src/app/landing.test.tsx`;
- `web/public/video/apex4traders-hero.mp4` (2,314,465 bytes).

Local checks: `npx tsc --noEmit` passed; `npx eslint .` passed with three
pre-existing warnings and zero errors; targeted Vitest passed 7/7 tests;
`npx next build` passed (47 routes). Full Vitest was attempted but the local
Windows process did not finish cleanly; the targeted landing suites passed.
`python -X utf8 tests/run_all.py` remains blocked by the repository's existing
Windows subprocess/encoding failure (`UnicodeDecodeError` and a `None` stderr
path); no full Python green claim is made. CI is still required before this
commit is considered complete.

No provider settings, environment values, payment paths, live gates, orders or
deploys were changed in this web-only pass. Next: commit, pull/rebase before
push, open the PR into the Claude base, read all four CI jobs, then deploy only
the web service if the owner still wants this landing change live.

The first live smoke check found that `/video/apex4traders-hero.mp4` was being
intercepted by the auth middleware and returning HTML. The follow-up fix adds
`mp4` and `webm` to the static-asset matcher exclusion and covers that path in
`web/src/app/seo.test.ts`. Follow-up commit `21464f81` was pushed as PR #173,
squash-merged into the platform branch as `b2b144ec`, and passed all four CI
jobs (python, node, web, config-drift). Follow-up local checks passed:
TypeScript, ESLint (0 errors; 3 existing warnings), targeted Vitest 13/13,
and Next build (47 routes).

Render web deploy `dep-dbphbaon74is73dve7f0` reached `live` on
`b2b144ec`. Production checks returned 200 for the homepage and signup page;
the hero asset returned `video/mp4`, 2,314,465 bytes, with an MP4 header; the
Render web URL returned 200; and no error-level app logs appeared after the
deploy started. No provider settings, environment values, payment paths, live
gates or orders changed.

## Recovered-position symbol correction — 2026-11-11

Branch: `codex/fix-recovered-rule-symbol`, rebased onto
`claude/apex4traders-platform-v1` at `874a800c`.

The engine correctly adopted an already-open position on a different
instrument so it remained managed, but after that position closed it continued
evaluating the adopted instrument instead of returning to the running rule's
configured instrument. A single-instrument loop now keeps the recovered
instrument only while the position exists, then restores `cfg.SYMBOL` before
the next entry cycle. Basket rotation remains unchanged.

Files changed:

- `apex-forex-bot/apex/user_loop.py` — restore the configured focus after a
  recovered position closes;
- `apex-forex-bot/tests/test_live_recovery_chain.py` — cover the open, closed
  and basket cases and assert that the running loop calls the restoration
  before its next entry cycle.

Verification:

- targeted recovery chain: 28 checks passed;
- mutation check: removing the loop integration made the recovery test fail;
- complete backend suite: all 249 test files passed.

No account state, position, order, environment variable, provider setting,
live gate, checkout path or deployment was changed. The real connected account
was inspected only through redacted API logs. CI remains required before this
fix is considered complete.

Next: require all four PR CI jobs to pass, then deploy only with explicit owner
approval and verify that a recovered non-rule position no longer changes the
next entry instrument.

## MT5 Phase 1 — per-user bridge connector, cherry-picked here from the wrong branch — 2026-12-04

The owner asked for MT5 to reach full automation parity with cTrader. This
work was done, tested and pushed first on `claude/arcads-external-api-gexx7-6n4pr9`
(a mistake — that branch is the Apex Trade Bot/site stream per `AGENTS.md`, not
this one) before `AGENTS.md`'s two-stream split was read. Caught before it
collided with anything: nobody had pushed to this branch since 2026-12-01, so
the two commits below were cherry-picked here clean, with no conflicts.

1. **Current branch:** `claude/apex4traders-platform-v1` (pushed from a local
   branch named `mt5-to-platform`, built as this branch's tip
   `68cc64938526152e24f67cf8eddaae3f49f1fd15` plus two cherry-picked commits).
2. **Current commit:** `6a8437aa22ce5f2f5e7757bd89ef7fd47fc8215a` (previous:
   `17d7551`, the connector itself; `6a8437a` only fixes a test false-positive
   the first commit introduced).
3. **Completed:**
   - `apex/brokers/mt5_bridge.py`: `MT5Broker`, the same public shape as
     `CtraderBroker` (`get_price`, `get_bid_ask`, `get_candles`, `get_balance`,
     `place_order`, `close_position`, `is_connected`, `position_reported`,
     `current_symbol`). Per-user bridge secret (`secrets.token_urlsafe(32)`),
     generated/rotated/revoked through `user_store`, with a hashed reverse
     index (`mt5tok:<sha256(token)>` → user_id via `set_blob`/`get_blob_strict`)
     so the sync endpoint resolves a secret to exactly one user — the property
     the old single-tenant `apex/brokers/mtbridge.py` (one shared
     `MT_BRIDGE_SECRET`, one module-level `_state` dict) never had, which is
     why that module was pulled from the broker registry in the first place.
     Per-user in-process state (`_by_user: dict[str, dict]`), not shared.
   - `apex/platform/mt5_link.py`: `connect`/`disconnect`/`broker_kind`/
     `public_status` — the MT5 analogue of `ctrader_link.py`, much smaller
     because there is no OAuth: the broker credential (MT5 login/password/
     server) never reaches Apex4Traders at all, only an EA-relay secret does.
   - `platform_server.py`: `/api/mt/sync` is back, serving the new per-user
     bridge. Plain text in, plain text out — unchanged wire format, so
     `mt5/ApexBridge.mq5` (already in the repo) needs no changes. Defined
     after `_api()`, not between `_health()` and `_api()`, because
     `test_platform_health.py` asserts that span never reads a request header
     and this handler reads `Content-Length` on purpose.
   - `apex/user_loop._make_broker`: branches to `MT5Broker` when
     `user.get("broker_kind") == "mt5"`, defaulting to `"ctrader"` for every
     account that has not explicitly connected MT5 — zero behaviour change for
     any existing account. All the broker-agnostic settings built earlier in
     the same function (`RISK_PER_TRADE`, `STOP_LOSS_PIPS`, `TRAILING_STOP`,
     `NEWS_FILTER`, the EV/sentinel/regime gates, all of it) reach an MT5
     account exactly as they reach a cTrader one, from the same `fake_cfg`
     object — this is *why* MT5 gets the same platform experience rather than
     a parallel, re-implemented one.
   - `user_store`: `mt5_bridge_secret` added to `_SENSITIVE_FIELDS`
     (encrypted at rest, same treatment as `ctrader_access_token`).
   - `tests/test_deploy_config.py`: the old guard ("`/api/mt/sync` is not
     served, and `apex/bot.py` is gone") is replaced with one that asserts the
     NEW correct invariant — the route is back, scoped per-user, and the
     single-tenant bot process is still gone. The single-tenant `BROKER`
     allowlist (`config.py`, `apex/brokers/__init__.py` registry: cTrader
     only) is completely untouched; this is a second, parallel routing
     decision (`user.broker_kind`) inside the platform engine, not a second
     door into that allowlist.
4. **Changed files:** `apex-forex-bot/apex/user_loop.py` (the `_make_broker`
   branch, ~17 lines); `apex-forex-bot/apex/user_store.py` (one field added to
   `_SENSITIVE_FIELDS`); `apex-forex-bot/platform_server.py` (`_mt5_sync`
   handler + dispatch wiring, ~45 lines); `apex-forex-bot/tests/test_deploy_config.py`
   (guard assertion rewritten). New: `apex-forex-bot/apex/brokers/mt5_bridge.py`,
   `apex-forex-bot/apex/platform/mt5_link.py`,
   `apex-forex-bot/tests/test_mt5_bridge.py`,
   `apex-forex-bot/tests/test_mt5_broker_selection.py`. `mt5/ApexBridge.mq5`
   was NOT changed — the whole point of keeping the wire format identical.
5. **Tests:** new — `test_mt5_bridge.py` (secret issuance/lookup, sync auth,
   cross-user isolation, revocation, rotation, broker-interface shape,
   construction-without-user_id refusal: 20 checks, all passing) and
   `test_mt5_broker_selection.py` (5 scenarios: no `broker_kind` → cTrader,
   explicit `"ctrader"` → cTrader, `"mt5"` → `MT5Broker` with the shared cfg
   intact, `"mt5"` with no user_id raises, an unrecognised `broker_kind` falls
   back to cTrader rather than crashing). A real nested-lock deadlock was
   found and fixed during this work: `place_order` took `_lock` then called
   `self._state()`, which took the same non-reentrant lock again — caught by
   the test hanging rather than failing, which is worse, so a timeout-wrapped
   run matters here more than usual. Full backend suite on this branch (after
   the cherry-pick, at `6a8437a`): **273/273 test files passed, 0 failures.**
   Also exercised manually over a real socket (not just direct function
   calls): `platform_server.build_server` serving `/api/mt/sync`, a valid
   secret returning 200/`OK`, an unknown secret returning 403.
6. **Failures:** none, on this branch, at this commit.
7. **Unverified integrations:** nothing here has been exercised against a real
   MT5 terminal or a real `ApexBridge.mq5` instance — only the server side,
   against synthetic EA-shaped sync bodies. The EA file itself was read and
   reasoned about, not re-tested. No web UI exists yet for a client to
   generate their own bridge secret (`mt5_link.connect` has no route in
   `apex/platform/api.py` and no page in `web/`), so right now the only way to
   put an account into `broker_kind: "mt5"` or obtain a secret is by calling
   `mt5_link.connect(user_id)` directly — there is no client-facing path yet.
8. **Security concerns:** none new identified. The design was chosen
   specifically to avoid the two known-bad shapes: a shared secret (the
   retired `mtbridge.py`'s own flaw) and a vendor holding a trading-capable
   broker password (the `mt5_cloud.py`/`mt4_cloud.py` spike's whole reason for
   staying read-only and unwired — see `docs/MT5_CLOUD_CONNECTOR_SPIKE.md`,
   which this work deliberately diverges from: the owner explicitly wants
   execution parity with cTrader, and a client-run EA is the only way to get
   that without a vendor holding a master password). Worth a second pair of
   eyes specifically on the reverse-index hashing in `mt5_bridge.py` and on
   whether `user_store`'s local-JSON dev backend (no shared blob store) is an
   acceptable gap for local development, given production runs on
   Redis/Upstash where the token index actually works (see `_token_index_key`
   and `user_store.set_blob`'s "no-op without a shared store" behaviour).
9. **Next concrete task:** Phase 2 — generalise the account model past
   cTrader's `ctid` as the universal account identifier. `apex/platform/account_kind.py`,
   `apex/platform/multi_account.py` and `apex/platform/ctrader_link.py` all
   assume cTrader-shaped accounts; an MT5 account currently has no equivalent
   entry in the per-account demo/live classification, the risk map, or
   anywhere the UI lists "your accounts". Then Phase 3: a web route under
   `apex/platform/api.py` exposing `mt5_link.connect`/`disconnect`/
   `public_status`, and a connect-MT5 page in `web/` mirroring the cTrader
   connect flow (EA download link + secret display, shown once).
10. **Blockers:** none. This is ready for Codex's review per
    `docs/CODEX_CLAUDE_PROTOCOL.md` §6 — in particular, worth checking that
    "full automation parity with MT5" is a decision the owner actually wants
    weighed against `docs/MT5_CLOUD_CONNECTOR_SPIKE.md`'s read-only
    recommendation, since this branch's choice (client-run EA, full
    automation) is the explicit opposite of that document's V1.5
    recommendation, made directly by the owner in a chat session, not
    recorded anywhere else in the repository before this entry.

## MT5 Phase 2 and 3 — account model, EA v2/broker_read parity, connect API — 2026-12-05

Continuation of the same owner request (MT5 = full automation parity with
cTrader, same sections, same modes). Three commits land Phase 2, one lands
Phase 3; all four were already pushed to `claude/apex4traders-platform-v1`
by the time this entry's test run (Phase 3's) completed, except Phase 3's own
commit which is made right after this entry in the same session.

1. **Current branch:** `claude/apex4traders-platform-v1`.
2. **Current commits, in order:**
   - `a5a58a0` / `691b597` — Phase 2a: MT5 shows up in `account_kind.classify`
     (new optional `mt5_status` parameter, always classified `"unverified"`
     since the EA never reports a demo/live flag) and `multi_account.isolate`
     (keyed by the literal string `"mt5"` instead of a numeric `ctid`).
     `691b597` only narrows a stale CI invariant in
     `test_platform_provider_safety.py` that had assumed "mentions mt5
     anywhere in api.py" meant "wires up the unused cloud-vendor spike" —
     no longer true once MT5 is a real, separately-tested feature.
   - `f4aece7` — Phase 2b: EA v2 (`mt5/ApexBridge.mq5` now reports
     position ticket/SL/TP and a closed-trade `DEAL=` history) and
     `apex/platform/broker_read.py` parity (`_open_mt5`/`_mt5_requested`,
     wired at the top of `_open()`) — Positions, Orders, Closed trades,
     Performance and the Risk map now read through MT5 the same way they
     read through cTrader, with zero changes to the cTrader branch.
   - (this entry's own commit, made right after it) — Phase 3: an
     `apex/platform/api.py` route block, `mt5/status` (GET),
     `mt5/connect` (POST), `mt5/disconnect` (POST), mirroring the
     `ctrader/*` convention exactly — a read answers the resource flat, an
     action answers it under a key naming what changed
     (`{"mt5": {"secret": ..., "provider": "mt5"}}` on connect). `connect`
     requires a verified email, same as `ctrader/connect`, and both
     `connect`/`disconnect` use `fresh=True` auth — neither trusts a cached
     session, same reasoning as `ctrader/complete`/`ctrader/disconnect`.
     **No page was added anywhere under a `web/` directory** — this
     repository (`apex-forex-bot`) has no frontend code at all (confirmed:
     `find . -maxdepth 1 -type d` lists no `web`); the Apex4Traders web
     client is a separate project this session has no access to. So Phase 3
     here is the backend contract only — the EA-download-link-plus-secret
     page described in the Phase 1 handoff entry has to be built in that
     other project, against this route block.
3. **Changed files (Phase 3 commit):** `apex-forex-bot/apex/platform/api.py`
   (new `mt5/*` route block, ~20 lines, plus the `mt5_link` import). New:
   `apex-forex-bot/tests/test_mt5_connect_api.py`.
4. **Tests:** new — `test_mt5_connect_api.py`, through the real HTTP
   dispatcher (`apex.platform.api._handle`), not a unit test of
   `mt5_link` directly: not-connected status, a GET on an action route
   refused (405), connecting with an unverified email refused (401
   `AUTH_REQUIRED`, matching `ctrader/connect`'s own behaviour exactly —
   checked against the real dispatcher output, not assumed), connecting
   returns the secret exactly once and it round-trips through storage,
   status flips `isCurrentBroker`/`linked` and `user_store`'s
   `broker_kind` after connecting, disconnecting falls back to
   `broker_kind: "ctrader"` (never left dangling on `"mt5"` with no
   secret), and an unknown `mt5/*` action 404s instead of falling through
   to another route. 15 checks, all passing. `test_mt5_broker_read.py`
   (20 checks) and the two `test_mt5_bridge.py` v2 sections (6b/6c) from
   the Phase 2b commit were re-run clean, not just assumed still passing.
   Full backend suite after the Phase 3 commit: **[fill in after the
   background run this session started finishes — see the run started
   immediately after this entry was written, `/tmp/run_all_phase3.out`]**.
5. **Failures:** none found in any targeted run so far.
6. **Unverified integrations:** same as Phase 1/2 — nothing here has been
   exercised against a real MT5 terminal or a real `ApexBridge.mq5`
   instance; the v2 EA file (`BuildDealHistory()` specifically) still has
   not been opened in MetaEditor or compiled by anyone. The new `mt5/*`
   API route block has not been called from a real browser session either
   — only through the test dispatcher above.
7. **Security concerns:** none new. The Phase 3 route block is a thin
   dispatch layer over `mt5_link`, which Phase 1's handoff entry already
   flagged for a second pair of eyes (the reverse-index hashing in
   `mt5_bridge.py`); nothing in this entry changes that surface's trust
   boundary.
8. **Not done, deliberately flagged (owner decision needed):**
   `apex/platform/position_close.py` (manual close from the browser) still
   requires a cTrader-reported `demo` mode to authorise a close. MT5 never
   reports demo/live, so this path is refused for MT5 accounts rather than
   guessed at. Needs either an EA extension to report a real mode flag, or
   a redesigned safety check, before it is built. Flagged to Codex in the
   PR #6 review-request comment for this same reason.
9. **Next concrete task:** build the actual connect-MT5 page (EA download
   link, secret shown once, connection status) in the separate web-client
   project, against the `mt5/status`/`mt5/connect`/`mt5/disconnect`
   contract landed here. Then resolve item 8 above with the owner.
10. **Blockers:** none for the backend work. The web-client page is
    blocked only on this session (or another one) having access to that
    other repository — it does not exist here.
