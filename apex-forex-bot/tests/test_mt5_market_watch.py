"""One authenticated EA snapshot serves different contracts and tickets."""
import contextlib
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apex import config, user_store
from apex.brokers import mt5_bridge as bridge
from mt5_clock import confirmed
confirmed(bridge)
from apex.platform import broker_read

fx = "WATCH=EURUSD.a|1.1|1.2|100000|0.01|0.01|50|5|4\n"
gold = "WATCH=XAUUSD.a|2300|2301|100|0.1|0.1|50|2|4\n"
holds = ("HOLD=EURUSD.a|11|BUY|0.1|1.1|0|0|1\n"
         "HOLD=XAUUSD.a|22|SELL|0.2|2302|0|0|-2\n")


def poll(payload):
    return bridge.handle_sync(
        f"SECRET={secret}\nSESSION=session\nINSTALL=instance\nMODE=DEMO\n"
        "LOGIN=42\nSERVER=Demo-A\nTIMEFRAME=5\nMARKET_WATCH=1\n"
        "BALANCE=10000\nEQUITY=9999\n" + payload)


with tempfile.TemporaryDirectory() as directory, patch.object(user_store, "_DIR", directory), \
        patch.object(config, "PAPER_TRADING", False):
    uid = "market-watch"
    secret = bridge.generate_secret(uid)
    assert poll(fx + gold + holds)[0] == 200
    user_store.update(uid, {"broker_kind": "mt5", "mt5_active_login": "42",
                            "mt5_active_server": "Demo-A"})
    broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid))
    assert {s["id"] for s in broker_read.symbols(uid)["symbols"]} == {"EURUSD", "XAUUSD"}
    assert broker.get_bid_ask("XAU_USD") == (2300, 2301)
    assert broker.get_bid_ask("XAUUSD.a") == (2300, 2301)
    assert broker.min_units("EURUSD") == 1000
    assert broker.mt5_order_units(29, "XAUUSD") == 20
    assert broker.get_positions_pnl() == {"11": 1, "22": -2}
    assert broker.get_open_position("XAUUSD")["units"] == 20
    try:
        broker.get_candles("XAUUSD", "5m")
    except RuntimeError as exc:
        assert "no candle" in str(exc)
    assert "BARS=XAUUSD.a" in poll(gold + fx + holds)[1]
    poll(fx + gold + holds + "BAR=XAUUSD.a|1|2300|2302|2299|2301|10\n")
    assert broker.get_candles("XAUUSD", "5m")[0]["close"] == 2301
    assert not broker.amend_sltp(11, 2400, 2200, "XAUUSD")
    assert not broker.amend_sltp(22, float("nan"), 2200, "XAUUSD")
    assert broker.amend_sltp(22, 2400, 2200, "XAUUSD")
    before = bridge._load_durable_queue(uid)[0]
    assert broker.amend_sltp(22, 2400, 2200, "XAUUSD")
    assert bridge._load_durable_queue(uid)[0] == before
    broker.close_position("EURUSD", expected_ticket="11")
    broker.place_order("BUY", 29, "XAUUSD", sl=2200, tp=2400)
    response = poll(fx + holds)[1]
    assert "|CLOSE|11|" in response and "|OPEN|" not in response and "|MODIFY|" not in response
    assert broker.get_open_position("XAUUSD.a")["units"] == 20
    assert broker.get_open_position("XAUUSD.b") is None
    assert broker.get_open_position("XAUUSD")["openTime"] is not None
    assert broker.list_symbols() == ["EUR_USD"]
    assert broker.min_units("XAUUSD") is None
    assert "|OPEN|" not in poll(fx + gold.replace("|100|", "|200|") + holds)[1]
    response = poll(fx + gold + holds)[1]
    assert "|OPEN|BUY|0.20|" in response and "|XAUUSD.a|" in response
    assert "|MODIFY|22|" in response
    assert poll(fx + fx.replace(".a", ".b"))[0] == 200
    assert not broker_read.symbols(uid)["symbols"][0]["tradeable"]
    try:
        broker.get_bid_ask("EURUSD")
    except RuntimeError as exc:
        assert "ambiguous" in str(exc)
    else:
        raise AssertionError("ambiguous broker suffixes")
    assert poll(fx + gold.replace("|2|4", "|2|3") + holds)[0] == 200
    assert broker.list_symbols() == ["EUR_USD"]
    assert broker.get_open_position("XAUUSD")["positionId"] == "22"
    assert poll(fx + fx)[0] == 400
    assert poll("")[0] == 200 and broker.list_symbols() == []
    poll("HOLD=XAUUSD.a|22|SELL|0.2|2302|0|0|-2|100\n")
    assert broker.get_open_position("XAUUSD")["units"] == 20
    with patch.object(bridge.time, "time", return_value=2000000000) as clock:
        poll(fx.rstrip() + "|88\n")
        assert broker.get_quote("EURUSD")[2] == 1999999912
        clock.return_value += 3
        try:
            broker.get_quote("EURUSD")
        except RuntimeError as exc:
            assert "quote unavailable" in str(exc)
        else:
            raise AssertionError("fresh sync re-aged an old tick")
    poll("WATCH=EURUSD|1|2|1|0.00015|0.0001|1|5|4\n")
    assert broker.min_units("EURUSD") == broker.mt5_order_units(0.0002, "EURUSD") == 0.0002
    poll("WATCH=EURUSD|1|2|1|0.15|0.1|0.16|5|4\n")
    assert broker.min_units("EURUSD") is None
    for suffix in ("-pro", "_raw", "m"):
        assert poll(fx.replace(".a", suffix))[0] == 200
        assert broker.get_bid_ask("EUR_USD") == (1.1, 1.2)
    bar = "BAR=EURUSD.a|1000|1|2|1|2|10\n"
    poll(fx + "BROKER_TIME=1001\n" + bar)
    assert broker.get_candles("EURUSD", "5m")[0]["time"] == 1000
    for extra in ("BROKER_TIME=1500\n" + bar, "BROKER_TIME=999\n" + bar, bar * 2):
        poll(fx + extra)
        try:
            broker.get_candles("EURUSD", "5m")
        except RuntimeError as exc:
            assert "no candle" in str(exc)
        else:
            raise AssertionError("invalid window accepted")
    for watch, stop in ((fx.replace("1.1|1.2", "0|0"), 1), (fx, float("inf"))):
        poll(watch)
        try:
            broker.place_order("BUY", 1000, "EURUSD", sl=stop)
        except RuntimeError as exc:
            assert "quote unavailable" in str(exc) or "invalid order terms" in str(exc)
        else:
            raise AssertionError("invalid open accepted")

    for fields in ("BID=1\nASK=2\nCANDLE=1000|1|2|1|2|1\n", ""):
        assert bridge.handle_sync(f"SECRET={secret}\nSESSION=session\nINSTALL=instance\nMODE=DEMO\n"
                                  "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\n" + fields)[0] == 200
    for read in (broker.get_quote, broker.get_candles):
        try:
            read("EURUSD")
        except RuntimeError:
            pass
        else:
            raise AssertionError("partial sync re-used stale data")

    # A real multi-symbol Market Watch snapshot (v2.20+) carries several
    # bars per symbol, not just one — CopyRates fills its array newest
    # bar first, so the wire must carry them oldest-to-newest after the
    # EA's ArraySetAsSeries(rates, false) fix, or this window (and every
    # later one, forever) gets silently discarded by the check above.
    multi_bar = ("BAR=EURUSD.a|1000|1|1.1|0.9|1.05|10\n"
                 "BAR=EURUSD.a|1060|1.05|1.2|1.0|1.15|11\n"
                 "BAR=EURUSD.a|1120|1.15|1.3|1.1|1.25|12\n")
    poll(fx + "BROKER_TIME=1121\n" + multi_bar)
    got = broker.get_candles("EURUSD", "5m")
    assert [c["time"] for c in got] == [1000, 1060, 1120]
    assert got[0]["close"] == 1.05 and got[-1]["close"] == 1.25
    # A sync that still WATCHes this symbol but carries no BAR= line for
    # it at all (a quiet cycle, a brief CopyRates skip) must not wipe a
    # previously-good window to empty — that used to happen on every such
    # cycle and masked a working feed as "no candle data received". It is
    # kept only while still plausibly live: here timeframe_min=5, so the
    # threshold is max(2*300, 300)=600s past the window's last bar (1120).
    poll(fx + "BROKER_TIME=1300\n")  # age=180s, well inside the 600s limit
    kept = broker.get_candles("EURUSD", "5m")
    assert [c["time"] for c in kept] == [1000, 1060, 1120], "no-BAR sync wiped a good window"
    # Past that limit the kept window must expire — get_candles() goes
    # back to raising "no candle data", and the expiry itself logs a
    # rate-limited WARNING naming the symbol.
    buf_exp = io.StringIO()
    # EURUSD.a's drop-warning rate limit may still be "fresh" from an
    # earlier case above (it is keyed on real wall-clock time, not the
    # synthetic BROKER_TIME these tests use) — advance past it so this
    # expiry warning is not itself suppressed by that unrelated drop.
    with patch.object(bridge.time, "time", return_value=bridge.time.time() + 301), \
            contextlib.redirect_stdout(buf_exp):
        poll(fx + "BROKER_TIME=1721\n")  # age=601s, just past the 600s limit
    assert "[MT5][WARN]" in buf_exp.getvalue() and "EURUSD.a" in buf_exp.getvalue() \
        and "expired" in buf_exp.getvalue(), buf_exp.getvalue()
    try:
        broker.get_candles("EURUSD", "5m")
    except RuntimeError as exc:
        assert "no candle" in str(exc)
    else:
        raise AssertionError("an expired kept window should no longer be served")
    # The SAME window sent newest-first (what an EA without the
    # ArraySetAsSeries fix would send) is exactly what the strictly-
    # increasing check exists to catch, and must still discard it.
    reversed_bar = ("BAR=EURUSD.a|1120|1.15|1.3|1.1|1.25|12\n"
                     "BAR=EURUSD.a|1060|1.05|1.2|1.0|1.15|11\n"
                     "BAR=EURUSD.a|1000|1|1.1|0.9|1.05|10\n")
    poll(fx + "BROKER_TIME=1121\n" + reversed_bar)
    try:
        broker.get_candles("EURUSD", "5m")
    except RuntimeError as exc:
        assert "no candle" in str(exc)
    else:
        raise AssertionError("newest-first bars accepted as a valid window")

    # One symbol's momentarily bad tick (a spread freeze, a disabled
    # instrument) must not take the whole sync down with it — every OTHER
    # symbol's quotes, candles and open positions used to vanish right
    # along with it, every ~10s, until that one symbol's feed recovered.
    poll(fx + gold + holds)
    bad_tick = fx.replace("1.1|1.2", "nan|nan")
    status, body = poll(bad_tick + gold + holds)
    assert status == 200, (status, body)
    assert broker.get_open_position("XAUUSD")["positionId"] == "22"
    assert broker.get_bid_ask("XAUUSD.a") == (2300, 2301)
    try:
        broker.get_bid_ask("EURUSD")
    except RuntimeError:
        pass
    else:
        raise AssertionError("the symbol with the bad tick should not have a quote")
    # Restored on the next good sync, same as any other quote going stale.
    poll(fx + gold + holds)
    assert broker.get_bid_ask("EUR_USD") == (1.1, 1.2)
    # A duplicate symbol is a protocol-level error, not a momentary broker
    # read — that must still void the whole sync, exactly as before.
    assert poll(fx + fx)[0] == 400

    # A dropped candle window — bad ordering, a stale/out-of-window last
    # bar, or a malformed BAR= record — must print a WARNING naming the
    # symbol and the reason, not fail silently. It is also rate-limited:
    # the same symbol dropping again moments later must not log twice.
    # A fresh symbol (never used in an earlier candle-drop case above)
    # keeps this independent of that rate limit's own state.
    gbp = "WATCH=GBPUSD.a|1.25|1.26|100000|0.01|0.01|50|5|4\n"
    stale_bar = "BAR=GBPUSD.a|1000|1|2|1|2|10\n"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        poll(gbp + "BROKER_TIME=50000\n" + stale_bar)
    out = buf.getvalue()
    assert "[MT5][WARN]" in out and "GBPUSD.a" in out, out
    try:
        broker.get_candles("GBPUSD", "5m")
    except RuntimeError as exc:
        assert "no candle" in str(exc)
    else:
        raise AssertionError("stale window should still be dropped")
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        poll(gbp + "BROKER_TIME=50001\n" + stale_bar)
    assert "[MT5][WARN]" not in buf2.getvalue(), "the same drop must be rate-limited per symbol"

    # A malformed BAR= record (here: a non-finite value) is dropped on its
    # own, same as before. But it must not itself claim "dropped candle
    # window" — a symbol with no earlier good window has nothing to log
    # (it already reads as "no candle data"), and a symbol WITH one just
    # falls to the same keep-or-expire decision (and logging) as a sync
    # with no BAR= lines at all for it, per rule 1 above, rather than a
    # separate, possibly-inconsistent message.
    buf3 = io.StringIO()
    with contextlib.redirect_stdout(buf3):
        poll(gold + "BAR=XAUUSD.a|1000|nan|2301|2299|2300|10\n")
    assert "[MT5][WARN]" not in buf3.getvalue(), \
        "a malformed record for a symbol with no prior window has nothing to drop"
    # Re-establish a good window on a symbol never warned about before in
    # this file (the drop-warning rate limit keys on real wall-clock time,
    # not synthetic BROKER_TIME, so reusing EURUSD.a/XAUUSD.a here would let
    # an unrelated earlier warning above silently suppress this one), then
    # send it only a malformed BAR= this cycle (every record for it fails)
    # — that must be treated exactly like a sync with no BAR= for the
    # symbol: kept while fresh.
    nzd = "WATCH=NZDUSD.a|0.6|0.61|100000|0.01|0.01|50|5|4\n"
    poll(nzd + "BROKER_TIME=2000\n" +
         "BAR=NZDUSD.a|2000|1|2|1|2|10\n")
    assert broker.get_candles("NZDUSD", "5m")[-1]["time"] == 2000
    buf3b = io.StringIO()
    with contextlib.redirect_stdout(buf3b):
        poll(nzd + "BROKER_TIME=2100\n" + "BAR=NZDUSD.a|2100|nan|2|1|2|10\n")
    assert "[MT5][WARN]" not in buf3b.getvalue(), buf3b.getvalue()
    assert broker.get_candles("NZDUSD", "5m")[-1]["time"] == 2000, \
        "an all-malformed-BAR cycle should keep the last good window, same as no BAR= at all"
    # ...and past the keep limit, it expires with the SAME "expired"
    # wording as the no-BAR= case, not a separate "malformed" message.
    buf3c = io.StringIO()
    with patch.object(bridge.time, "time", return_value=bridge.time.time() + 301), \
            contextlib.redirect_stdout(buf3c):
        poll(nzd + "BROKER_TIME=2601\n" + "BAR=NZDUSD.a|2601|nan|2|1|2|10\n")
    assert "[MT5][WARN]" in buf3c.getvalue() and "expired" in buf3c.getvalue(), buf3c.getvalue()
    try:
        broker.get_candles("NZDUSD", "5m")
    except RuntimeError as exc:
        assert "no candle" in str(exc)
    else:
        raise AssertionError("an expired all-malformed-BAR window should no longer be served")

    # Every sync that carries Market Watch data also logs one summary line
    # with the BAR= line count and how many watched symbols kept a window —
    # but it is rate-limited the same way as the per-symbol warnings (rule
    # 3), so advance past that limit to see it unconditionally here.
    buf4 = io.StringIO()
    # +602 (two rate-limit intervals), not +301: the previous case (buf3c)
    # already advanced the shared _sync_info_at rate-limit timestamp by
    # +301 relative to roughly the same real wall-clock instant, and its
    # BAR= count (0) matches this sync's too, so +301 here would still
    # fall inside that same window and be suppressed.
    with patch.object(bridge.time, "time", return_value=bridge.time.time() + 602), \
            contextlib.redirect_stdout(buf4):
        poll(fx + gold + holds)
    assert "[MT5][INFO] sync parsed" in buf4.getvalue()

    # A repeat sync with the SAME BAR= line count, soon after, is
    # suppressed by the rate limit...
    buf4b = io.StringIO()
    with contextlib.redirect_stdout(buf4b):
        poll(fx + gold + holds)
    assert "[MT5][INFO] sync parsed" not in buf4b.getvalue(), \
        "an unchanged BAR= count must not re-log the summary within the rate limit"
    # ...but as soon as the count actually changes (feed starting/stopping),
    # it reprints immediately, without waiting for the rate limit.
    buf4c = io.StringIO()
    with contextlib.redirect_stdout(buf4c):
        poll(fx + gold + holds + "BAR=XAUUSD.a|9999|1|2|1|2|1\n")
    assert "[MT5][INFO] sync parsed" in buf4c.getvalue(), \
        "a changed BAR= count must reprint immediately even inside the rate limit"

    # The EA version the server receives is logged once per connect (i.e.
    # once per new/changed EA_VERSION on a session), not on every sync.
    buf5 = io.StringIO()
    with contextlib.redirect_stdout(buf5):
        bridge.handle_sync(f"SECRET={secret}\nSESSION=session\nINSTALL=instance\nMODE=DEMO\n"
                           "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\nEA_VERSION=2.23\n")
    assert "EA v2.23 connected" in buf5.getvalue()
    buf6 = io.StringIO()
    with contextlib.redirect_stdout(buf6):
        bridge.handle_sync(f"SECRET={secret}\nSESSION=session\nINSTALL=instance\nMODE=DEMO\n"
                           "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\nEA_VERSION=2.23\n")
    assert "connected" not in buf6.getvalue(), "an unchanged EA_VERSION must not re-log on every sync"

ea = (Path(__file__).resolve().parents[1] / "mt5" / "ApexBridge.mq5").read_text()
for fragment in ("SymbolsTotal(true)", "SYMBOL_VISIBLE", "SYMBOL_TRADE_MODE_DISABLED",
                 'body += "WATCH="', "PositionGetSymbol(j)", "CopyRates(name,",
                 "ArraySetAsSeries(rates, false)",
                 "NormalizeLots(p[6],", "trade.Buy(lots, p[6]", "trade.Sell(lots, p[6]",
                 "trade.PositionModify(ticket,", "trade.PositionClose(ticket)",
                 # v2.23.1 diagnostics: a non-synchronized symbol, an
                 # empty CopyRates() result and an actually-sent window
                 # each print a rate-limited line naming the symbol.
                 "SERIES_SYNCHRONIZED", "DiagShouldPrint", "GetLastError()",
                 "SymbolSelect(name, true)"):
    assert fragment in ea, fragment

assert "FreshTick(name, tick)" in ea and "FreshTick(p[6], currentTick)" in ea
assert "age <= 90" in ea and "TimeTradeServer() - tick.time" in ea
assert "barCursor = (barCursor + windows - 1) % windows" in ea
assert "GetTickCount64() - windowStart >= 1500" in ea
assert "TRADE_RETCODE_CONNECTION" in ea.split('string status;', 1)[0]
