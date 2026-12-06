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
the confirmed voice flow reuses its confirmation ID, and MCP callers
choose an ID once per action. IDs are 1–128 ASCII letters, digits or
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
| `mt5cmdq:{user}:{generation}` | Current queue, including delivery history |
| `mt5cmdoutcome:{command_id}` | Terminal status and any fill price or deal ticket reported by the EA |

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
   duplicate append preserves the original row. **Sent** sets
   `delivered` and `ever_delivered` in the same queue CAS before emitting
   `CMD`. A symbol that does not match makes no delivery transition.
4. **Retryable chart refusal.** `WRONG_SYMBOL` and `WRONG_POSITION`
   clear `delivered` so a matching chart may receive the command again.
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

## Failures and recovery

| Failure or transition | Result |
| --- | --- |
| Assignment or command-record write fails | No queue append and no `QUEUED` response without a confirmed record. |
| Restart between assignment and command record | The next submission for the same decision uses the assigned ID. |
| Restart between command record and queue append | The next submission uses the persisted command and its original deadline. A command with an elapsed deadline is never sent. |
| Append CAS response lost | A retry reads the queue and appends only if the stored ID is absent. |
| Delivery CAS response lost | A sync never reports delivery based on an unconfirmed CAS. A retry uses the same ID and the EA's terminal-wide deduplication. |
| EA ACK lost | A delivered command stays eligible for same-ID delivery until expiry. After expiry it awaits an authoritative result. The server does not infer non-execution. |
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

ApexBridge v2.15 mirrors its installation ID in `FILE_COMMON`. See the
[VPS migration runbook](MT5_VPS_MIGRATION.md) for what carries across hosts.
