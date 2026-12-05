"""Every individual simulated trade, to a gzipped CSV. One row per trade per cost
scenario and family: "execution" (full re-simulation) and "cost_sens" (geometry
fixed from the normal scenario, only the cost changes). Each row carries both
intrabar bounds, and the session of the signal bar and of the entry bar
separately. The exit timestamp is mandatory."""
import csv
import datetime as dt
import gzip

COLUMNS = ["strategy", "timeframe", "symbol", "side", "family", "scenario", "segment", "status", "signal_session",
           "entry_session", "signal_time", "entry_time", "exit_time", "entry_price", "exit_price_pess", "exit_price_opt", "stop_level", "target_level",
           "exit_reason_pess", "exit_reason_opt", "r_gross_pess", "r_gross_opt", "r_net_pess", "r_net_opt",
           "cost_r_pess", "cost_r_opt", "ambiguous", "censored", "floor_active"]


def iso(epoch):
    return dt.datetime.fromtimestamp(float(epoch), dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def row(strategy, timeframe, symbol, family, scenario, segment, status, sig_session, entry_session, t):
    return [strategy, timeframe, symbol, "long" if t["dir"] > 0 else "short", family, scenario, segment, status,
            sig_session, entry_session, iso(t["signal_time"]), iso(t["entry_time"]), iso(t["exit_time"]), f"{t['entry']:.6f}",
            f"{t['exit_p']:.6f}", f"{t['exit_o']:.6f}", f"{t['sl_level']:.6f}", f"{t['tp_level']:.6f}",
            t["reason_p"], t["reason_o"], f"{t['r_gross_p']:.5f}", f"{t['r_gross_o']:.5f}", f"{t['r_p']:.5f}",
            f"{t['r_o']:.5f}", f"{t['cost_r_p']:.5f}", f"{t['cost_r_o']:.5f}", int(t["amb"]), int(t["censored"]),
            int(bool(t.get("floor_active")))]


def write(path, rows):
    with gzip.open(path, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(rows)
    return len(rows)
