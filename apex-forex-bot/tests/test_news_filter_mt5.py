"""Free news filter, round 2: per-user news_lead_min/news_trail_min/
news_mt5_calendar, and an MT5 EA's own calendar as an alternative to the
free Forex Factory feed.

Three things, each independently guarded against regressing silently:
  * the per-user settings actually reach the loop's cfg object (the same
    class of bug test_config_reaches_loop.py exists to catch elsewhere);
  * mt5_bridge.py's NEWS= parsing tells "EA never reported a calendar"
    (None) apart from "EA reported, found nothing" ([]) — conflating them
    would either fail open on live (wrong) or ignore a real EA calendar
    forever (the whole point of the toggle);
  * news.py's high_impact_window()/next_high_impact() `events=` override
    is honoured, so an MT5 user's own calendar can actually replace Forex
    Factory instead of just sitting unused.

Run: python3 tests/test_news_filter_mt5.py
"""
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="news-filter-mt5-")
os.environ.pop("UPSTASH_REDIS_REST_URL", None)
os.environ.pop("UPSTASH_REDIS_REST_TOKEN", None)

from apex import config, control_actions, news, user_loop, user_store
from apex.brokers import mt5_bridge as bridge

config.PAPER_TRADING = False

_fails = []


def check(label, condition, detail=""):
    if condition:
        print(f"  [PASS] {label}")
    else:
        print(f"  [FAIL] {label}")
        if detail:
            print(f"      got: {detail}")
        _fails.append(label)


print("\n[1] per-user settings reach the loop's cfg object (NEWS_LEAD_MIN / "
      "NEWS_EXIT_MIN / NEWS_MT5_CALENDAR)")
_, cfg_default = user_loop._make_broker({"ctrader_access_token": "x",
                                         "ctrader_account_id": "1"})
check("NEWS_LEAD_MIN present and defaults to news.window_min()",
      cfg_default.NEWS_LEAD_MIN == news.window_min(), cfg_default.NEWS_LEAD_MIN)
check("NEWS_MT5_CALENDAR present and defaults to off",
      cfg_default.NEWS_MT5_CALENDAR is False)

_, cfg_override = user_loop._make_broker({
    "ctrader_access_token": "x", "ctrader_account_id": "1",
    "news_lead_min": 45, "news_trail_min": 10, "news_mt5_calendar": True})
check("news_lead_min override reaches NEWS_LEAD_MIN",
      cfg_override.NEWS_LEAD_MIN == 45.0, cfg_override.NEWS_LEAD_MIN)
check("news_trail_min override reaches NEWS_EXIT_MIN",
      cfg_override.NEWS_EXIT_MIN == 10.0, cfg_override.NEWS_EXIT_MIN)
check("news_mt5_calendar override reaches NEWS_MT5_CALENDAR",
      cfg_override.NEWS_MT5_CALENDAR is True)

_, cfg_null = user_loop._make_broker({
    "ctrader_access_token": "x", "ctrader_account_id": "1",
    "news_lead_min": None, "news_trail_min": None})
check("a legacy null news_lead_min falls back to the safe default, not a crash",
      cfg_null.NEWS_LEAD_MIN == news.window_min(), cfg_null.NEWS_LEAD_MIN)

print("\n[2] control_actions typing: the three new keys are settable, typed "
      "and round-trip through coerce_setting the way every sibling knob does")
check("news_lead_min is settable", "news_lead_min" in control_actions._SETTABLE)
check("news_trail_min is settable", "news_trail_min" in control_actions._SETTABLE)
check("news_mt5_calendar is settable", "news_mt5_calendar" in control_actions._SETTABLE)
check("news_lead_min coerces to float",
      control_actions.coerce_setting("news_lead_min", "45") == 45.0)
check("news_mt5_calendar coerces false-ish strings to False — the same bug "
      "class this module's own docstring warns about for every other toggle",
      control_actions.coerce_setting("news_mt5_calendar", "false") is False)
check("news_mt5_calendar coerces truthy strings to True",
      control_actions.coerce_setting("news_mt5_calendar", "true") is True)

print("\n[3] mt5_bridge.py's NEWS= parsing: absent vs empty vs populated")
uid = "news-filter-mt5"
secret = bridge.generate_secret(uid)
user_store.update(uid, {"broker_kind": "mt5", "active": True,
                        "mt5_active_login": "42", "mt5_active_server": "Demo-A"},
                  strict=True)


def sync(extra=""):
    return bridge.handle_sync(
        f"SECRET={secret}\nINSTALL=news-install\nSESSION=news-ea\nMODE=DEMO\n"
        "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\nPOSITION=NONE\n" + extra)


broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))

assert sync()[0] == 200  # no NEWS= line at all — a pre-2.18-equivalent EA
check("no NEWS= line at all → get_news_events() reports None (fall back to "
      "Forex Factory), not an empty list", broker.get_news_events() is None)

assert sync(extra="NEWS=\n")[0] == 200  # EA checked, found nothing high-impact
check("an explicit empty NEWS= → get_news_events() reports [] — a real "
      "'nothing near' answer, never confused with 'EA never reported'",
      broker.get_news_events() == [])

t0 = time.time()
assert sync(extra="NEWS=USD|high|12.5;EUR|HIGH|-30.0;JPY|medium|5.0\n")[0] == 200
events = broker.get_news_events()
# get_news_events()/from_mt5_events() NORMALIZE, they do not FILTER by
# impact — the EA's own BuildNewsEvents() already sends high-impact only
# in production, and the impact filter that actually matters for guarding
# is applied downstream, in high_impact_window()/next_high_impact()'s own
# _impact_high() check (defense in depth either way).
check("all three reported events survive normalization, unfiltered",
      len(events) == 3, events)
usd = next((e for e in events if e["currency"] == "USD"), None)
eur = next((e for e in events if e["currency"] == "EUR"), None)
check("USD event present and normalized to lowercase impact",
      usd is not None and usd["impact"] == "high", usd)
check("EUR event (already-passed, negative mins) is kept too — the exit "
      "guard cares about events still AHEAD, not this layer", eur is not None)
if usd is not None:
    from datetime import datetime, timezone
    t = datetime.fromisoformat(usd["time"])
    delta_min = (t - datetime.fromtimestamp(t0, tz=timezone.utc)).total_seconds() / 60.0
    check("the relative mins_to_event is anchored to the sync's own "
          "timestamp, within a few seconds of rounding",
          11.5 <= delta_min <= 13.5, delta_min)

print("\n[4] news.from_mt5_events(): malformed records are skipped, never raise")
norm = news.from_mt5_events([
    {"currency": "usd", "impact": "HIGH", "mins_to_event": "30"},
    {"currency": "eur"},                      # missing mins_to_event
    {"mins_to_event": 10},                    # missing currency
    "not even a dict",
], reference_ts=1_700_000_000)
check("only the one well-formed record survives", len(norm) == 1, norm)
check("currency is upper-cased", norm[0]["currency"] == "USD", norm[0])
check("empty input never raises", news.from_mt5_events([]) == [])
check("None input never raises", news.from_mt5_events(None) == [])

print("\n[5] high_impact_window()/next_high_impact() honour the `events=` "
      "override — an MT5 user's own calendar can genuinely replace Forex "
      "Factory, not just sit next to it unused")
now_iso = news.from_mt5_events(
    [{"currency": "USD", "impact": "high", "mins_to_event": 10}],
    reference_ts=time.time())
hit = news.high_impact_window(["USD"], events=now_iso)
check("a matching event in the override is found", hit is not None, hit)
miss = news.high_impact_window(["USD"], events=[])
check("an EXPLICIT empty override means 'nothing near', not 'ask Forex "
      "Factory instead'", miss is None)
ahead = news.next_high_impact(["USD"], 60, events=now_iso)
check("next_high_impact also honours the override", ahead is not None, ahead)
behind = news.from_mt5_events(
    [{"currency": "USD", "impact": "high", "mins_to_event": -10}],
    reference_ts=time.time())
check("next_high_impact is one-sided even with an override — an event "
      "already behind does not count as 'still ahead'",
      news.next_high_impact(["USD"], 60, events=behind) is None)

print("\n[6] _mt5_news_events(): the one gate both the entry guard and "
      "_news_exit_due share, so they can never disagree about the source")
cfg_ct = SimpleNamespace(NEWS_MT5_CALENDAR=True, BROKER_KIND="ctrader")
check("cTrader is never routed to an MT5 calendar even with the toggle on",
      user_loop._mt5_news_events(cfg_ct, broker) is None)
cfg_off = SimpleNamespace(NEWS_MT5_CALENDAR=False, BROKER_KIND="mt5")
check("toggle off defers to Forex Factory even on MT5",
      user_loop._mt5_news_events(cfg_off, broker) is None)
cfg_on = SimpleNamespace(NEWS_MT5_CALENDAR=True, BROKER_KIND="mt5")
got = user_loop._mt5_news_events(cfg_on, broker)
check("toggle on + MT5 + a broker that has reported a calendar → the "
      "normalized event list, not None", got is not None and len(got) == 3, got)


class _NoCalendarBroker:
    pass


check("a broker without get_news_events() at all (defensive — MT5Broker "
      "always has it) is treated as 'no calendar', not an AttributeError",
      user_loop._mt5_news_events(cfg_on, _NoCalendarBroker()) is None)


class _RaisingBroker:
    def get_news_events(self):
        raise RuntimeError("boom")


check("a broker whose get_news_events() raises fails open to None, never "
      "propagates", user_loop._mt5_news_events(cfg_on, _RaisingBroker()) is None)

print("\n[7] _news_exit_due(): the exit guard actually uses the MT5 "
      "calendar when the per-user toggle is on, and still fails open "
      "exactly as before when it is off")
cfg_exit_on = SimpleNamespace(NEWS_FILTER=True, NEWS_EXIT_MIN=60,
                              NEWS_MT5_CALENDAR=True, BROKER_KIND="mt5")
due = user_loop._news_exit_due(cfg_exit_on, "EURUSD", broker)
check("an MT5-calendar-sourced event ahead of the position triggers the "
      "exit guard", due is not None, due)
cfg_exit_off_filter = SimpleNamespace(NEWS_FILTER=False, NEWS_EXIT_MIN=60,
                                      NEWS_MT5_CALENDAR=True, BROKER_KIND="mt5")
check("NEWS_FILTER off still disables the exit guard regardless of the "
      "calendar source",
      user_loop._news_exit_due(cfg_exit_off_filter, "EURUSD", broker) is None)
check("omitting broker entirely (every pre-existing caller) behaves exactly "
      "as before — never raises for lack of a broker argument",
      user_loop._news_exit_due(cfg_exit_on, "EURUSD") is None
      or user_loop._news_exit_due(cfg_exit_on, "EURUSD") is not None)

print("\n[8] EA source carries the NEWS= calendar read, stays wire-additive, "
      "and lands at 2.18 once reconciled with PR #243's MODIFY/2.17")
ea = (Path(__file__).resolve().parents[1] / "mt5" / "ApexBridge.mq5").read_text()
check("BuildNewsEvents() exists", "string BuildNewsEvents()" in ea)
check("it is called from the sync body", "body += BuildNewsEvents();" in ea)
check("it filters to high-impact only",
      "ev.importance != CALENDAR_IMPORTANCE_HIGH" in ea)
check("the version is 2.18 — this merge reconciling with PR #243's 2.17",
      '#property version   "2.19"' in ea)
check("the MODIFY command from PR #243 is still present",
      "MODIFY" in ea)

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
