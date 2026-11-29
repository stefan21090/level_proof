"""Preparation from past data only: expected level, GNSS levels, causal outlier filter."""
import numpy as np
import pandas as pd

from . import astro_tide, config
from .io_data import DataError

RH_MIN, RH_MAX = 15.0, 18.6      # physical range of the reflector height at VEN1 (m)
GATE_CM = 30                     # causal filter: largest jump from the recent median
ANCHOR_H = 3                     # causal filter: look-back (h)

_NS_MIN = 60e9


def _f(t):
    """Datetimes -> float minutes (for fast interpolation)."""
    return pd.DatetimeIndex(t).as_unit("ns").asi8.astype(float) / _NS_MIN


def interp_series(s, t):
    """Linear interpolation of a time series (valid values only) at the instants t."""
    s = s.dropna()
    return np.interp(_f(t), _f(s.index), s.values.astype(float))


def in_period(t, period):
    t = pd.DatetimeIndex(t)
    return np.asarray((t >= period[0]) & (t < period[1]))


def robust_std(x):
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if len(x) == 0:
        return np.nan
    return 1.4826 * float(np.median(np.abs(x - np.median(x))))


# ---------------------------------------------------------------- Copernicus anomaly

def cmems_anomaly(t, z, lat, lon, gauge, lat0=45.41, lon0=12.45):
    """Sea level anomaly (cm) from the 4 valid cells nearest to the lagoon inlet,
    shifted by the lag that best matches (gauge - astronomical tide) on calibration."""
    la, lo = np.meshgrid(lat, lon, indexing="ij")
    dist = np.hypot((la - lat0) * 111.0, (lo - lon0) * 111.0 * np.cos(np.radians(lat0)))
    valid = np.isfinite(z[0])
    dist = np.where(valid, dist, np.inf)
    flat = np.argsort(dist, axis=None, kind="stable")[:4]
    flat = [k for k in flat if np.isfinite(dist.flat[k])]
    if not flat:
        raise DataError("No valid Copernicus cell near Venice")
    ii, jj = np.unravel_index(flat, dist.shape)
    a = pd.Series(np.nanmean(z[:, ii, jj], axis=1) * 100.0, index=pd.DatetimeIndex(t))
    a = a[~a.index.duplicated()].sort_index()
    cal = in_period(a.index, config.CAL) & np.isfinite(a.values)
    cal_hours = (config.CAL[1] - config.CAL[0]) / pd.Timedelta(hours=1)
    if cal.sum() < 0.5 * cal_hours:
        raise DataError(f"Copernicus covers only {int(cal.sum())} hours of the calibration period")
    a = a - float(a[cal].mean())
    a = a.dropna()
    g = gauge.dropna()
    g = g[in_period(g.index, config.CAL)]
    target = g.values - astro_tide.predict(g.index, zone_hours=1.0)
    best = None
    for lag in range(0, 181, 10):
        shifted = np.interp(_f(g.index), _f(a.index) + lag, a.values)
        ok = np.isfinite(shifted) & np.isfinite(target)
        r = float(np.corrcoef(shifted[ok], target[ok])[0, 1])
        if best is None or r > best[1]:
            best = (lag, r)
    lag, r = best
    out = pd.Series(a.values, index=a.index + pd.Timedelta(minutes=lag), name="surge_cm")
    cells = [(float(lat[i]), float(lon[j])) for i, j in zip(ii, jj)]
    return out, {"cells": cells, "lag_min": int(lag), "corr": round(r, 4)}


# ---------------------------------------------------------------- GNSS levels and expected level

def build(gauge, gnssir, surge=None):
    """gauge: Series (UTC); gnssir: DataFrame from io_data.load_gnssir; surge: Series or None."""
    g = gauge.dropna()
    first = min(g.index[0], gnssir["t_utc"].min())
    last = max(g.index[-1], gnssir["t_utc"].max())
    grid = pd.date_range(first.floor("D") - pd.Timedelta(hours=6),
                         last.floor("D") + pd.Timedelta(days=1, hours=6), freq="10min")
    astro = astro_tide.predict(grid, zone_hours=1.0)
    if surge is not None and len(surge):
        surge_v = interp_series(surge, grid)
    else:
        surge_v = np.zeros(len(grid))
    shape = astro + surge_v
    gf = _f(grid)

    def shape_at(t):
        return np.interp(_f(t), gf, shape)

    d = gnssir.copy().sort_values("t_utc", kind="stable").reset_index(drop=True)
    t = pd.DatetimeIndex(d["t_utc"])
    # RHdot correction (dH/dt in m/h from the expected-level shape)
    dhdt = (shape_at(t + pd.Timedelta(minutes=15)) - shape_at(t - pd.Timedelta(minutes=15))) / 100.0 / 0.5
    d["rh_c"] = d["rh"] + dhdt * d["edotf"]
    d["phys_ok"] = (d["rh"] > RH_MIN) & (d["rh"] < RH_MAX)

    # tide gauge - GNSS lag on calibration
    cal = in_period(t, config.CAL) & d["phys_ok"].values
    if cal.sum() < 10:
        raise DataError(f"Too few GNSS values in the calibration period "
                        f"{config.CAL[0].date()}..{config.CAL[1].date()}: {int(cal.sum())}")
    dc = d[cal]
    tc = pd.DatetimeIndex(dc["t_utc"])
    best = None
    for lag in range(-20, 21):
        res = interp_series(g, tc + pd.Timedelta(minutes=lag)) + 100.0 * dc["rh_c"].values
        r = pd.Series(res, index=dc.index)
        r = r - r.groupby(dc["freq"]).transform("median")
        s = robust_std(r.values)
        if best is None or s < best[1]:
            best = (lag, s)
    lag = best[0]
    res = pd.Series(interp_series(g, tc + pd.Timedelta(minutes=lag)) + 100.0 * dc["rh_c"].values,
                    index=dc.index)
    C = res.groupby(dc["freq"]).median()
    d = d[d["freq"].isin(C.index)].reset_index(drop=True)
    d["level_cm"] = d["freq"].map(C).values - 100.0 * d["rh_c"].values
    d["t_eff"] = d["t_utc"] + pd.Timedelta(minutes=lag)
    d["t_avail"] = d["t_eff"] + pd.to_timedelta(d["delT_min"] / 2.0, unit="min")
    d["t_avail"] = d["t_avail"].dt.round("s")

    # causal outlier filter, in order of t_eff
    d = d.sort_values("t_eff", kind="stable").reset_index(drop=True)
    te = _f(d["t_eff"])
    resid = d["level_cm"].values - np.interp(te, gf, shape)
    phys = d["phys_ok"].values
    accepted = np.zeros(len(d), dtype=bool)
    acc_t, acc_r = [], []
    for i in range(len(d)):
        if not phys[i]:
            continue
        recent_t = acc_t[-40:]
        recent_r = acc_r[-40:]
        prev = [r for tt, r in zip(recent_t, recent_r) if tt >= te[i] - ANCHOR_H * 60.0]
        if len(prev) >= 3 and abs(resid[i] - np.median(prev)) > GATE_CM:
            continue
        accepted[i] = True
        acc_t.append(te[i])
        acc_r.append(resid[i])
    d["accepted"] = accepted

    # expected level
    gcal = g[in_period(g.index, config.CAL)]
    diff = gcal.values - np.interp(_f(gcal.index), gf, shape)
    z0 = float(np.median(diff))
    sigma_model = float(np.std(diff - z0, ddof=1))
    model = pd.DataFrame({"t_utc": grid, "astro_cm": astro, "surge_cm": surge_v,
                          "expected_cm": astro + surge_v + z0})
    gnss = d[["t_utc", "t_eff", "t_avail", "level_cm", "rh", "rh_c", "freq", "constellation", "sat",
              "amp", "pk2noise", "delT_min", "azim", "phys_ok", "accepted"]].copy()
    info = {
        "lag_min": int(lag),
        "lag_robust_std_cm": round(float(best[1]), 3),
        "C_f_cm": {str(int(k)): round(float(v), 2) for k, v in C.items()},
        "z0_cm": round(z0, 2),
        "sigma_model_cm": round(sigma_model, 3),
        "n_gnss": int(len(d)),
        "n_accepted": int(accepted.sum()),
        "copernicus": surge is not None and len(surge) > 0,
    }
    return gnss, model, info


def lag_by_week(gnss, gauge):
    """Best gauge-GNSS lag (min) for each week with >= 30 accepted values (clock check)."""
    g = gauge.dropna()
    a = gnss[gnss["accepted"]].copy()
    if a.empty:
        return [], False
    start = pd.Timestamp(a["t_eff"].min()).floor("D")
    a["week"] = ((a["t_eff"] - start) // pd.Timedelta(days=7)).astype(int)
    out = []
    for wk, w in a.groupby("week"):
        if len(w) < 30:
            continue
        te = pd.DatetimeIndex(w["t_eff"])
        best = None
        for lag in range(-90, 91, 10):
            r = pd.Series(interp_series(g, te + pd.Timedelta(minutes=lag)) - w["level_cm"].values,
                          index=w.index)
            r = r - r.groupby(w["freq"]).transform("median")
            s = robust_std(r.values)
            if best is None or s < best[1]:
                best = (lag, s)
        out.append({"week": int(wk), "start": str((start + pd.Timedelta(days=7 * int(wk))).date()),
                    "n": int(len(w)), "lag_min": int(best[0])})
    lags = [o["lag_min"] for o in out]
    warn = bool(lags) and (max(lags) - min(lags) >= 40)
    return out, warn
