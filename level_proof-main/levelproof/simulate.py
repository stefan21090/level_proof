"""Cases where the gauge readings become wrong, simulated on the gauge data only.

The engine never receives the name of the case: it only sees the numbers.
"""
import numpy as np
import pandas as pd

CASES = {
    "none": "Real data (no change)",
    "drift": "Slow drift (readings slowly go down)",
    "jump": "Sudden jump (+25 cm)",
    "frozen": "Frozen reading while the water rises",
    "low": "Readings 35 cm too low",
}


def apply(gauge, case, t0, duration_h=6, drift_cm_per_h=-6, jump_cm=25, low_cm=-35):
    """Return a changed copy of the gauge series; only [t0, t0 + duration) changes.

    case "offset" (used by the calibration) adds jump_cm.
    """
    if case == "none":
        return gauge.astype(float).copy()
    v = np.array(gauge.values, dtype=float)          # a new array: the input is never changed
    t0 = pd.Timestamp(t0)
    t1 = t0 + pd.Timedelta(hours=duration_h)
    idx = gauge.index
    m = np.asarray((idx >= t0) & (idx < t1))
    if case == "drift":
        hours = np.asarray((idx[m] - t0) / pd.Timedelta(hours=1), dtype=float)
        v[m] = v[m] + drift_cm_per_h * hours
    elif case in ("jump", "offset"):
        v[m] = v[m] + jump_cm
    elif case == "low":
        v[m] = v[m] + low_cm
    elif case == "frozen":
        before = gauge.loc[:t0].dropna()
        if len(before):
            v[m] = float(before.iloc[-1])
    else:
        raise ValueError(f"unknown case: {case}")
    return pd.Series(np.round(v, 0), index=idx, name=gauge.name)
