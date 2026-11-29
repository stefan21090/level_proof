"""Fixed settings of the prototype: paths, station, gnssir options, periods, Italian time."""
import os
from datetime import datetime

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- paths
DATI = os.environ.get("LEVELPROOF_DATI", "/cassini/dati")
PRODOTTI = os.path.join(DATI, "prodotti")
REFL_CODE = os.environ.get("REFL_CODE", os.path.join(DATI, "refl_code"))

# ---------------------------------------------------------------- station
STATION = "ven1"
# ellipsoidal height from the PSMSL GNSS-IR metadata
LAT, LON, HEIGHT_M = 45.430572, 12.354080, 60.4
# orthometric height: given so that gnssir_input does not download the EGM96 geoid
HORTHO_M = 16.76
YEAR = 2019

# frequencies: GPS L1, L2C, L5, GLONASS L1, L2, Galileo E5a, E5b
# (Galileo E1 = 201 and E5 AltBOC = 208 are excluded)
GNSSIR = {
    "e1": 5, "e2": 20,
    "h1": 14, "h2": 20,
    "az1": 150, "az2": 240,
    "freqs": [1, 20, 5, 101, 102, 205, 207],
    "extension": "sel",
}

# ---------------------------------------------------------------- tide gauge and periods
# the ISPRA clock is local standard time (UTC+1) all year
GAUGE_UTC_OFFSET_H = 1.0


def _period(text):
    a, b = [s.strip() for s in text.split(",")]
    return pd.Timestamp(a), pd.Timestamp(b)


# periods are in UTC; the end is excluded
CAL = _period(os.environ.get("LEVELPROOF_CAL", "2019-10-01,2019-11-01"))
VAL = _period(os.environ.get("LEVELPROOF_VAL", "2019-11-01,2020-01-01"))
WARMUP_H = 6


# ---------------------------------------------------------------- Italian local time
# written by hand (no time-zone database): CEST (+2 h) from the last Sunday of
# March 01:00 UTC to the last Sunday of October 01:00 UTC, otherwise CET (+1 h)

def _last_sunday_0100(year, month):
    d = pd.Timestamp(year=int(year), month=month, day=31)   # March and October have 31 days
    d = d - pd.Timedelta(days=(d.weekday() + 1) % 7)
    return d + pd.Timedelta(hours=1)


def _as_index(t):
    """Return (DatetimeIndex, kind) so that results can be given back in the same form."""
    if isinstance(t, pd.Series):
        return pd.DatetimeIndex(t.values), ("series", t)
    if isinstance(t, pd.DatetimeIndex):
        return t, ("index", None)
    if isinstance(t, (pd.Timestamp, np.datetime64, datetime, str)):
        return pd.DatetimeIndex([pd.Timestamp(t)]), ("scalar", None)
    return pd.DatetimeIndex(np.asarray(t)), ("array", None)


def _back(idx, kind):
    k, ref = kind
    if k == "scalar":
        return idx[0]
    if k == "series":
        return pd.Series(idx, index=ref.index, name=ref.name)
    if k == "array":
        return idx.values
    return idx


def _offsets(idx):
    """UTC offset in hours (1 or 2) for each UTC instant of a DatetimeIndex."""
    out = np.ones(len(idx))
    valid = ~idx.isna()
    years = np.where(valid, idx.year, 0)
    for y in np.unique(years[valid]):
        start, end = _last_sunday_0100(y, 3), _last_sunday_0100(y, 10)
        m = (years == y) & (idx >= start) & (idx < end)
        out[np.asarray(m)] = 2.0
    return out


def utc_offset_hours(t):
    idx, kind = _as_index(t)
    off = _offsets(idx)
    if kind[0] == "scalar":
        return float(off[0])
    if kind[0] == "series":
        return pd.Series(off, index=kind[1].index)
    return off


def to_local(t):
    """UTC -> Italian local time (one instant or many)."""
    idx, kind = _as_index(t)
    loc = idx + pd.to_timedelta(_offsets(idx), unit="h")
    return _back(loc, kind)


def from_local(t):
    """Italian local time -> UTC: try +2 h first, then +1 h, keep the first that is coherent."""
    idx, kind = _as_index(t)
    u2 = idx - pd.Timedelta(hours=2)
    ok2 = _offsets(u2) == 2.0
    u1 = idx - pd.Timedelta(hours=1)
    utc = pd.DatetimeIndex(np.where(ok2, u2.values, u1.values))
    return _back(utc, kind)


def zone_name(t):
    """'CEST' or 'CET' for a UTC instant."""
    return "CEST" if utc_offset_hours(pd.Timestamp(t)) == 2.0 else "CET"
