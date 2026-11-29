"""Astronomical tide at Punta della Salute from published harmonic constants.

Constants: Comune di Venezia (CPSM), ISPRA, CNR-ISMAR, "Previsioni delle altezze di
marea astronomica 2020" (observations 2004-2018). Phases refer to CET (UTC+1).
"""
import numpy as np
import pandas as pd

# name: (amplitude cm, phase deg, Doodson numbers for tau, s, h, p, extra phase deg)
# S1 is left out: it is a "radiational" term with an unclear phase convention.
CONSTANTS = {
    "M2": (23.6, 310, (2, 0, 0, 0), 0),
    "S2": (13.7, 319, (2, 2, -2, 0), 0),
    "N2": (3.8, 309, (2, -1, 0, 1), 0),
    "K2": (4.1, 313, (2, 2, 0, 0), 0),
    "K1": (17.3, 87, (1, 1, 0, 0), -90),
    "O1": (5.2, 78, (1, -1, 0, 0), 90),
    "P1": (5.5, 85, (1, 1, -2, 0), 90),
}

_J2000 = np.datetime64("2000-01-01T12:00:00", "ns")


def _nodal(name, n):
    """Schureman nodal factors f and u (deg); n = N in radians."""
    c1, c2, c3 = np.cos(n), np.cos(2 * n), np.cos(3 * n)
    s1, s2, s3 = np.sin(n), np.sin(2 * n), np.sin(3 * n)
    if name in ("M2", "N2"):
        return 1.0004 - 0.0373 * c1 + 0.0002 * c2, -2.14 * s1
    if name == "K2":
        return (1.0241 + 0.2863 * c1 + 0.0083 * c2 - 0.0015 * c3,
                -17.74 * s1 + 0.68 * s2 - 0.04 * s3)
    if name == "K1":
        return (1.0060 + 0.1150 * c1 - 0.0088 * c2 + 0.0006 * c3,
                -8.86 * s1 + 0.68 * s2 - 0.07 * s3)
    if name == "O1":
        return (1.0089 + 0.1871 * c1 - 0.0147 * c2 + 0.0014 * c3,
                10.80 * s1 - 1.34 * s2 + 0.19 * s3)
    return np.ones_like(n), np.zeros_like(n)   # S2, P1


def predict(t_utc, zone_hours=1.0, z0=0.0):
    """Astronomical tide in cm (one instant or many UTC instants)."""
    scalar = np.ndim(t_utc) == 0 and not isinstance(t_utc, (pd.Series, pd.Index))
    t = np.atleast_1d(np.asarray(pd.to_datetime(t_utc if not scalar else [t_utc]), dtype="datetime64[ns]"))
    t = t + np.timedelta64(int(round(zone_hours * 3600)), "s")
    hours = (t - _J2000) / np.timedelta64(1, "h")
    T = hours / (24 * 36525.0)
    s = 218.3164477 + 481267.88123421 * T
    h = 280.4664567 + 36000.7697490 * T
    p = 83.3532465 + 4069.0137287 * T
    N = 125.0445479 - 1934.1362891 * T
    n = np.radians(N)
    ut = np.mod(hours + 12.0, 24.0)
    tau = 15.0 * ut + 180.0 + h - s
    level = np.full(hours.shape, float(z0))
    for name, (amp, phase, (d1, d2, d3, d4), extra) in CONSTANTS.items():
        f, u = _nodal(name, n)
        V = d1 * tau + d2 * s + d3 * h + d4 * p + extra
        level = level + f * amp * np.cos(np.radians(V + u - phase))
    if scalar:
        return float(level[0])
    return level
