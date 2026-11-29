"""The engine: it works one value at a time and only uses what it has already received.

It never receives the name of a simulated case: it only sees the numbers.
"""
import math
from dataclasses import asdict, dataclass, fields

import numpy as np
import pandas as pd

from . import config

_NS_MIN = 60e9
CONST_ORDER = ["GPS", "GLONASS", "Galileo", "BeiDou", "other"]


@dataclass
class Params:
    # comparison window
    window_min: float = 120
    last_k: int = 4
    min_n_cmp: int = 3
    band_cm: float = 18
    persist: int = 2
    clear_steps: int = 3
    # checks on the tide gauge
    frozen_hard: int = 12
    frozen_soft: int = 4
    frozen_model_cm: float = 10
    jump_cm: float = 15
    jump_memory_h: float = 3
    # GNSS state
    gnss_ok_age_min: float = 60
    gnss_max_age_min: float = 120
    good_min_n: int = 3
    good_min_const: int = 2
    good_max_spread_cm: float = 12
    # operational value
    model_margin_cm: float = 10
    anchor_h: float = 3
    sigma_ret_cm: float = 5
    sigma_est_cm: float = 5.5
    sigma_age_cm_per_h: float = 6
    sigma_model_cm: float = 15

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


def minutes(t):
    """Datetimes -> float minutes since 1970 (fast arithmetic)."""
    return pd.DatetimeIndex(t).as_unit("ns").asi8.astype(float) / _NS_MIN


def to_time(m):
    return pd.Timestamp(int(round(m * _NS_MIN)))


def hhmm_local(m):
    return config.to_local(to_time(m)).strftime("%H:%M")


# ---------------------------------------------------------------- one value per satellite pass

def pass_arrays(te, ta, v, sat, c):
    """Group accepted values (numpy arrays, times in minutes) by satellite pass.

    A new pass starts when the satellite changes or when more than 30 min pass since
    the previous value. Returns a dict of arrays sorted by t_avail.
    """
    te, ta, v = np.asarray(te, float), np.asarray(ta, float), np.asarray(v, float)
    sat, c = np.asarray(sat), np.asarray(c)
    if len(te) == 0:
        e = np.array([], dtype=float)
        return {"te": e, "ta": e, "v": e, "sat": np.array([], dtype=sat.dtype),
                "c": np.array([], dtype=object), "n": np.array([], dtype=int)}
    o = np.lexsort((te, sat))                      # by satellite, then by t_eff (stable)
    te, ta, v, sat, c = te[o], ta[o], v[o], sat[o], c[o]
    new = np.ones(len(te), dtype=bool)
    new[1:] = (sat[1:] != sat[:-1]) | (np.diff(te) > 30.0)
    starts = np.flatnonzero(new)
    ends = np.append(starts[1:], len(te))
    n = ends - starts
    out_te = np.add.reduceat(te, starts) / n
    out_ta = np.maximum.reduceat(ta, starts)
    out_v = np.array([v[a] if b - a == 1 else float(np.median(v[a:b])) for a, b in zip(starts, ends)])
    k = np.argsort(out_ta, kind="stable")
    return {"te": out_te[k], "ta": out_ta[k], "v": out_v[k], "sat": sat[starts][k],
            "c": c[starts][k], "n": n[k]}


def per_pass(gnss):
    """Accepted values grouped by satellite pass: one pass = one value (median of its frequencies).

    The frequencies of one satellite see the same water surface, so they are not
    independent checks.
    """
    a = gnss[gnss["accepted"].astype(bool)]
    d = pass_arrays(minutes(a["t_eff"]), minutes(a["t_avail"]), a["level_cm"].values,
                    a["sat"].values, a["constellation"].values)
    out = pd.DataFrame({
        "t_eff": pd.to_datetime(np.round(d["te"] * _NS_MIN).astype("int64")).round("s"),
        "t_avail": pd.to_datetime(np.round(d["ta"] * _NS_MIN).astype("int64")).round("s"),
        "level_cm": d["v"], "constellation": d["c"], "sat": d["sat"], "n_freq": d["n"],
    })
    return out


# ---------------------------------------------------------------- the monitor

class Monitor:
    """Receives one gauge value every 10 min (step) and GNSS passes when they are ready (add_passes)."""

    def __init__(self, p, exp_t, exp_v):
        self.p = p
        self._et = np.asarray(exp_t, dtype=float)      # expected level grid (minutes, cm)
        self._ev = np.asarray(exp_v, dtype=float)
        # gauge state
        self.h_t, self.h_v = [], []
        self.prev = None
        self.run_len = 0
        self.run_min = self.run_max = 0.0
        self.last_jump = None
        # GNSS received
        self.p_te, self.p_ta, self.p_v, self.p_e, self.p_c = [], [], [], [], []
        self.reset_alarm()

    def reset_alarm(self):
        self.alert = False
        self.dis_n = 0
        self.agr_n = 0
        self.held = None
        self.episode = None

    def expected_at(self, m):
        return float(np.interp(m, self._et, self._ev))

    def add_passes(self, te, ta, v, e, c):
        self.p_te.extend(te)
        self.p_ta.extend(ta)
        self.p_v.extend(v)
        self.p_e.extend(e)
        self.p_c.extend(c)

    def step(self, t, gauge):
        """t: minutes since 1970 (UTC); gauge: the reading shown by the gauge (cm)."""
        p = self.p
        exp_now = self.expected_at(t)
        # 1. tide gauge
        if self.prev is not None and gauge == self.prev:
            self.run_len += 1
            self.run_min = min(self.run_min, exp_now)
            self.run_max = max(self.run_max, exp_now)
        else:
            self.run_len = 1
            self.run_min = self.run_max = exp_now
        if self.prev is not None and abs(gauge - self.prev) >= p.jump_cm:
            self.last_jump = t
        self.prev = gauge
        self.h_t.append(t)
        self.h_v.append(gauge)
        if len(self.h_t) > 400:
            del self.h_t[:200]
            del self.h_v[:200]
        moved = self.run_max - self.run_min
        frozen = self.run_len >= p.frozen_hard or (self.run_len >= p.frozen_soft and moved >= p.frozen_model_cm)
        jump_recent = self.last_jump is not None and t - self.last_jump <= p.jump_memory_h * 60.0

        # 2. GNSS received
        nrec = len(self.p_ta)
        age = (t - self.p_ta[-1]) if nrec else None
        lo = max(0, nrec - 60)
        win = [i for i in range(lo, nrec) if self.p_te[i] >= t - p.window_min]
        if len(win) > p.last_k:
            win = sorted(win, key=lambda i: self.p_te[i])[-p.last_k:]
        n = len(win)
        consts = {self.p_c[i] for i in win}
        if n:
            devs = [self.p_v[i] - self.p_e[i] for i in win]
            spread = max(devs) - min(devs)
        else:
            spread = math.nan
        if nrec and n >= 1 and age <= p.gnss_ok_age_min:
            status = "ok"
        elif nrec and age <= p.gnss_max_age_min:
            status = "weak"
        else:
            status = "missing"
        gnss_good = (status == "ok" and n >= p.good_min_n and len(consts) >= p.good_min_const
                     and spread <= p.good_max_spread_cm)

        # 3. comparison
        D = None
        if n >= p.min_n_cmp and status != "missing":
            ht, hv = self.h_t[-72:], self.h_v[-72:]
            gi = np.interp([self.p_te[i] for i in win], ht, hv)
            D = float(np.median(gi - np.array([self.p_v[i] for i in win])))
        disagree = D is not None and abs(D) > p.band_cm
        if D is None:
            self.dis_n = self.agr_n = 0
        elif disagree:
            self.dis_n += 1
            self.agr_n = 0
        else:
            self.agr_n += 1
            self.dis_n = 0

        # 4. GNSS-based level for "now"
        anc = [i for i in range(lo, nrec) if self.p_te[i] >= t - p.anchor_h * 60.0]
        if anc:
            anchor = float(np.median([self.p_v[i] - self.p_e[i] for i in anc]))
            gnss_est = exp_now + anchor
            sigma = math.hypot(max(p.sigma_est_cm, 1.25 * p.sigma_ret_cm / math.sqrt(len(anc))),
                               p.sigma_age_cm_per_h * age / 60.0)
        else:
            gnss_est = sigma = math.nan

        # 5. alarm
        trigger = frozen or self.dis_n >= p.persist or (jump_recent and disagree)
        if trigger:
            self.alert = True
        elif self.alert and self.agr_n >= p.clear_steps and not frozen:
            self.reset_alarm()

        # 6. decision
        if not self.alert:
            if status == "missing":
                decision = "unverified"
                reason = (f"No GNSS measurement in the last {age:.0f} min: the gauge cannot be cross-checked."
                          if nrec else "No GNSS measurement yet.")
            elif D is None:
                decision = "unverified"
                reason = "Too few recent satellite passes to cross-check the gauge."
            else:
                decision, reason = "agree", ""
        elif not trigger:
            decision, reason = self.held
        else:
            vote = None
            if not math.isnan(gnss_est):
                dg, dn = abs(gauge - exp_now), abs(gnss_est - exp_now)
                if min(dg, dn) <= 2 * p.sigma_model_cm:
                    if dn < dg - p.model_margin_cm:
                        vote = "gnss"
                    elif dg < dn - p.model_margin_cm:
                        vote = "gauge"
            names = "/".join(c for c in CONST_ORDER if c in consts)
            if frozen:
                decision = "gauge_bad"
                reason = (f"Gauge reading unchanged for {self.run_len * 10} min while the expected "
                          f"level moved {moved:.0f} cm.")
            elif gnss_good and D is not None and (jump_recent or vote != "gauge"):
                decision = "gauge_bad"
                reason = (f"{n} satellite passes ({names}) agree with each other but differ from "
                          f"the gauge by {D:+.0f} cm.")
                if jump_recent:
                    reason = "A sudden jump in the gauge readings and " + reason
            elif jump_recent and status != "missing" and disagree:
                decision = "gauge_bad"
                reason = f"Sudden jump in the gauge readings; GNSS differs by {D:+.0f} cm."
            elif vote == "gauge" and n >= p.good_min_n and spread > p.good_max_spread_cm:
                decision = "gnss_bad"
                reason = (f"GNSS measurements are scattered ({spread:.0f} cm) and further from the "
                          "expected level than the gauge.")
            elif self.episode is not None and disagree:
                decision = "gauge_bad"
                reason = f"Gauge still differs from GNSS by {D:+.0f} cm (judged not reliable at {self.episode})."
            else:
                decision = "uncertain"
                reason = (f"Gauge and GNSS differ by {D:+.0f} cm and the checks cannot tell which is wrong."
                          if D is not None else "Sources disagree and the checks cannot tell which is wrong.")
            reason = reason[0].upper() + reason[1:]
            self.held = (decision, reason)
            if decision == "gauge_bad" and self.episode is None:
                self.episode = hhmm_local(t)

        # 7. operational value
        if decision == "gauge_bad":
            if age is not None and age <= p.gnss_ok_age_min and not math.isnan(gnss_est):
                op, op_s, src = gnss_est, sigma, "GNSS (VEN1)"
            elif age is not None and age <= p.anchor_h * 60.0 and not math.isnan(gnss_est):
                op, op_s, src = gnss_est, sigma, f"expected level + last GNSS ({hhmm_local(self.p_ta[-1])})"
            else:
                op, op_s, src = exp_now, 2 * p.sigma_model_cm, "expected level only"
        elif decision == "uncertain":
            other = gnss_est if not math.isnan(gnss_est) else (gauge - D if D is not None else gauge)
            a, b = min(gauge, other), max(gauge, other)
            op, op_s, src = (a + b) / 2, (b - a) / 2, "range gauge-GNSS"
        else:
            op, op_s, src = gauge, math.nan, "gauge"

        return {
            "t": t, "gauge_cm": gauge, "expected_cm": exp_now,
            "gnss_est_cm": gnss_est, "gnss_sigma_cm": sigma, "gnss_n": n, "gnss_const": len(consts),
            "gnss_age_min": age if age is not None else math.nan, "gnss_status": status,
            "gnss_spread_cm": spread, "diff_cm": D if D is not None else math.nan,
            "frozen": frozen, "jump_recent": jump_recent, "alert": self.alert,
            "decision": decision, "reason": reason, "op_cm": op, "op_sigma_cm": op_s, "op_source": src,
        }


# ---------------------------------------------------------------- a whole replay

ROW_COLUMNS = ["t_utc", "gauge_cm", "expected_cm", "gnss_est_cm", "gnss_sigma_cm", "gnss_n", "gnss_const",
               "gnss_age_min", "gnss_status", "gnss_spread_cm", "diff_cm", "frozen", "jump_recent", "alert",
               "decision", "reason", "op_cm", "op_sigma_cm", "op_source"]


def _expected_arrays(expected):
    if isinstance(expected, tuple):
        return expected
    if isinstance(expected, pd.DataFrame):
        expected = pd.Series(expected["expected_cm"].values, index=pd.to_datetime(expected["t_utc"]))
    e = expected.dropna()
    return minutes(e.index), e.values.astype(float)


def gnss_arrays(gnss):
    """Accepted GNSS values as arrays (minutes), sorted by t_avail."""
    a = gnss[gnss["accepted"].astype(bool)]
    d = {"te": minutes(a["t_eff"]), "ta": minutes(a["t_avail"]), "v": a["level_cm"].values.astype(float),
         "sat": a["sat"].values, "c": a["constellation"].values.astype(object)}
    o = np.argsort(d["ta"], kind="stable")
    return {k: v[o] for k, v in d.items()}


def run(gauge, gnss, expected, p, t_start, t_end):
    """Replay from t_start (included) to t_end (excluded); one row per gauge value.

    gnss: the GNSS values (DataFrame, or arrays from gnss_arrays); they are grouped
    by satellite pass first (per_pass).
    """
    if isinstance(gnss, dict):
        d = gnss
    else:
        d = gnss_arrays(gnss)
    ps = pass_arrays(d["te"], d["ta"], d["v"], d["sat"], d["c"])
    et, ev = _expected_arrays(expected)
    g = gauge.dropna()
    gt, gv = minutes(g.index), g.values.astype(float)
    ts, te = minutes([pd.Timestamp(t_start)])[0], minutes([pd.Timestamp(t_end)])[0]
    i0, i1 = np.searchsorted(gt, ts, side="left"), np.searchsorted(gt, te, side="left")
    pa, pe, pv, pc = ps["ta"], ps["te"], ps["v"], ps["c"]
    px = np.interp(pe, et, ev)
    m = Monitor(p, et, ev)
    j = 0

    def deliver(t):
        nonlocal j
        k = np.searchsorted(pa, t, side="right")
        if k > j:
            m.add_passes(pe[j:k].tolist(), pa[j:k].tolist(), pv[j:k].tolist(), px[j:k].tolist(), list(pc[j:k]))
            j = k

    for k in range(max(0, i0 - (p.frozen_hard + 2)), i0):      # warm-up of the gauge checks
        deliver(gt[k])
        m.step(gt[k], gv[k])
    m.reset_alarm()
    rows = []
    for k in range(i0, i1):
        deliver(gt[k])
        rows.append(m.step(gt[k], gv[k]))
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=ROW_COLUMNS)
    df.insert(0, "t_utc", pd.to_datetime(np.round(df.pop("t").values * _NS_MIN).astype("int64")))
    return df[ROW_COLUMNS]


def event_log(rows):
    """One row each time the decision or the source of the operational value changes."""
    if rows.empty:
        return rows
    key = rows["decision"].astype(str) + "|" + rows["op_source"].astype(str)
    change = key.ne(key.shift())
    return rows[change].reset_index(drop=True)
