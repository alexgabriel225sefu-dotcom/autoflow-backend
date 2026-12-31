"""Tells a trading result from a deposit or withdrawal when the balance moves.

The loop used to call every balance change without a close of its focused
position a deposit or withdrawal. A partial close, or a close of any other
position, therefore moved the capital base and never counted toward the loss
limits. Here the broker's own closing deals explain the change first, and only
what they do not explain is cash.

What cannot be explained yet (history unreadable, or not caught up with the
positions) is left open and asked again: until then it counts as a trading
result, which can only make the loss limits stricter.
"""
import time

from apex import user_store

FIELD = "cash_ledger"
_REBASE_S = 3 * 86400       # start a new history window after this long
_WINDOW_MAX_S = 6 * 86400   # the longest window worth asking a broker for
_CATCH_UP_S = 15 * 60       # how long a closing deal may lag the position list
_COST_SHARE = 0.01          # a smaller unexplained drop is a cost, not a withdrawal
_MAX_BOOKED = 50


class CashLedger:
    """One loop's view of one broker account. Persisted, so a restart resumes."""

    def __init__(self, user_id, account):
        self.user_id, self.account = user_id, account
        self._late_since = None
        raw = (user_store.load(user_id) or {}).get(FIELD) if account else None
        self._s = dict(raw) if _valid(raw) and raw["account"] == account else None

    @property
    def known(self):
        """True when an earlier balance of this account can be compared with."""
        return bool(self._s) and time.time() - self._s["since"] <= _WINDOW_MAX_S

    def reconcile(self, broker, balance):
        """Explain the balance since the last call.

        Returns {"cash", "traded", "partial"}: money moved in or out, the closing
        deals' result, and [(positionId, result)] for positions still open. None
        when it cannot be explained yet.
        """
        now = time.time()
        if self.known and abs(balance - self._s["balance"]) < 0.01 \
                and now - self._s["since"] < _REBASE_S:
            return {"cash": 0.0, "traded": 0.0, "partial": []}
        try:
            fresh = self._read(broker, balance, now)
        except Exception as exc:                                  # noqa: BLE001
            print(f"[Ledger:{self.user_id}] balance change not explained yet: "
                  f"{type(exc).__name__}: {exc}")
            return None
        if not self.known:
            self._save(fresh["base"], balance, now - 3600, fresh["open"],
                       (self._s or {}).get("booked") or {})
            return {"cash": 0.0, "traded": 0.0, "partial": []}
        return self._explain(fresh, balance, now)

    def _read(self, broker, balance, now):
        """Positions and closing deals that belong to exactly this balance."""
        deals = _deals(broker, self._s["since"], now) if self.known else None
        base = (_deals(broker, now - 3600, now)
                if deals is None or now - self._s["since"] >= _REBASE_S else None)
        held = {str(p["positionId"]): float(p.get("units") or 0)
                for p in broker.get_all_positions() or []}
        if abs(broker.get_balance() - balance) >= 0.01:
            raise RuntimeError("the balance moved while it was being read")
        return {"base": base, "deals": deals, "open": held}

    def _explain(self, fresh, balance, now):
        seen, held, deals = self._s["seen"], fresh["open"], fresh["deals"]
        moved = {}
        for pid, (net, units, cost) in deals.items():
            before = seen.get(pid) or (0.0, 0.0, 0.0)
            if abs(units - before[1]) > 1e-9 or abs(net - before[0]) >= 0.005:
                moved[pid] = (round(net - before[0], 2), cost)
        late = [pid for pid, units in self._s["open"].items()
                if held.get(pid, 0.0) < units - 1e-9 and pid not in moved]
        if late:
            self._late_since = self._late_since or now
            if now - self._late_since < _CATCH_UP_S:
                print(f"[Ledger:{self.user_id}] {len(late)} close(s) not in the "
                      "broker's history yet")
                return None
        traded = round(sum(net for net, _ in moved.values()), 2)
        rest = round(balance - self._s["balance"] - traded, 2)
        costs = 0.02 + sum(cost for _, cost in moved.values())
        # The entry commission is charged when a position opens and reported with
        # its close, so it shows up here once in each direction.
        cash = rest
        if late or abs(rest) <= costs or -_COST_SHARE * self._s["balance"] <= rest < 0:
            cash = 0.0
        partial = [(pid, net) for pid, (net, _) in moved.items() if pid in held]
        booked = dict(self._s["booked"])
        for pid, net in partial:
            row = booked.pop(pid, None) or {"net": 0.0, "since": self._s["since"]}
            booked[pid] = {"net": round(row["net"] + net, 2), "since": row["since"]}
        self._late_since = None
        if fresh["base"] is not None:
            self._save(fresh["base"], balance, now - 3600, held, booked)
        else:
            self._save(deals, balance, self._s["since"], held, booked)
        return {"cash": cash, "traded": traded, "partial": partial}

    def _save(self, seen, balance, since, held, booked):
        self._s = {"account": self.account, "balance": float(balance), "since": since,
                   "seen": {pid: list(row) for pid, row in seen.items()}, "open": held,
                   "booked": dict(list(booked.items())[-_MAX_BOOKED:])}
        if not self.account:
            return
        try:
            user_store.update(self.user_id, {FIELD: self._s})
        except Exception as exc:                                  # noqa: BLE001
            print(f"[Ledger:{self.user_id}] persist failed: {type(exc).__name__}")

    def booked(self, position_id):
        """The part of this position's result the day already counts."""
        row = ((self._s or {}).get("booked") or {}).get(str(position_id))
        return row["net"] if row else 0.0

    def split(self, position_id, result, whole):
        """(result of the whole position, the part the day does not count yet).

        `whole` says whether `result` covers every part or only the last one.
        """
        if result is None:
            return None, None
        booked = self.booked(position_id)
        if whole:
            return result, round(result - booked, 2)
        return round(result + booked, 2), result

    def closed_deal(self, broker, position_id):
        """The closing row of the whole position, every part of it included."""
        row = ((self._s or {}).get("booked") or {}).get(str(position_id))
        if not row:
            return broker.get_closed_deal_pnl(position_id)
        now = time.time()
        return _history(broker, row["since"], now).get(str(position_id))


def _history(broker, since, now):
    """Every closing row since `since`, or an error. A cut-short list is an error."""
    reply = broker.get_deal_history(int(since), int(now) + 60)
    if not reply.get("ok") or reply.get("error") or reply.get("truncated"):
        raise RuntimeError("the broker's deal history could not be read")
    return reply["deals"]


def _deals(broker, since, now):
    return {str(pid): (float(row["netPnl"]), float(row.get("units") or 0),
                       abs(float(row.get("commissionUsd") or 0)))
            for pid, row in _history(broker, since, now).items()}


def _valid(raw):
    return (isinstance(raw, dict)
            and all(isinstance(raw.get(k), dict) for k in ("seen", "open", "booked"))
            and all(isinstance(raw.get(k), (int, float)) for k in ("balance", "since")))
