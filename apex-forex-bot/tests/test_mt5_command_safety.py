"""MT5 commands are not lost, reversed or enlarged.

* A stop change that reached the EA stays until it is answered. A newer one for
  the same position waits, so an old stop can never be applied over a new one.
* A volume is never rounded up, for any broker minimum and step.
* The EA waits for its command lock and frees one left behind by a stopped EA.

Run: python3 tests/test_mt5_command_safety.py
"""
from decimal import Decimal
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-command-safety-")

from apex import config, user_store                                    # noqa: E402
from apex.brokers import mt5_bridge as mb                              # noqa: E402

config.PAPER_TRADING = False
_fails = []
clock = [time.time()]
HOLD = "".join(f"HOLD=EURUSD|{ticket}|BUY|0.1|1.1|1.05|1.3|5\n" for ticket in (11, 12))


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f' {detail}'}")
    if not cond:
        _fails.append(name)


class Terminal:
    def __init__(self, uid):
        self.uid, self.secret = uid, mb.generate_secret(uid)
        self.sync()
        user_store.update(uid, {"active": True, "broker_kind": "mt5",
                                "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
        self.broker = mb.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))

    def sync(self, *acks):
        now = int(clock[0])
        code, reply = mb.handle_sync(
            f"SECRET={self.secret}\nEA_VERSION=2.29\nBROKER_TIME={now}\nUTC_OFFSET=0\nCURRENCY=USD\n"
            "SESSION=session\nINSTALL=instance\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
            "TIMEFRAME=5\nBALANCE=10000\nEQUITY=10000\nLEVERAGE=100\nMARKET_WATCH=1\n"
            "WATCH=EURUSD|1.1499|1.1500|100000|0.01|0.01|50|5|4\n" + HOLD
            + "".join(f"ACK={a}\n" for a in acks))
        assert code == 200, reply
        return [line[4:].split("|") for line in reply.split("\n") if line.startswith("CMD=")]

    def stop(self, sl, ticket=11):
        return self.broker.amend_sltp(ticket, sl, 1.3, "EURUSD")

    def queued(self):
        return [c["line"].split("|")[3] for c in mb._load_durable_queue(self.uid)[0]]


def stops(commands):
    return [(c[2], c[3]) for c in commands if c[1] == "MODIFY"]


with patch.object(mb.time, "time", side_effect=lambda: clock[0]):
    print("\n[1] a delivered stop change is not replaced")
    ea = Terminal("order")
    ea.stop(1.06)
    ea.stop(1.061)
    check("two changes nobody has seen become the newest one", ea.queued() == ["1.06100"], ea.queued())
    first = ea.sync()
    check("it is delivered", stops(first) == [("11", "1.06100")], first)
    ea.stop(1.07)
    ea.stop(1.08)
    check("it stays in the queue, with only the newest behind it", ea.queued() == ["1.06100", "1.08000"], ea.queued())
    check("a reply that got lost sends the old one again, alone", stops(ea.sync()) == [("11", "1.06100")])
    ea.stop(1.055, ticket=12)
    check("another position does not wait", ("12", "1.05500") in stops(ea.sync()))
    second = ea.sync(f"{first[0][0]}|MODIFIED|0")
    check("the newer one follows the answer", ("11", "1.08000") in stops(second)
          and mb._outcome_for(ea.uid, first[0][0]) == "MODIFIED", second)
    check("the old one never comes back", ("11", "1.06100") not in stops(ea.sync()))

    print("\n[2] changing back to the delivered value drops the one in between")
    ea = Terminal("back")
    ea.stop(1.06)
    ea.sync()
    ea.stop(1.07)
    ea.stop(1.06)
    check("only the delivered one is left", ea.queued() == ["1.06000"], ea.queued())

    print("\n[3] an answer that never comes does not block the stop for good")
    ea = Terminal("silent")
    ea.stop(1.06)
    old = ea.sync()[0]
    ea.stop(1.07)
    clock[0] += mb.COMMAND_TTL_S - 5
    check("it still waits while the old one could run", stops(ea.sync()) == [("11", "1.06000")])
    clock[0] += 10
    now = ea.sync()
    check("it goes out once the EA would refuse the old one", stops(now) == [("11", "1.07000")], now)
    check("with its full time left", int(now[0][-1]) - clock[0] > mb.COMMAND_TTL_S / 2, now)
    for answer in ("REJECTED", "EXPIRED", "NOT_SEEN"):
        ea = Terminal(f"answer-{answer}")
        ea.stop(1.06)
        old = ea.sync()[0]
        ea.stop(1.07)
        check(f"so does {answer}", stops(ea.sync(f"{old[0]}|{answer}|0")) == [("11", "1.07000")])

    print("\n[4] closing never waits for a stop change")
    ea = Terminal("close")
    ea.stop(1.06)
    ea.sync()
    ea.broker.close_position_by_id("11", request_id="r")
    check("CLOSE is delivered at once", "CLOSE" in [c[1] for c in ea.sync()])

print("\n[5] a volume is never rounded up")
worst = []
for minimum in ("0.01", "0.02", "0.1", "1"):
    for step in ("0.001", "0.01", "0.03", "0.1", "1"):
        for contract in (1, 100, 100_000):
            for lots in ("0.0099", "0.01", "0.019", "0.05", "0.07", "0.123", "0.999", "1", "2.35", "49.999"):
                asked = Decimal(lots) * contract
                market = {"contract_size": contract, "vol_min": float(minimum), "vol_step": float(step), "vol_max": 50}
                try:
                    got = mb._open_lots(market, asked)
                except RuntimeError as exc:
                    if "minimum" not in str(exc) or Decimal(lots) // Decimal(step) * Decimal(step) >= Decimal(minimum):
                        worst.append((minimum, step, contract, lots, str(exc)))
                    continue
                if got > Decimal(lots) or got < Decimal(minimum) or got % Decimal(step):
                    worst.append((minimum, step, contract, lots, got))
check("600 combinations: at most what was asked, on the broker's grid, or refused", not worst, worst[:3])
try:
    mb._open_lots({"contract_size": 1, "vol_max": 5}, 6)
    refused = ""
except RuntimeError as exc:
    refused = str(exc)
check("above the maximum is refused", "maximum" in refused, refused)

print("\n[6] the EA")
ea = open(os.path.join(ROOT, "mt5", "ApexBridge.mq5"), encoding="utf-8").read()
lock = ea[ea.index("bool TakeExecutionLock()"):ea.index("void ReleaseExecutionLock()")]
check("it waits for the lock before giving up", "Sleep(100)" in lock and "g_lockBusy ? 1 : 20" in lock)
check("it takes over a lock only when it is old, and only from that holder",
      "> LOCK_STALE_SECONDS" in lock and "GlobalVariableSetOnCondition(GV_EXECUTION_LOCK, now, held)" in lock)
check("it releases only its own lock", "GlobalVariableSetOnCondition(GV_EXECUTION_LOCK, 0, g_lockValue)" in ea)
branch = ea[ea.index('"CMD=") == 0'):ea.index('"CHECK=") == 0')]
check("a command that got no lock is not acknowledged", "AckCommand" not in branch and "g_acks" not in branch)
volume = ea[ea.index("double NormalizeLots("):]
check("a volume under the minimum gives 0, which is refused", "lots < minLot" in volume and "return 0;" in volume)
check("the refusal is acknowledged and explained", 'AckCommand(id, "INVALID_VOLUME");\n         Print(' in ea)

print(f"\n{'ALL PASSED' if not _fails else f'FAILED ({len(_fails)}): {_fails}'}\n")
sys.exit(1 if _fails else 0)
