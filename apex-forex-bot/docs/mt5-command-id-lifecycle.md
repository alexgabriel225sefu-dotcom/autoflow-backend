# MT5 command ID lifecycle

The bridge queues commands for a linked DEMO account. The queue belongs to
a secret generation and a bound EA installation. Each command also names
the login, broker server and symbol. The EA checks mode, login and broker
server immediately before trading.

## Decision and command identity

An intent ID identifies a decision, independently of order size, stop,
target and the ledger's time window. The controller supplies an identity
from the rule decision, approval, bar signal, or position-ticket close.
Every manual MT5 OPEN or CLOSE requires a valid `intent_id` on the first
submission and every retry. The browser sends the displayed proposal ID,
the confirmed voice flow reuses its confirmation ID, and plain-text MT5 chat
stores a short-lived close proposal scoped to its user, ticket, generation,
login and server. The exact `CONFIRM CLOSE <id>` reply bypasses the model and
calls the close controller with `chat-close:<id>`. The controller replays a
known outcome before checking the current position. For a first execution,
a changed target is refused. MCP callers choose an ID once per action. IDs are 1–128 ASCII letters, digits or
`_.:+-` and must begin with a letter or digit.
Callers that need to retry after losing an entire response must choose
and retain their ID before submitting. Position-based closes default to
the position ticket. A caller authorizing a new close attempt on that
same ticket after a terminal refusal must supply a new decision ID.

The controller checks for a recorded result before re-sizing or claiming
an order. A broker switch preserves terminal results and blocks forwarding
a pending MT5 decision to the newly selected broker. Where a caller has no recorded outcome, the bridge reuses the
first persisted command and its original deadline. A retry cannot
refresh the deadline or change the account. The optional time-bucketed
`client_order_id` is retained for compatibility. It is not the decision
identity. Direct legacy broker calls without an explicit decision ID
retain parameter-keyed deduplication for unresolved work only.

| Redis record | Contents |
| --- | --- |
| `mt5intent:{user}:decision:{hash}` | Immutable command ID for an explicit caller decision |
| Same key with `:command` suffix | Immutable authorized wire command and generation |
| `mt5cmdq:{user}:{generation}` | Queue envelope containing command rows, delivery history and the current session lease |
| `mt5cmdid:{command_id}` | Permanent global ID reservation, written with SET NX before assignment |
| `mt5cmdscope:{user}:{command_id}` | Immutable digest of generation, login, broker server and intent |
| `mt5cmdoutcome:{user}:{scope}:{command_id}` | Terminal status, confirmation time and any fill price or deal ticket |

## States and writes

1. **Assigned.** SET NX establishes the decision-to-command mapping.
   A strict read confirms the stored ID. A reply lost after SET NX is
   recovered by read-back. An unconfirmed mapping cannot be enqueued.
2. **Recorded.** SET NX stores the authorized command, account and
   generation before queue append. A strict read confirms the
   first-writer value. If a retry reaches this step with a different
   account, generation, symbol, side, size, stops or position, the request
   fails closed.
3. **Queued.** Queue CAS appends the command if its ID is absent. A
   retry of the same decision preserves the original row. A mismatched row
   with the same ID fails explicitly. **Sent** sets
   `delivered` and `ever_delivered` in the same queue CAS before emitting
   `CMD`. This CAS also acquires or renews the installation's session
   lease. A symbol that does not match makes no delivery transition.
4. **Retryable chart refusal.** `WRONG_SYMBOL` and `WRONG_POSITION`
   clear `delivered` so the same session may receive the command again
   when its chart and position match.
   `ever_delivered` stays true. Neither refusal writes a terminal
   outcome or resets the overall expiry.
5. **Delivery uncertain.** An expired, previously transmitted command
   stays in the queue until an EA result can resolve it. `CHECK` is sent
   only after expiry. If the EA has an in-flight reservation, it does
   not guess. `NOT_SEEN` is sent under the execution lock after a
   confirmed tombstone.
6. **Terminal.** A terminal EA ACK, or expiry/refusal proven to precede
   any delivery, writes the outcome with a checked Redis SET before
   removing the row by queue CAS. The outcome is authoritative on
   later syncs, even if the old row remains. Reconciliation removes
   these rows before account checks or redelivery, and the response
   filters out terminal IDs. An explicit decision retains its assigned
   ID and returns the recorded outcome on retry. A new decision gets
   a different ID.

For rows written before `ever_delivered` existed, a persisted
`delivered=True` is treated as evidence of delivery. The earlier
implementation did not preserve evidence that had already been cleared
by `WRONG_SYMBOL`.

## Automated exits

Strategy, protective-stop, weekend and news exits use the same per-ticket
close path. A queued or refused close does not journal a fill or clear the
tracked snapshot. Normal position/deal reconciliation owns the flat
transition. It leaves the tracked position in place while a close remains
unresolved, even if the latest snapshot has no matching position.

The queue CAS rejects a second unresolved close for the same login, server
and ticket. Retries reuse their decision ID. After a confirmed non-flat
outcome, automation uses a new decision ID only if a fresh account snapshot
still shows the same ticket. For a partial fill, that snapshot establishes
that volume remains. While a different worker's snapshot predates the
outcome, it cannot send another close.

## Outcome storage cutover

Drain and reconcile pending MT5 commands before upgrading API workers.
The new worker never emits a legacy numeric ID in CMD. An old delivered
row can still be resolved by a scoped terminal ACK or through CHECK after
expiry. Old global outcome records are not used to authorize retries or
infer that a queue row has finished. A retry of an old decision with no
queue row and no proven scoped outcome receives `LEGACY_OUTCOME_UNVERIFIED`.
Check broker history before explicitly submitting a new decision.
Keep command ID reservations and account scopes with the queue and decision
records in store backups. Never run old and new dispatch workers together.

## Session fencing and upgrade

ApexBridge v2.16 generates a volatile `SESSION` nonce at initialization.
Each attachment has its own nonce, even when two terminals share a portable
installation ID. Configure one attachment per binding and a sync interval
of 1–60 seconds. The lease lasts 90 seconds from the server's admission
check. A competing session receives HTTP 409 `session_conflict` while the
lease is active, with no CMD, CHECK or accepted ACK. Its sync cannot stop
the active session's automation or update its account snapshot.

Admission and the delivery bits are committed by the same queue CAS.
A competing writer that loses the CAS must test admission again using the
fresh queue. An expired lease can transfer only when every previously
delivered row has a confirmed terminal outcome. Command expiry by itself
never proves non-execution. A blocked candidate gets HTTP 409
`session_reconciliation_required` and cannot reconcile the previous EA's
state using its own terminal globals. The old session, if still available,
can renew and report its result.

ApexBridge 2.21 writes each final result and the submitting session nonce
to a receipt under the terminal's local MQL5/Files/ApexReceipts folder.
Treat these files as sensitive and keep them on the original terminal.
After lease expiry, the server can request receipts by command ID using
`RECOVER`. The EA returns one saved result per sync. The server requires
the bound installation, original session nonce, matching demo login and
server, and an unresolved delivery. A new session cannot claim NOT_SEEN
or DUPLICATE through this path. Admission still requires a successful
queue CAS after all deliveries are accounted for.

If the EA crashed before saving a result, leave automation stopped
and have an operator reconcile against the original terminal and broker
history. The operator must establish that the old session cannot still
execute and verify the outcome before recording it with the bridge's
outcome writer. There is no self-service override that clears an uncertain
delivery.

Drain and reconcile delivered commands before deploying the server upgrade or
restarting an attachment. Legacy generation-scoped queue lists are read as
lease-free, and the first accepted v2.16 sync converts them to the queue
envelope. A legacy list with unresolved deliveries blocks its first lease.
Clients without SESSION receive `upgrade_required` and cannot send ACKs
against the generation-scoped queue. The pre-existing unscoped legacy ACK
path remains available for cutover. Rollback or mixed-version API workers
must be performed with automation stopped and the queues drained.

## Failures and recovery

| Failure or transition | Result |
| --- | --- |
| Assignment or command-record write fails | No queue append and no `QUEUED` response without a confirmed record. |
| Restart between assignment and command record | The next submission for the same decision uses the assigned ID. |
| Restart between command record and queue append | The next submission uses the persisted command and its original deadline. A command with an elapsed deadline is never sent. |
| Append CAS response lost | A retry reads the queue and appends only if the stored ID is absent. |
| Lease/delivery CAS response lost | The response includes no command based on an unconfirmed CAS. The same session retries with the same ID and its terminal-wide deduplication. Another session waits for lease expiry and for the durable delivery outcome. |
| EA ACK lost | A delivered command stays eligible for same-ID delivery to its owning session until expiry. After expiry it awaits an authoritative result. The server does not infer non-execution. |
| Outcome write fails | Queue removal fails closed. The EA retries the ACK, or the bridge recomputes an undelivered terminal refusal. |
| Outcome saved, process restarts before removal CAS | The next sync sees the durable outcome and discards the old row. Neither the old row nor an explicit retry can trigger execution. |
| Removal CAS response lost | The outcome is already durable whether or not the old row remains. Reads and later CAS attempts converge without re-execution. |
| STOP_REQUESTED / MT5_ACCOUNT_REFUSED before any send | Persist a terminal result before removing the row. Another decision can use the same parameters. |
| STOP_REQUESTED / MT5_ACCOUNT_REFUSED after any send | Keep the row and its ID until an authoritative result. The refusal prevents further CMD delivery but cannot cancel an execution already in flight. |


A replayed fill is reconciled from the EA position snapshot. The engine's
position-read block at `broker.get_open_position(symbol)` adopts confirmed
positions on subsequent ticks. A replay neither books a second trade nor
restores the pre-order snapshot. When no position is visible yet, the
pending snapshot remains available for reconciliation.

ApexBridge v2.16 mirrors its installation ID in `FILE_COMMON`. See the
[VPS migration runbook](MT5_VPS_MIGRATION.md) for what carries across hosts.
