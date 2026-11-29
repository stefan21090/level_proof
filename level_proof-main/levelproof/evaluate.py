"""Calibration (settings chosen on the calibration period only) and validation
(numbers measured on the validation period only, which the settings never saw)."""
import concurrent.futures as cf
import math
import time
from dataclasses import replace

import numpy as np
import pandas as pd

from . import config, engine, simulate
from .prep import in_period, interp_series, robust_std

H = pd.Timedelta(hours=1)
CASE_ORDER = ["low", "jump", "frozen", "drift"]
OFFSETS_CM = [5, 8, 10, 12, 15, 18, 20, 25, 30]
AGE_FRESH, AGE_OLD = "fresh (<= 1 h)", "old (1-3 h)"


# ---------------------------------------------------------------- helpers

def episodes(rows):
    """How many times the alarm goes from off to on (on at the first step counts)."""
    a = rows["alert"].astype(bool).values
    if len(a) == 0:
        return 0
    return int(a[0]) + int(np.sum(a[1:] & ~a[:-1]))


def episode_starts(rows):
    a = rows["alert"].astype(bool).values
    if len(a) == 0:
        return []
    on = np.r_[a[0], a[1:] & ~a[:-1]]
    return list(pd.DatetimeIndex(rows["t_utc"].values[on]))


def detect_time(rows, t0):
    """Minutes from t0 to the first step with an alarm and decision gauge_bad (None if never)."""
    m = (rows["t_utc"] >= t0).values & rows["alert"].astype(bool).values & (rows["decision"] == "gauge_bad").values
    if not m.any():
        return None
    return float((rows["t_utc"].values[m][0] - np.datetime64(t0)) / np.timedelta64(1, "m"))


def inj_times(a, b, every_h, gauge):
    """Start times from a + 3 h to b - 6 h every `every_h` hours, where a gauge value exists."""
    g = gauge.dropna()
    t = pd.date_range(a + 3 * H, b - 6 * H, freq=f"{int(every_h)}h")
    return [x for x in t if x in g.index]


class Bench:
    """Data needed by the replays: real gauge, accepted GNSS (sorted by t_avail), variants."""

    def __init__(self, gauge, gnss, model, variants=None):
        self.g = gauge.dropna()
        self.exp = engine._expected_arrays(model)
        self.s = {None: engine.gnss_arrays(gnss)}
        for name, v in (variants or {}).items():
            self.s[name] = engine.gnss_arrays(v)

    def _gnss(self, a, b, variant):
        d = self.s[variant]
        i = np.searchsorted(d["ta"], engine.minutes([a])[0], side="left")
        j = np.searchsorted(d["ta"], engine.minutes([b])[0], side="right")
        return {k: v[i:j] for k, v in d.items()}

    def real(self, p, a, b, variant=None):
        return engine.run(self.g[a - 24 * H:b], self._gnss(a - 6 * H, b, variant), self.exp, p, a, b)

    def inject(self, case, t0, p, duration_h=6, variant=None, **kw):
        g = self.g[t0 - 9 * H:t0 + duration_h * H]
        g = simulate.apply(g, case, t0, duration_h=duration_h, **kw)
        a, b = t0 - 3 * H, t0 + duration_h * H
        return engine.run(g, self._gnss(a - 6 * H, b, variant), self.exp, p, a, b)


# ---------------------------------------------------------------- parallel workers

_W = {}


def _init(bench):
    _W["bench"] = bench


def _task_inject(task):
    case, t0, pd_, duration_h, variant, kw = task
    rows = _W["bench"].inject(case, t0, engine.Params.from_dict(pd_), duration_h, variant, **kw)
    return detect_time(rows, t0)


def _task_grid(task):
    pd_, cal_a, cal_b, times = task
    b = _W["bench"]
    p = engine.Params.from_dict(pd_)
    fa = episodes(b.real(p, cal_a, cal_b))
    if fa:
        return {"false_alarms": fa}
    dts = []
    for t0 in times:
        for sign in (1, -1):
            dts.append(detect_time(b.inject("offset", t0, p, 6, None, jump_cm=25 * sign), t0))
    det = [x for x in dts if x is not None]
    med = float(np.median([360.0 if x is None else x for x in dts])) if dts else 360.0
    frac = len(det) / len(dts) if dts else 0.0
    return {"false_alarms": 0, "score": med + 200 * (1 - frac), "median_min": med,
            "detected": frac, "tests": len(dts)}


def _pool(bench, par):
    return cf.ProcessPoolExecutor(max_workers=max(1, par), initializer=_init, initargs=(bench,))


# ---------------------------------------------------------------- calibration

DESIGN = {
    "frozen_soft": "40 min of identical readings is suspicious only if the water should move",
    "window_min": "2 h look-back keeps several satellite arcs",
    "clear_steps": "30 min of agreement before clearing an alert",
    "jump_memory_h": "a jump stays relevant for 3 h",
    "gnss_ok_age_min": "GNSS counts as current if the last value is <= 1 h old",
    "gnss_max_age_min": "beyond 2 h GNSS is reported as missing",
    "good_min_n": "at least 3 values",
    "good_min_const": "from at least 2 constellations",
    "anchor_h": "3 h of GNSS values anchor the GNSS-based level",
}


def _runs(values):
    """Lengths and index ranges of runs of identical consecutive values (NaN breaks a run)."""
    out = []
    start = 0
    for i in range(1, len(values) + 1):
        if i == len(values) or not (values[i] == values[i - 1]):
            out.append((start, i))
            start = i
    return out


def gauge_on_grid(gauge, period):
    g = gauge[in_period(gauge.index, period)]
    full = pd.date_range(period[0], period[1] - pd.Timedelta(minutes=10), freq="10min")
    return g.reindex(full)


def calibrate(bench, gauge, gnss, model, info, par=4, log=print):
    t_cal = time.time()
    cal_a, cal_b = config.CAL[0] + config.WARMUP_H * H, config.CAL[1]
    p = engine.Params()
    prov = {}

    def cal(name, value, rule):
        setattr(p, name, value)
        prov[name] = {"value": value, "origin": "calibration data", "rule": rule}

    cal("sigma_model_cm", round(float(info["sigma_model_cm"]), 1), "std of (gauge - expected level) on calibration")

    g = gauge_on_grid(gauge, config.CAL)
    exp = pd.Series(np.interp(engine.minutes(g.index), *bench.exp), index=g.index)
    v = g.values
    runs = [(a, b) for a, b in _runs(v) if not np.isnan(v[a])]
    longest = max(b - a for a, b in runs) if runs else 1
    cal("frozen_hard", int(max(6, 2 * longest)),
        f"2 x longest run of identical real readings ({longest}), at least 6")
    long_runs = [(a, b) for a, b in runs if b - a >= p.frozen_soft]
    if long_runs:
        ch = max(float(exp.values[a:b].max() - exp.values[a:b].min()) for a, b in long_runs)
        cal("frozen_model_cm", int(max(8, math.ceil(1.5 * ch - 1e-9))),
            f"1.5 x largest expected-level change during a real run of {p.frozen_soft}+ identical "
            f"readings ({ch:.1f} cm), at least 8")
    else:
        cal("frozen_model_cm", 8, f"no real run of {p.frozen_soft}+ identical readings in calibration")
    d = np.diff(v) - np.diff(exp.values)
    dmax = float(np.nanmax(np.abs(d)))
    cal("jump_cm", int(max(10, math.ceil(1.5 * dmax - 1e-9))),
        f"1.5 x largest real 10-min change not explained by the expected level ({dmax:.1f} cm), at least 10")

    a = gnss[gnss["accepted"].astype(bool)]
    a = a[in_period(a["t_eff"], config.CAL)]
    r = interp_series(gauge, pd.DatetimeIndex(a["t_eff"])) - a["level_cm"].values
    cal("sigma_ret_cm", round(robust_std(r), 1), "robust std of (gauge - one GNSS value)")

    rows = bench.real(p, cal_a, cal_b)
    fresh = rows[(rows["gnss_age_min"] <= 30) & rows["gnss_est_cm"].notna()]
    err = fresh["gnss_est_cm"].values - fresh["gauge_cm"].values
    cal("sigma_est_cm", round(float(np.sqrt(np.mean(err ** 2))), 1),
        f"RMS error of the GNSS-based level with data <= 30 min old ({len(fresh)} steps)")
    rr = g - exp
    best = 0.0
    for hours in (1, 2, 3):
        dd = (rr.shift(-6 * hours) - rr).dropna().values
        if len(dd):
            best = max(best, float(np.sqrt(np.mean(dd ** 2))) / hours)
    cal("sigma_age_cm_per_h", round(best, 1), "largest RMS change per hour of (gauge - expected level) over 1-3 h")
    sp = rows[(rows["gnss_status"] == "ok") & (rows["gnss_n"] >= 3)]["gnss_spread_cm"].dropna().values
    cal("good_max_spread_cm", int(math.ceil(np.percentile(sp, 95) - 1e-9)) if len(sp) else p.good_max_spread_cm,
        "95th percentile of the real spread of the latest GNSS values around the expected-level shape")
    cal("model_margin_cm", int(math.ceil(1.5 * p.sigma_model_cm - 1e-9)), "1.5 x sigma_model_cm")

    # grid search
    times = inj_times(cal_a, cal_b, 4, gauge)
    combos = [(band, k, persist, nmin) for band in (12, 15, 18, 22) for k in (3, 4, 6)
              for persist in (1, 2, 3) for nmin in (2, 3)]
    tasks = []
    for band, k, persist, nmin in combos:
        q = replace(p, band_cm=band, last_k=k, persist=persist, min_n_cmp=nmin)
        tasks.append((q.to_dict(), cal_a, cal_b, times))
    t0 = time.time()
    with _pool(bench, par) as ex:
        results = list(ex.map(_task_grid, tasks))
    grid = []
    for (band, k, persist, nmin), res in zip(combos, results):
        grid.append({"band_cm": band, "last_k": k, "persist": persist, "min_n_cmp": nmin, **res})
    ok = [x for x in grid if x["false_alarms"] == 0]
    if not ok:
        raise RuntimeError("No setting gives zero false alarms on the calibration period: check the data.")
    best = min(ok, key=lambda x: (round(x["score"], 6), x["band_cm"], -x["persist"], -x["min_n_cmp"], x["last_k"]))
    rule = ("grid search: zero false alarms on real calibration data, then fastest detection of "
            f"+-25 cm offsets injected every 4 h ({2 * len(times)} tests)")
    for name in ("band_cm", "last_k", "persist", "min_n_cmp"):
        cal(name, best[name], rule)
    log(f"   grid: {len(combos)} combinations in {time.time() - t0:.0f} s; chosen band={best['band_cm']} "
        f"k={best['last_k']} persist={best['persist']} nmin={best['min_n_cmp']}")
    for name, why in DESIGN.items():
        prov[name] = {"value": getattr(p, name), "origin": "design choice", "rule": why}
    n_cal = sum(1 for x in prov.values() if x["origin"] == "calibration data")
    n_des = len(prov) - n_cal
    return p, prov, grid, {"n_calibrated": n_cal, "n_design": n_des, "time_s": round(time.time() - t_cal, 1)}


# ---------------------------------------------------------------- validation

def _noise(gauge, a):
    if len(a) == 0:
        return {"std": None, "robust": None, "mean": None, "n": 0, "corr": None}
    gi = interp_series(gauge, pd.DatetimeIndex(a["t_eff"]))
    e = a["level_cm"].values - gi
    return {"std": round(float(np.std(e, ddof=1)), 2), "robust": round(robust_std(e), 2),
            "mean": round(float(np.mean(e)), 2), "n": int(len(e)),
            "corr": round(float(np.corrcoef(a["level_cm"].values, gi)[0, 1]), 4)}


def _hours_without(a, period):
    hours = pd.date_range(period[0], period[1] - H, freq="h")
    have = pd.DatetimeIndex(a["t_eff"]).floor("h").unique()
    return int(len(hours.difference(have))), int(len(hours))


def hourly_comparison(gauge, a, period, paired=False, time_col="t_eff"):
    """Hourly means, then a centred 3-hour moving mean, GNSS against the tide gauge.

    Standard way (paired=False): the gauge hourly mean uses all its readings of the hour.
    """
    hours = pd.date_range(period[0], period[1] - H, freq="h")
    hr = pd.DatetimeIndex(a[time_col]).floor("h")
    gh = pd.Series(a["level_cm"].values, index=hr).groupby(level=0).mean().reindex(hours)
    if paired:
        gi = interp_series(gauge, pd.DatetimeIndex(a["t_eff"]))
        uh = pd.Series(gi, index=hr).groupby(level=0).mean().reindex(hours)
    else:
        g = gauge.dropna()
        uh = g.groupby(g.index.floor("h")).mean().reindex(hours)
    g3 = gh.rolling(3, center=True, min_periods=1).mean()
    u3 = uh.rolling(3, center=True, min_periods=1).mean()
    ok = g3.notna() & u3.notna()
    return {"corr": round(float(np.corrcoef(g3[ok], u3[ok])[0, 1]), 4),
            "std": round(float(np.std((g3 - u3)[ok], ddof=1)), 2), "hours": int(ok.sum())}


def _stats(dts):
    det = [x for x in dts if x is not None]
    return {"frac": round(len(det) / len(dts), 4) if dts else None,
            "median": float(np.median(det)) if det else None,
            "p90": float(np.percentile(det, 90)) if det else None,
            "n": len(dts)}


def validate(bench, gauge, gnss, model, p, par=4, rapido=False, log=print):
    t_all = time.time()
    va, vb = config.VAL
    every = 6 if rapido else 3
    m = {"rapido": bool(rapido), "every_h": every}
    acc = gnss[gnss["accepted"].astype(bool)]
    a_val = acc[in_period(acc["t_eff"], config.VAL)]
    a_cal = acc[in_period(acc["t_eff"], config.CAL)]
    m["noise"] = {"val": _noise(gauge, a_val), "cal": _noise(gauge, a_cal)}

    m["hourly"] = hourly_comparison(gauge, a_val, config.VAL)

    # real replay over both periods
    t0 = time.time()
    rows = bench.real(p, config.CAL[0] + config.WARMUP_H * H, vb)
    ms = (time.time() - t0) * 1000 / max(1, len(rows))
    starts = episode_starts(rows)
    fa_cal = [t for t in starts if config.CAL[0] <= t < config.CAL[1]]
    fa_val = [t for t in starts if va <= t < vb]
    rv = rows[in_period(rows["t_utc"], config.VAL)]
    m["false_alarms"] = {"cal": len(fa_cal), "val": len(fa_val)}
    m["false_alarm_times_cal_utc"] = [str(t) for t in fa_cal]
    m["false_alarm_times_val_utc"] = [str(t) for t in fa_val]
    m["unverified_steps_val"] = int((rv["decision"] == "unverified").sum())
    m["steps_val"] = int(len(rv))
    m["ms_per_step"] = round(ms, 3)
    m["val_days"] = int(round((vb - va) / pd.Timedelta(days=1)))

    # quality of the GNSS-based value used as operational level
    oper = []
    for label, lo, hi in ((AGE_FRESH, -1, 60), (AGE_OLD, 60, 180)):
        x = rv[(rv["gnss_age_min"] > lo) & (rv["gnss_age_min"] <= hi) & rv["gnss_est_cm"].notna()]
        e = (x["gnss_est_cm"] - x["gauge_cm"]).values
        if len(e):
            k = int(np.argmax(np.abs(e)))
            oper.append({"age": label, "rms": round(float(np.sqrt(np.mean(e ** 2))), 2),
                         "p95": round(float(np.percentile(np.abs(e), 95)), 1),
                         "max": round(float(np.abs(e[k])), 1), "max_time_utc": str(x["t_utc"].iloc[k]),
                         "within": round(float(np.mean(np.abs(e) <= x["gnss_sigma_cm"].values)), 4),
                         "steps": int(len(e))})
        else:
            oper.append({"age": label, "rms": None, "p95": None, "max": None, "max_time_utc": None,
                         "within": None, "steps": 0})
    m["operational"] = oper
    nh, tot = _hours_without(a_val, config.VAL)
    m["hours_no_gnss"] = {"val": nh, "total": tot}

    # simulated cases and offsets
    times = inj_times(va, vb, every, gauge)
    status = pd.Series(rows["gnss_status"].values, index=pd.DatetimeIndex(rows["t_utc"]))
    ok_at = np.array([status.get(t, "missing") == "ok" for t in times])
    m["n_tests"] = len(times)
    pdict = p.to_dict()
    tasks = []
    for case in CASE_ORDER:
        tasks += [(case, t, pdict, 6, None, {}) for t in times]
    for x in OFFSETS_CM:
        for sign in (1, -1):
            tasks += [("offset", t, pdict, 3, None, {"jump_cm": sign * x}) for t in times]
    no_gal = gnss[gnss["constellation"] != "Galileo"]
    near = gnss.copy()
    end = pd.to_datetime(near["t_utc"]) + pd.to_timedelta(near["delT_min"] / 2.0, unit="min")
    near["t_avail"] = end.dt.ceil("h") + pd.Timedelta(minutes=15)
    tasks += [("low", t, pdict, 6, "no_galileo", {}) for t in times]
    tasks += [(c, t, pdict, 6, "near_rt", {}) for c in ("low", "jump") for t in times]
    bench.s["no_galileo"] = engine.gnss_arrays(no_gal)
    bench.s["near_rt"] = engine.gnss_arrays(near)
    t0 = time.time()
    with _pool(bench, par) as ex:
        res = list(ex.map(_task_inject, tasks, chunksize=32))
    n = len(times)
    k = 0
    cases = {}
    for case in CASE_ORDER:
        dts = res[k:k + n]
        k += n
        cases[case] = {"all": _stats(dts), "ok": _stats([d for d, o in zip(dts, ok_at) if o]),
                       "n_gap": int((~ok_at).sum())}
        log(f"   case {case}: detected {100 * cases[case]['all']['frac']:.0f}% within 6 h, "
            f"median {cases[case]['all']['median'] or 0:.0f} min ({n} tests)")
    m["cases"] = cases
    offs = {}
    for x in OFFSETS_CM:
        dts = res[k:k + n] + res[k + n:k + 2 * n]
        k += 2 * n
        okk = np.r_[ok_at, ok_at]
        det = np.array([d is not None for d in dts])
        offs[str(x)] = {"all": round(float(det.mean()), 4), "ok": round(float(det[okk].mean()), 4) if okk.any() else None}
    m["offsets"] = offs
    m["smallest_offset_90pct_cm"] = next((x for x in OFFSETS_CM if offs[str(x)]["all"] >= 0.9), None)
    m["smallest_offset_90pct_gnss_ok_cm"] = next(
        (x for x in OFFSETS_CM if offs[str(x)]["ok"] is not None and offs[str(x)]["ok"] >= 0.9), None)
    so = m["smallest_offset_90pct_gnss_ok_cm"]
    log(f"   smallest offset detected (>=90%, GNSS available): {so if so is not None else 'none below 30'} cm")
    low_ng = _stats(res[k:k + n])
    k += n
    nrt_low, nrt_jump = _stats(res[k:k + n]), _stats(res[k + n:k + 2 * n])
    k += 2 * n

    # Galileo
    counts = a_val["constellation"].value_counts()
    ng_val = a_val[a_val["constellation"] != "Galileo"]
    rows_ng = bench.real(p, config.CAL[0] + config.WARMUP_H * H, vb, variant="no_galileo")
    fa_ng = [t for t in episode_starts(rows_ng) if va <= t < vb]
    m["galileo"] = {
        "counts_val": {c: int(counts.get(c, 0)) for c in ("GPS", "GLONASS", "Galileo")},
        "values_with": int(len(a_val)), "values_without": int(len(ng_val)),
        "hours_no_gnss_with": nh, "hours_no_gnss_without": _hours_without(ng_val, config.VAL)[0],
        "noise_galileo_cm": _noise(gauge, a_val[a_val["constellation"] == "Galileo"])["std"],
        "noise_gps_glonass_cm": _noise(gauge, ng_val)["std"],
        "low_median_with_min": cases["low"]["all"]["median"],
        "low_median_without_min": low_ng["median"],
        "low_without": low_ng,
        "false_alarms_without": len(fa_ng),
    }

    # closer to real time: hourly files, available 15 min after the end of each hour
    nv = near[near["accepted"].astype(bool)]
    nv = nv[in_period(nv["t_eff"], config.VAL)]
    d_replay = float(np.median((pd.to_datetime(a_val["t_avail"]) - pd.to_datetime(a_val["t_eff"])) / pd.Timedelta(minutes=1)))
    d_hourly = float(np.median((pd.to_datetime(nv["t_avail"]) - pd.to_datetime(nv["t_eff"])) / pd.Timedelta(minutes=1)))
    rows_nrt = bench.real(p, config.CAL[0] + config.WARMUP_H * H, vb, variant="near_rt")
    fa_nrt = [t for t in episode_starts(rows_nrt) if va <= t < vb]
    m["near_rt"] = {
        "note": "GNSS data arrive as hourly files, 15 min after the end of each hour",
        "delay_replay_min": round(d_replay, 1), "delay_hourly_min": round(d_hourly, 1),
        "low_median_replay_min": cases["low"]["all"]["median"], "low_median_hourly_min": nrt_low["median"],
        "jump_median_replay_min": cases["jump"]["all"]["median"], "jump_median_hourly_min": nrt_jump["median"],
        "low_hourly": nrt_low, "jump_hourly": nrt_jump,
        "false_alarms_replay": len(fa_val), "false_alarms_hourly": len(fa_nrt),
    }
    log(f"   near real time (hourly files): low case median {nrt_low['median'] or 0:.0f} min, "
        f"false alarms {len(fa_nrt)}")
    m["time_s"] = round(time.time() - t_all, 1)
    return m, rows
