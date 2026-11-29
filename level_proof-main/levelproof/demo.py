"""Scenarios shown by the dashboard and the facts of the guided demo (shared by the
dashboard and by pipeline/controlla.py, so both give the same numbers)."""
from datetime import date

import pandas as pd

from . import config, engine, simulate

H = pd.Timedelta(hours=1)
DEMO_DAY = date(2019, 11, 12)


def view_bounds(day, first, last):
    """Shown period (UTC): 12:00 -> 01:00 next day on 12 Nov 2019, otherwise 00:00 -> 01:00."""
    d = pd.Timestamp(day)
    a_loc = d + 12 * H if day == DEMO_DAY else d
    b_loc = d + pd.Timedelta(days=1) + H
    a = max(config.from_local(a_loc), first + 6 * H)
    b = min(config.from_local(b_loc), last)
    return a, b


def local_hhmm(day, hhmm, next_day=False):
    base = pd.Timestamp(day) + (pd.Timedelta(days=1) if next_day else pd.Timedelta(0))
    return config.from_local(base + pd.Timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[3:])))


def scenario(gauge, gnss_arrays, expected, p, case, day, start_hhmm):
    """Replay of one day with one case. The engine only receives the numbers, never the case."""
    first, last = gauge.index[0], gauge.index[-1]
    a, b = view_bounds(day, first, last)
    t0 = local_hhmm(day, start_hhmm)
    shown = simulate.apply(gauge, case, t0) if case != "none" else gauge
    run_a = max(a - 3 * H, first + 3 * H)
    rows = engine.run(shown[run_a - 24 * H:b + H], gnss_arrays, expected, p, run_a, b + pd.Timedelta(minutes=10))
    rows = rows[rows["t_utc"] >= a].reset_index(drop=True)
    return {"rows": rows, "a": a, "b": b, "t0": t0}


def facts(sc_low, passes):
    """Detection time, 110 cm crossings and last GNSS value of the guided demo (UTC)."""
    r = sc_low["rows"]
    t19 = local_hhmm(DEMO_DAY, "19:00")
    t_end = local_hhmm(DEMO_DAY, "23:40")
    hit = r[(r["t_utc"] >= t19) & r["alert"] & (r["decision"] == "gauge_bad")]
    after = r[r["t_utc"] >= t19]
    op110 = after[after["op_cm"] >= 110]["t_utc"]
    g110 = after[after["gauge_cm"] >= 110]["t_utc"]
    got = passes[passes["t_avail"] <= t_end]
    at_end = r[r["t_utc"] <= t_end]
    return {
        "t19": t19, "t_end": t_end,
        "detect": hit["t_utc"].iloc[0] if len(hit) else None,
        "op110": op110.iloc[0] if len(op110) else None,
        "gauge110": g110.iloc[0] if len(g110) else None,
        "last_gnss": got["t_avail"].max() if len(got) else None,
        "row_end": at_end.iloc[-1] if len(at_end) else None,
    }
