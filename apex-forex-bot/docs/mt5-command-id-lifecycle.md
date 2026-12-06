# MT5 command-id lifecycle

This document is the authoritative state machine for how a trading
**intent** becomes a durable **command id**, a **queue entry**, and
eventually a **terminal outcome**, in `apex/brokers/mt5_bridge.py`. It
exists because three rounds of review (Codex rounds 6, 7, 8) each found a
different edge case in this area — a sign the mechanism was being patched
one failure mode at a time instead of designed as a whole. Every code
path in this file that touches an intent, a command id, the durable
queue, or an outcome record must match this document. When they diverge,
the document is wrong and must be corrected in the same change — not the
other way round.

## Invariants

These are the properties the whole mechanism exists to guarantee. Every
state and transition below is designed to hold them; the "why" column in
the failure-mode table traces each potential violation back to one of
these.

1. **One intent never gets two ids while its fate is unknown.** A retry
   of the same intent — immediately, after a lost confirmation, after a
   process restart, after any amount of wall-clock time — must be handed
   back the SAME command id for as long as that id's outcome is not
   durably confirmed.
2. **An id with a confirmed outcome is never reused for a new intent.**
   Once a command id has executed, been rejected by the broker, or been
   confirmed never-seen by the EA, no later order — even one with
   identical parameters — may be given that same id. The EA's own dedup
   (`AlreadyHandled`) would answer `DUPLICATE` to it and silently refuse
   a genuine new trade.
3. **A command that can never be delivered never blocks future orders.**
   A command that is refused before it ever reaches the EA (expired
   without delivery, or refused for an account/engine reason while still
   undelivered) must reach a terminal outcome and release its id mapping
   and its queue slot — otherwise a retry is handed back a dead id that
   sits in the queue forever, reported `QUEUED` but never actually sent.
4. **Every durable write a safety decision depends on is checked, and
   failure fails closed.** If the write that must happen before it is
   safe to proceed cannot be confirmed, the operation that depends on it
   is refused or retried — never assumed to have succeeded.

## Entities and their keys

| Entity | Durable key | Holds |
|---|---|---|
| Intent | `mt5intent:{user_id}:{intent_key}` | the command id currently assigned to this intent |
| Outcome record | `mt5cmdoutcome:{cmd_id}` | the terminal outcome string for one command id, once known |
| Durable queue | `mt5cmdq:{user_id}:{generation}` | the JSON list of queue-entry dicts the EA sync protocol reads and writes |

`intent_key` is **time-independent** — a hash of `(user_id, side,
normalized symbol, units, sl, tp)` for an OPEN, or `(user_id, ticket)` for
a CLOSE (`_open_intent_key` / `_close_intent_key`). It is deliberately
*not* `apex.ledger.request_id()`, which buckets by wall-clock time: that
bucketing is exactly what broke invariant 1 in round 6 (a retry outside
the bucket got a new id).

A queue-entry dict additionally carries `intent_key`, so the reconciler
can always find the intent a given command id belongs to.

## Command states

```
   place_order() / close_position()
            |
            v
      [ASSIGNING]  -- _stable_command_id() mints or reuses an id,
            |         durably confirmed before this state is left.
            v
      [QUEUED]     -- _append_if_absent() appends the queue entry,
            |         durably confirmed (_cas_queue "written") before
            |         place_order() reports QUEUED to its caller.
            |
            |   (not yet synced, or synced to a chart with a different
            |    symbol/login/server — see the CMD= filter)
            |
            +--------------------------+
            |                          |
            v                          v
      [DELIVERED]              [NEVER_DELIVERED]
   (a CMD= line for it    (expired, or refused while
    was actually sent          delivered == False)
    in a sync response)             |
            |                       |
   +--------+--------+              v
   |        |        |      [TERMINAL: EXPIRED]
   |        |        |      [TERMINAL: MT5_ACCOUNT_REFUSED (undelivered)]
   |        |        |      [TERMINAL: STOP_REQUESTED (undelivered)]
   |        |        |              |
   |        |        |      outcome recorded, queue entry dropped,
   |        |        |      intent mapping becomes reusable.
   |        |        |
   |        |        +---> [REFUSED_UNCONFIRMED: MT5_ACCOUNT_REFUSED
   |        |                 or STOP_REQUESTED (delivered == True)]
   |        |              Stays in the queue, marked refused, NO
   |        |              outcome recorded — the EA may already have
   |        |              executed it with the ack lost. _stable_
   |        |              command_id() keeps handing back this SAME
   |        |              id. Only an EA ack or an operator resolves
   |        |              this; see "Deliberately permanent" below.
   |        |
   |        +---> [UNCERTAIN] (EA ack: reserved, broker answer
   |                  ambiguous) — stays in the queue, marked refused,
   |                  NO outcome recorded. Same reasoning: the EA
   |                  itself does not know the outcome yet, and never
   |                  resolves this further on its own (GV_IN_FLIGHT is
   |                  never cleared after an UNCERTAIN ack) — this is a
   |                  deliberately permanent "ask a human" state.
   |
   +---> [WRONG_SYMBOL / WRONG_POSITION] (EA ack: a chart that isn't
   |         the right one for this command) — delivered reset to
   |         False, back to [QUEUED]/[DELIVERED] for a later sync from
   |         the matching chart. Not terminal, not recorded.
   |
   +---> [TERMINAL: <ack status>] (FILLED / CLOSED / PARTIAL /
             REJECTED / DUPLICATE / MT5_ACCOUNT_REFUSED-as-EA-ack /
             NOT_SEEN-as-EA-ack / any other ack the EA actually sent)
             Outcome recorded BEFORE the queue entry is dropped (see
             "Ordering" below). Intent mapping becomes reusable.
```

### Deliberately permanent non-terminal states

`UNCERTAIN` and a delivered `MT5_ACCOUNT_REFUSED`/`STOP_REQUESTED` are not
bugs left unhandled — they are states this design refuses to resolve
automatically, because doing so would violate invariant 2. A command
stuck here:

* stays in the durable queue, marked `refused`, forever (unless an ack
  later arrives for it);
* keeps `_require_empty_queue()` refusing to let the secret regenerate;
* keeps `_stable_command_id()` handing back the same id for retries of
  the same intent.

The only two ways out are an authoritative EA ack arriving later (the EA
itself may still answer `CHECK=` for a delivered, non-expired command —
see the CHECK= filter below) or an operator reconciling the account by
hand against the EA-reported positions/deal history keyed on the command
id. This is intentional: the alternative is guessing, and a wrong guess
here is a double execution, which costs real money.

## The two Redis writes that must be ordered, and why

A command reaching a terminal, *recordable* outcome (an EA ack other than
UNCERTAIN/WRONG_SYMBOL/WRONG_POSITION, or EXPIRED/refused-while-
undelivered) touches two different keys:

1. the **outcome record** (`mt5cmdoutcome:{cmd_id}`) — makes the id
   reusable;
2. the **durable queue** (`mt5cmdq:{user}:{generation}`) — removes the
   entry so `CMD=`/`CHECK=` stop being generated for it and
   `_require_empty_queue()` stops seeing it as pending.

These are two separate keys with no shared transaction in this codebase
(`apex.platform.store`/`apex.user_store` expose per-key CAS, not
multi-key transactions). The ordering is **outcome write first, confirmed
true, before the queue mutation that drops the entry is allowed to
commit** — enforced by `record_outcome()` raising
`user_store.StoreUnavailable` on an unconfirmed write, and `reconcile()`
letting that exception propagate out of the whole `_cas_queue()` attempt
instead of catching it and continuing. `_sync_account()` turns that into
`503 ERR=queue_unavailable`: the EA's own acks are *not* cleared by the
server on a non-200 response (see `g_acks` in `ApexBridge.mq5`), so the
exact same acks are resent on the EA's next sync attempt.

This ordering is why invariant 1 cannot be violated by a half-written
outcome: if the outcome write is not confirmed, the queue entry is
guaranteed to still be there on the next attempt (the CAS mutation that
would drop it never committed), so the id is still "owned" by the
not-yet-recorded command, and `_stable_command_id()` keeps handing it
back — never a fresh one — until the outcome write finally succeeds (or
the operator intervenes).

The reverse order (drop from queue first, record outcome second) is what
round 8 found broken: if the outcome write failed silently *after* the
queue removal had already committed, nothing was left to say the id had
been used, and `_stable_command_id()` would mint — or reuse a stale,
already-replaced — id with no way to tell the two apart.

## `_stable_command_id()`: never return an unconfirmed id

Finding 2 of round 8: the previous version could fall through its
CAS/NX-retry branches and return a locally-generated `candidate` that was
**never actually written anywhere** — a "ghost" id. A second call for the
same intent would not see it (nothing was stored), mint ANOTHER candidate,
and now two different, uncommitted ids had been handed to two callers for
the same intent, with the queue able to accept both (whichever got
appended first would not be recognized by `_append_if_absent`'s dedup
check for the second, since their ids differ).

The corrected version is a bounded retry loop (mirroring `_cas_queue`'s
own 5-attempt convention) with one rule: **the only two ways to return
successfully are (a) a read that finds a live, unconfirmed-outcome
mapping, or (b) a write whose own result code says it was the one that
committed.** Every other outcome (`NX` refused, CAS `conflict`, CAS
`missing`) goes back to the top of the loop to re-read the *current*
state and try again — never falls through to returning a value that was
only ever computed locally. Exhausting the retry budget raises
`user_store.StoreUnavailable` (fail closed: the caller refuses to report
`QUEUED`, per invariant 4) rather than guessing.

## Failure-mode table

| Failure | What happens | Why it is safe |
|---|---|---|
| Redis write fails on `_stable_command_id()`'s id-assignment | The bounded retry loop never returns an unconfirmed candidate; after 5 attempts it raises `StoreUnavailable`. `place_order()`/`close_position()` propagate this — the caller is told the order was NOT queued. | Invariant 4. No id is ever "assigned" that was not durably confirmed, so no later retry can diverge from it. |
| Redis write fails on `record_outcome()` | `record_outcome()` raises `StoreUnavailable`; `reconcile()` lets it propagate out of the `_cas_queue()` attempt, so the queue mutation that would have dropped the command is never written either. `_sync_account()` returns `503 ERR=queue_unavailable`. | Invariant 1 and the ordering rule above: the command stays exactly where it was (still owning its id, still in the queue), and the EA resends the same acks on its next sync (a non-200 response leaves `g_acks` unconsumed). |
| The queue's own CAS response is lost (the write landed, but `_cas_queue` is told `conflict`/times out) | `_cas_queue` retries, re-reading the now-already-updated queue. Any command that no longer appears in that re-read is simply not re-processed by `reconcile()` on the retry pass — but its outcome was ALREADY recorded on the first (secretly successful) pass, since `record_outcome()` runs unconditionally inside `reconcile()`, not deferred until after `_cas_queue` reports success. | Invariant 2: `_stable_command_id()` reads the outcome record directly, independent of which `_cas_queue` attempt "won" — so the mapping is still correctly detected as stale on the next call for that intent. |
| Process restart between the id-assignment write and the queue-append write | On restart, the next `place_order()` call for the same intent re-derives the same `intent_key`, calls `_stable_command_id()`, finds the mapping already pointing at the id from before the restart (no outcome recorded for it yet — it was never delivered), and reuses it. `_append_if_absent()` then appends it fresh if it is not already in the queue. | Invariant 1: the id survives the restart because it was durably written before the function that assigned it returned. |
| Process restart between the queue-append write and reporting `QUEUED` to the caller | The command IS in the durable queue even though the caller never got a confirmed answer — exactly the scenario `_enqueue_order`'s own comment on `_append_if_absent` describes. A caller-level retry re-derives the same intent, gets the same id back, and `_append_if_absent` finds it already present and makes no second entry. | Invariant 1 via the same idempotent-append mechanism documented at `_enqueue_order`'s `_append_if_absent`. |
| EA ack lost (e.g. the EA executed the order but the HTTP response never reached the server) | The command stays `delivered=True`, unacknowledged. It is NOT read as "never seen" merely because it expired (round 5's fix) — it stays queued, blocking `_require_empty_queue()`, until either the EA's own explicit `NOT_SEEN` (sent only when the EA's shared Handled/in-flight state proves it, with a confirmed tombstone — round 6/7) arrives, or an operator reconciles it by hand. | Invariant 2: mere expiry is never treated as a confirmed outcome, so the id is never silently freed for reuse while the real-world fact of whether it executed is still unknown. |
| `STOP_REQUESTED` / `MT5_ACCOUNT_REFUSED` while the command is **already delivered** (`delivered == True`) | Marked `refused`, kept in the queue, **no outcome recorded**. `_stable_command_id()` keeps returning this same id for the intent. | Invariant 2: the EA may have already executed this command before the engine stopped or the account mismatched; treating it as confirmed-safe-to-reuse would risk a double execution. This is "deliberately permanent" — see above. |
| `STOP_REQUESTED` / `MT5_ACCOUNT_REFUSED` while the command was **never delivered** (`delivered == False`) | Round 8's 3rd finding. Now treated as a confirmed terminal outcome: `record_outcome()` is called (confirmed, see the ordering rule) and the entry is dropped from the queue, exactly like `EXPIRED`. | Invariants 2 and 3: a command that never reached the EA cannot have executed, so it is provably safe to free its id — and MUST be freed, or a later identical-parameters order would be handed a dead id stuck forever behind a refusal that will never be retried, and `_append_if_absent` would silently swallow the new attempt as "already queued" when it can in fact never be delivered. |

## What callers must never do

* Never treat `place_order()`/`close_position()` reporting `QUEUED` as a
  guarantee of execution — it only guarantees the command reached the
  durable queue (unchanged from before this document).
* Never call `_new_command_id()` directly for anything that needs
  invariant 1 or 2 — it is the right primitive for `_stable_command_id()`
  to mint a *candidate* with, but only `_stable_command_id()` may decide
  whether that candidate is the one that actually gets persisted.
* Never add a new refusal branch inside `reconcile()` without deciding,
  explicitly, whether it can fire on a `delivered == True` command (in
  which case it must NOT record an outcome) or only ever on
  `delivered == False` (in which case it MUST, to satisfy invariant 3).
  There is no third option; silence on this question is how round 8's
  finding 3 happened.
