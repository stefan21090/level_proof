"""LevelProof dashboard (Streamlit). Reads only the files in dati/prodotti.

  streamlit run app.py      (inside the Docker box, see README.md)
"""
import html
import json
import os
import sys
import time
from datetime import time as dtime

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from levelproof import config, demo, engine, simulate  # noqa: E402

DATA = os.environ.get("LEVELPROOF_DATA", config.PRODOTTI)
FAST = os.environ.get("LEVELPROOF_FAST") == "1"
FILES = ["gauge_true.csv", "gnss.csv", "model.csv", "prep.json", "params.json", "metrics.json"]
H = pd.Timedelta(hours=1)
DEMO_DAY = demo.DEMO_DAY

C = {"bg": "#1a1a19", "panel": "#242423", "line": "#3a3a38", "grid": "#2c2c2a", "text": "#f0efec",
     "text2": "#c3c2b7", "gauge": "#3987e5", "gnss": "#d95926", "expected": "#199e70", "op": "#f0efec",
     "good": "#0ca30c", "warn": "#fab219", "bad": "#d03b3b"}

LABELS = {
    "agree": ("✓ Sources agree", C["good"]),
    "unverified": ("– Gauge not verified (too little GNSS data)", C["warn"]),
    "gauge_bad": ("⚠ Gauge readings not reliable", C["bad"]),
    "gnss_bad": ("⚠ GNSS measurements not reliable", C["warn"]),
    "uncertain": ("? Source uncertain", C["warn"]),
}
AGREE_REASON = "Gauge and GNSS agree within the tolerance band."

st.set_page_config(page_title="LevelProof - prototype", layout="wide")
st.markdown(f"""
<style>
.block-container {{padding-top: 1.2rem; padding-bottom: 1rem; max-width: 1500px;}}
.lp-title {{font-size: 1.6rem; font-weight: 700; margin: 0;}}
.lp-card {{border: 1px solid {C['line']}; border-radius: 6px; padding: 14px 16px; background: {C['panel']};}}
.lp-box {{min-height: 132px;}}
.lp-status {{border-left: 4px solid; padding-left: 10px; font-size: 1.15rem; font-weight: 700; margin: 6px 0 10px 0;}}
.lp-big {{font-size: 2.1rem; font-weight: 700; line-height: 1.1;}}
.lp-small {{color: {C['text2']}; font-size: 0.88rem;}}
.lp-caption {{border: 1px solid {C['line']}; border-radius: 6px; padding: 10px 14px; font-size: 1.05rem;}}
.lp-legend div {{display: flex; align-items: center; margin: 2px 0;}}
.lp-dash {{display: inline-block; width: 12px; height: 3px; margin-right: 6px; flex: none;}}
</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------- data

@st.cache_resource
def load_data(folder):
    missing = [f for f in FILES if not os.path.exists(os.path.join(folder, f))]
    if missing:
        return {"error": f"Missing files in {folder}: {', '.join(missing)}. Run pipeline/prepara.py first."}
    try:
        g = pd.read_csv(os.path.join(folder, "gauge_true.csv"), parse_dates=["t_utc"])
        gnss = pd.read_csv(os.path.join(folder, "gnss.csv"), parse_dates=["t_utc", "t_eff", "t_avail"])
        model = pd.read_csv(os.path.join(folder, "model.csv"), parse_dates=["t_utc"])
        js = {}
        for name in ("prep", "params", "metrics"):
            with open(os.path.join(folder, name + ".json")) as fh:
                js[name] = json.load(fh)
    except Exception as e:  # any problem with the files is shown in one sentence
        return {"error": f"Could not read the data files in {folder} ({type(e).__name__}: {e}). "
                         "Run pipeline/prepara.py again."}
    if g.empty or gnss.empty or model.empty:
        return {"error": "The data files are empty. Run pipeline/prepara.py again."}
    gauge = pd.Series(g["level_cm"].values.astype(float), index=pd.DatetimeIndex(g["t_utc"]), name="level_cm")
    gauge = gauge.dropna()
    passes = engine.per_pass(gnss)
    return {"gauge": gauge, "gnss": gnss, "arrays": engine.gnss_arrays(gnss), "model": model,
            "exp": engine._expected_arrays(model), "passes": passes,
            "prep": js["prep"], "params": js["params"], "metrics": js["metrics"]}


D = load_data(DATA)
if "error" in D:
    st.error(D["error"])
    st.stop()

P = engine.Params.from_dict(D["params"])
GAUGE = D["gauge"]
FIRST, LAST = GAUGE.index[0], GAUGE.index[-1]
COPERNICUS = bool(D["prep"].get("copernicus"))
EXP_NAME = "Expected level (tide + Copernicus)" if COPERNICUS else "Expected level (tide only)"
EXP_SHORT = "Expected (tide + Copernicus)" if COPERNICUS else "Expected (tide only)"
DAY_MIN = config.to_local(FIRST + 6 * H).date()
DAY_MAX = (config.to_local(LAST) - pd.Timedelta(days=1)).date()


def months_text():
    a, b = config.to_local(FIRST + 6 * H), config.to_local(LAST)
    if (a.year, a.month) == (b.year, b.month):
        return f"{a:%B %Y}"
    if a.year == b.year:
        return f"{a:%B}–{b:%B %Y}"
    return f"{a:%B %Y}–{b:%B %Y}"


MONTHS = months_text()


def fmt_day(d):
    return f"{d.day} {d:%b}"


def local(t):
    return config.to_local(pd.Timestamp(t))


def num(x, fmt="{:.0f}"):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return ""
    return fmt.format(x)


# ---------------------------------------------------------------- scenario (cached)

def view_bounds(day):
    return demo.view_bounds(day, FIRST, LAST)


@st.cache_data(show_spinner=False, max_entries=64)
def scenario(case, start_hhmm, day):
    return demo.scenario(GAUGE, D["arrays"], D["exp"], P, case, day, start_hhmm)


def expected_in(a, b):
    m = D["model"]
    m = m[(m["t_utc"] >= a) & (m["t_utc"] <= b)]
    return m


# ---------------------------------------------------------------- drawing

def band_polygons(x, lo, hi, mask):
    """One closed polygon per run of True in mask, separated by None (for fill='toself')."""
    xs, ys = [], []
    x = list(pd.DatetimeIndex(x))
    i, n = 0, len(mask)
    while i < n:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < n and mask[j]:
            j += 1
        seg = range(i, j)
        xs += [x[k] for k in seg] + [x[k] for k in reversed(seg)] + [None]
        ys += [float(lo[k]) for k in seg] + [float(hi[k]) for k in reversed(seg)] + [None]
        i = j
    return xs, ys


def figure(sc, case, now):
    rows, a, b = sc["rows"], sc["a"], sc["b"]
    r = rows[rows["t_utc"] <= now]
    x = config.to_local(r["t_utc"])
    zone = config.zone_name(a)
    fig = go.Figure()
    ex = expected_in(a, b)
    vals = [ex["expected_cm"].values, rows["gauge_cm"].values, rows["gnss_est_cm"].values]

    def ht(name):
        return "%{y:.0f} cm · " + name + "<extra></extra>"

    fig.add_trace(go.Scatter(x=config.to_local(ex["t_utc"]), y=ex["expected_cm"], name=EXP_NAME, mode="lines",
                             line=dict(color=C["expected"], dash="dash", width=1.6), hovertemplate=ht("expected")))
    ok = (r["gnss_status"] == "ok").values & r["gnss_est_cm"].notna().values
    bx, by = band_polygons(x, r["gnss_est_cm"].values - P.band_cm, r["gnss_est_cm"].values + P.band_cm, ok)
    fig.add_trace(go.Scatter(x=bx, y=by, mode="lines", line=dict(width=0), fill="toself",
                             fillcolor="rgba(217,89,38,0.16)", name=f"Tolerance band (±{P.band_cm:.0f} cm)",
                             hoverinfo="skip", showlegend=True))
    fig.add_trace(go.Scatter(x=x, y=r["gnss_est_cm"], name="GNSS level (VEN1)", mode="lines",
                             line=dict(color=C["gnss"], width=1.6), hovertemplate=ht("GNSS")))
    ps = D["passes"]
    ps = ps[(ps["t_avail"] <= now) & (ps["t_eff"] >= a) & (ps["t_eff"] <= b)]
    fig.add_trace(go.Scatter(
        x=config.to_local(ps["t_eff"]), y=ps["level_cm"], name="GNSS measurements", mode="markers",
        marker=dict(color=C["gnss"], size=8, line=dict(color=C["bg"], width=1.5)),
        customdata=np.c_[ps["constellation"].values, ps["sat"].values, ps["n_freq"].values],
        hovertemplate="%{y:.0f} cm · GNSS value (%{customdata[0]} sat %{customdata[1]}, "
                      "%{customdata[2]} freq.)<extra></extra>"))
    if case != "none":
        real = GAUGE[(GAUGE.index >= a) & (GAUGE.index <= now)]
        vals.append(GAUGE[(GAUGE.index >= a) & (GAUGE.index <= b)].values)
        fig.add_trace(go.Scatter(x=config.to_local(real.index), y=real.values,
                                 name="Real gauge readings (not seen by the engine)", mode="lines",
                                 line=dict(color="#8d8c86", dash="dot", width=1.6), hovertemplate=ht("real gauge")))
    fig.add_trace(go.Scatter(x=x, y=r["gauge_cm"], name="Tide gauge (as displayed)", mode="lines",
                             line=dict(color=C["gauge"], width=2), hovertemplate=ht("gauge")))
    sw = (r["op_source"] != "gauge").values
    if sw.any():
        opv = np.where(sw, r["op_cm"], np.nan)
        ops = np.where(sw, r["op_sigma_cm"], np.nan)
        ux, uy = band_polygons(x, opv - ops, opv + ops, sw & np.isfinite(ops))
        fig.add_trace(go.Scatter(x=ux, y=uy, mode="lines", line=dict(width=0), fill="toself",
                                 fillcolor="rgba(240,239,236,0.12)", name="Operational uncertainty",
                                 hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=x, y=opv, name="Operational level", mode="lines",
                                 line=dict(color=C["op"], width=2.5), hovertemplate=ht("operational")))
        vals += [opv - ops, opv + ops]
    allv = np.concatenate([np.asarray(v, float) for v in vals if len(v)])
    allv = allv[np.isfinite(allv)]
    ymin = float(allv.min()) - 25 if len(allv) else -50
    ymax = max(float(allv.max()) + 25 if len(allv) else 135, 135)
    fig.add_hline(y=110, line=dict(color=C["text2"], dash="dot", width=1),
                  annotation_text="110 cm · MOSE threshold (if this happened today)",
                  annotation_position="bottom right", annotation_font=dict(color=C["text2"], size=11))
    nl = local(now)
    fig.add_shape(type="line", x0=nl, x1=nl, y0=0, y1=1, yref="paper", line=dict(color=C["text2"], width=1))
    fig.update_layout(
        height=470, margin=dict(l=10, r=10, t=40, b=10), paper_bgcolor=C["bg"], plot_bgcolor=C["bg"],
        font=dict(color=C["text2"], size=12), hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(size=11),
                    traceorder="normal"),
        xaxis=dict(title=f"Italian local time ({zone})", gridcolor=C["grid"], linecolor=C["line"],
                   range=[local(a), local(b)], hoverformat="%d %b %H:%M"),
        yaxis=dict(title="Water level (cm above ZMPS)", gridcolor=C["grid"], linecolor=C["line"],
                   range=[ymin, ymax], zeroline=False),
        hoverlabel=dict(bgcolor=C["panel"], bordercolor=C["line"], font=dict(color=C["text"])),
    )
    return fig


def row_at(sc, now):
    r = sc["rows"]
    r = r[r["t_utc"] <= now]
    return r.iloc[-1] if len(r) else None


def passes_last_2h(now):
    ps = D["passes"]
    got = ps[ps["t_avail"] <= now]
    recent = got[got["t_eff"] >= now - 2 * H]
    n = {c: int((recent["constellation"] == c).sum()) for c in ("GPS", "GLONASS", "Galileo")}
    if len(got):
        last = f"last one {(now - got['t_avail'].max()) / pd.Timedelta(minutes=1):.0f} min ago"
    else:
        last = "none yet"
    return (f"Satellite passes in the last 2 h: {len(recent)} (GPS {n['GPS']}, GLONASS {n['GLONASS']}, "
            f"Galileo {n['Galileo']}) · {last}")


def card_html(sc, now):
    x = row_at(sc, now)
    if x is None:
        return "<div class='lp-card'>No data yet.</div>"
    lab, col = LABELS[x["decision"]]
    if x["decision"] == "uncertain":
        lo, hi = x["op_cm"] - x["op_sigma_cm"], x["op_cm"] + x["op_sigma_cm"]
        big, src = f"{lo:.0f}–{hi:.0f} cm", "range between gauge and GNSS"
    elif x["decision"] == "gauge_bad":
        big, src = f"{x['op_cm']:.0f} cm ± {x['op_sigma_cm']:.0f}", f"source: {x['op_source']}"
    else:
        big = f"{x['gauge_cm']:.0f} cm"
        src = "source: tide gauge" + ("" if x["decision"] == "agree" else " (not cross-checked)")
    reason = AGREE_REASON if x["decision"] == "agree" else x["reason"]
    age = x["gnss_age_min"]
    if np.isnan(x["gnss_est_cm"]):
        gtxt = "no recent value"
    elif age <= P.gnss_ok_age_min:
        gtxt = f"{x['gnss_est_cm']:.0f} cm"
    else:
        gtxt = f"{x['gnss_est_cm']:.0f} cm (from data {age:.0f} min old)"
    warn = []
    if str(x["op_source"]).startswith("expected level + last GNSS"):
        warn.append(f"No new GNSS value for {age:.0f} min: this value follows the expected level and "
                    "cannot see changes since then.")
    if x["op_cm"] > 110:
        warn.append("Operational level is above the 110 cm MOSE threshold.")
    t = local(x["t_utc"])
    e = html.escape
    out = [f"<div class='lp-card'><div class='lp-small'>{t.day} {t:%b %Y · %H:%M} local time</div>",
           f"<div class='lp-status' style='border-color:{col}'>{e(lab)}</div>",
           "<div class='lp-small'>Operational level</div>",
           f"<div class='lp-big'>{e(big)}</div><div class='lp-small'>{e(src)}</div>",
           f"<p style='margin:10px 0'>{e(reason)}</p>",
           f"<div class='lp-small'>Gauge (as displayed): <b>{x['gauge_cm']:.0f} cm</b></div>",
           f"<div class='lp-small'>GNSS (VEN1): <b>{e(gtxt)}</b></div>",
           f"<div class='lp-small'>{EXP_SHORT}: <b>{x['expected_cm']:.0f} cm</b></div>",
           f"<div class='lp-small'>{e(passes_last_2h(x['t_utc']))}</div>"]
    for w in warn:
        out.append(f"<div class='lp-small' style='color:{C['warn']};margin-top:8px'>{e(w)}</div>")
    out.append("</div>")
    return "".join(out)


def legend_html():
    items = [(C["gauge"], "Blue: the official tide gauge at Punta della Salute, as an operator would see it."),
             (C["gnss"], "Orange: the water level measured independently from GPS, Galileo and GLONASS signals "
                         "reflected by the water at VEN1, 1.4 km away."),
             (C["expected"], "Green dashed: the level expected from the astronomical tide"
                             + (" and the Copernicus sea model." if COPERNICUS else ".")),
             (C["op"], "White: the operational level, when the system switches source.")]
    rows = "".join(f"<div><span class='lp-dash' style='background:{c}'></span>{html.escape(t)}</div>"
                   for c, t in items)
    return f"<div class='lp-legend lp-small'>{rows}</div>"


LOG_COLUMNS = ["Local time", "Decision", "Reason", "Operational (cm)", "± (cm)", "Source", "Gauge (cm)",
               "GNSS (cm)", "Expected (cm)", "UTC time"]


def event_table(sc, now):
    r = sc["rows"]
    r = r[r["t_utc"] <= now]
    ev = engine.event_log(r)
    out = pd.DataFrame({
        "Local time": [f"{t.day:02d} {t:%b %H:%M}" for t in config.to_local(ev["t_utc"])],
        "Decision": [LABELS[d][0][2:] for d in ev["decision"]],
        "Reason": [AGREE_REASON if d == "agree" else s for d, s in zip(ev["decision"], ev["reason"])],
        "Operational (cm)": [num(v) for v in ev["op_cm"]],
        "± (cm)": [num(v) for v in ev["op_sigma_cm"]],
        "Source": ev["op_source"].astype(str).values,
        "Gauge (cm)": [num(v) for v in ev["gauge_cm"]],
        "GNSS (cm)": [num(v) for v in ev["gnss_est_cm"]],
        "Expected (cm)": [num(v) for v in ev["expected_cm"]],
        "UTC time": [f"{t:%Y-%m-%d %H:%M}" for t in pd.DatetimeIndex(ev["t_utc"])],
    }, columns=LOG_COLUMNS)
    return out


COLCFG = {"Reason": st.column_config.TextColumn("Reason", width="large"),
          "Decision": st.column_config.TextColumn("Decision", width="medium"),
          "Source": st.column_config.TextColumn("Source", width="medium")}


# ---------------------------------------------------------------- page

st.markdown("<div class='lp-title'>LevelProof</div>", unsafe_allow_html=True)
st.markdown(f"<div class='lp-small'>Independent check of water-level readings with Galileo/GNSS and Copernicus · "
            f"Venice, {MONTHS} · replay of archived data · prototype (test version)</div>", unsafe_allow_html=True)

tab_mon, tab_num, tab_cred = st.tabs(["Monitor", "Numbers", "Data & credits"])

ss = st.session_state
ss.setdefault("now", None)
ss.setdefault("play", False)
ss.setdefault("demo", False)
ss.setdefault("demo_done", False)
ss.setdefault("case", "none")
ss.setdefault("day", DEMO_DAY if DAY_MIN <= DEMO_DAY <= DAY_MAX else DAY_MIN)


def _clear_now():
    ss.now = None
    ss.play = False
    ss.demo = False
    ss.demo_done = False


def _case_changed():
    ss.demo_done = False


def _play():
    ss.play = True
    ss.demo = False
    ss.demo_done = False


def _demo():
    ss.day = DEMO_DAY
    ss.case = "low"
    ss["start_low"] = dtime(19, 0)
    ss.now = None
    ss.play = False
    ss.demo = True
    ss.demo_done = False


demo_ok = DAY_MIN <= DEMO_DAY <= DAY_MAX

with tab_mon:
    c1, c2, c3, c4, c5, c6 = st.columns([1.3, 1.9, 1.3, 0.8, 1.0, 0.9], vertical_alignment="bottom")
    day = c1.date_input(f"Day ({fmt_day(DAY_MIN)} – {fmt_day(DAY_MAX)} {DAY_MAX:%Y})", min_value=DAY_MIN,
                        max_value=DAY_MAX, key="day", on_change=_clear_now, format="DD/MM/YYYY")
    case = c2.selectbox("Case", list(simulate.CASES), format_func=lambda k: simulate.CASES[k], key="case",
                        on_change=_case_changed)
    skey = f"start_{case}"
    ss.setdefault(skey, dtime(13, 0) if case == "drift" else dtime(19, 0))
    start = c3.time_input("Case starts at (local time)", step=600, key=skey, on_change=_case_changed)
    c4.button("▶ Play", on_click=_play, width="stretch")
    c5.button("Guided demo", type="primary", on_click=_demo, disabled=not demo_ok, width="stretch",
              help=None if demo_ok else "The demo needs the data of 12 Nov 2019.")
    c6.button("⟲ Restart", on_click=_clear_now, width="stretch")

    caption_ph = st.empty()
    left, right = st.columns([3.3, 1])
    chart_ph = left.empty()
    card_ph = right.empty()
    st.markdown(legend_html(), unsafe_allow_html=True)
    log_ph = st.empty()
    frame = [0]

    def render(sc, case_key, now, caption=None, download=True):
        frame[0] += 1
        if caption:
            caption_ph.markdown(f"<div class='lp-caption'>{caption}</div>", unsafe_allow_html=True)
        chart_ph.plotly_chart(figure(sc, case_key, now), width="stretch", config={"displayModeBar": False},
                              key=f"chart_{frame[0]}")
        card_ph.markdown(card_html(sc, now), unsafe_allow_html=True)
        tbl = event_table(sc, now)
        with log_ph.container():
            st.markdown("**Event log**")
            st.dataframe(tbl, width="stretch", hide_index=True, column_config=COLCFG)
            if download:
                st.download_button("Download event log (CSV)", tbl.to_csv(index=False).encode("utf-8"),
                                   file_name="levelproof_event_log.csv", mime="text/csv",
                                   key=f"dl_{frame[0]}")

    def pause(s):
        if not FAST:
            time.sleep(s)

    def animate(sc, case_key, t_from, t_to, every, caption=None):
        t = t_from
        while t <= t_to:
            render(sc, case_key, t, caption, download=False)
            pause(every)
            t += pd.Timedelta(minutes=10)

    def at_local(hhmm, d=DEMO_DAY, next_day=False):
        base = pd.Timestamp(d) + (pd.Timedelta(days=1) if next_day else pd.Timedelta(0))
        return config.from_local(base + pd.Timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[3:])))

    def step_text(i, text):
        return f"<b>Step {i} of 5.</b> {html.escape(text)}"

    if ss.demo:
        sc0 = scenario("none", "19:00", DEMO_DAY)
        sc1 = scenario("low", "19:00", DEMO_DAY)
        f = demo.facts(sc1, D["passes"])
        t19, t_end = f["t19"], f["t_end"]
        t_det = f["detect"] if f["detect"] is not None else at_local("21:00")
        animate(sc0, "none", at_local("12:00"), t19, 0.25, step_text(1, (
            "Real data, 12 November 2019. The tide gauge (blue) and the level measured from satellite signals "
            "reflected by the water (orange) agree within the band.")))
        pause(6)
        animate(sc1, "low", t19, t_det, 1.2, step_text(2, (
            "From 19:00 the gauge readings become 35 cm too low (simulated). The engine is not told this: it only "
            "sees the numbers. Here the gauge and the satellite measurements stop agreeing.")))
        pause(9)
        t3 = min(t_det + 2 * H, at_local("00:00", next_day=True))
        extra = ""
        if f["op110"] is not None and f["gauge110"] is not None:
            a110, b110 = f["op110"], f["gauge110"]
            extra = (f" Operational level reached 110 cm at {local(a110):%H:%M}; the wrong gauge display only at "
                     f"{local(b110):%H:%M} ({(b110 - a110) / pd.Timedelta(minutes=1):.0f} min later).")
        txt3 = ("The operational level switches to the GNSS value and keeps rising past 110 cm. "
                "The wrong gauge display reaches 110 cm much later.")
        animate(sc1, "low", t_det, t3, 0.6, step_text(3, txt3))
        caption_ph.markdown(f"<div class='lp-caption'>{step_text(3, txt3 + extra)}</div>", unsafe_allow_html=True)
        pause(8)
        last = f["last_gnss"]
        if last is not None and t_end - last > H:
            txt4 = (f"No GNSS measurement arrives after {local(last):%H:%M}: the real station stopped recording "
                    "that night. The system says so: the operational value then only follows the expected level, "
                    "its uncertainty grows, and it cannot see the sudden peak (dotted line: real gauge readings, "
                    "not seen by the engine).")
        else:
            txt4 = "GNSS measurements keep the operational level checked; their uncertainty is shown as a band."
        animate(sc1, "low", t3, t_end, 0.4, step_text(4, txt4))
        pause(8)
        render(sc1, "low", t_end, step_text(5, "Every decision is logged with time, values and reason, and can be "
                                                "downloaded as CSV."), download=False)
        pause(6)
        ss.demo = False
        ss.demo_done = True
        ss.now = t_end
        render(sc1, "low", t_end, step_text(5, "Every decision is logged with time, values and reason, and can be "
                                                "downloaded as CSV."), download=True)
    else:
        sc = scenario(case, start.strftime("%H:%M"), day)
        a, b = sc["a"], sc["b"]
        if ss.play:
            t_from = ss.now if ss.now is not None else max(sc["t0"], a)
            t_from = min(max(t_from, a), b)
            t = t_from
            while t <= b:
                ss.now = t
                render(sc, case, t, download=False)
                pause(0.25)
                t += pd.Timedelta(minutes=10)
            ss.play = False
            ss.now = b
        now = ss.now if ss.now is not None else b
        now = min(max(now, a), b)
        cap = None
        if ss.demo_done:
            cap = step_text(5, "Every decision is logged with time, values and reason, and can be downloaded as CSV.")
        render(sc, case, now, cap, download=True)


# ---------------------------------------------------------------- Numbers

def pct(x):
    return "" if x is None else f"{100 * x:.0f}%"


def mins(x):
    return "" if x is None else f"{x:.0f} min"


def box(col, title, value, note=""):
    col.markdown(f"<div class='lp-card lp-box'><div class='lp-small'>{html.escape(title)}</div>"
                 f"<div class='lp-big'>{html.escape(value)}</div><div class='lp-small'>{html.escape(note)}</div>"
                 "</div>", unsafe_allow_html=True)


def period_text(p):
    a, b = pd.Timestamp(p[0]), pd.Timestamp(p[1]) - pd.Timedelta(days=1)
    return f"{a.day} {a:%b} – {b.day} {b:%b %Y}"


with tab_num:
    M = D["metrics"]
    prep = D["prep"]
    st.markdown(f"Settings were chosen on **{period_text(prep['cal'])}** only. All numbers below are measured on "
                f"**{period_text(prep['val'])}**, which the settings never saw.")
    nz = M["noise"]["val"]
    fa = M["false_alarms"]
    hn = M["hours_no_gnss"]
    b1, b2, b3, b4 = st.columns(4)
    box(b1, "Precision of one GNSS value", f"{nz['std']:.1f} cm",
        f"Standard deviation of GNSS minus gauge, {nz['n']} values. Robust value: {nz['robust']:.1f} cm.")
    box(b2, "False alarms (real data)", f"{fa['cal'] + fa['val']}",
        f"Calibration: {fa['cal']}, validation: {fa['val']}.")
    so = M.get("smallest_offset_90pct_gnss_ok_cm")
    box(b3, "Smallest offset caught (≥90%, within 3 h)", "–" if so is None else f"{so} cm",
        "When GNSS data are available.")
    box(b4, "Hours with no GNSS value (validation)", f"{hn['val']} of {hn['total']}")

    st.markdown("")
    st.markdown(f"**Time to detect each case** (each case started every {M['every_h']} hours across the "
                "validation period)")
    names = {"low": "Readings 35 cm too low", "jump": "Sudden jump (+25 cm)", "frozen": "Frozen reading",
             "drift": "Slow drift (−6 cm per hour)"}
    ct = pd.DataFrame([{
        "Case (simulated on the gauge only)": names[k],
        "Median time to detect (GNSS available)": mins(v["ok"]["median"]),
        "Detected within 6 h (GNSS available)": pct(v["ok"]["frac"]),
        "Detected within 6 h (all, incl. GNSS gaps)": pct(v["all"]["frac"]),
        "Tests": str(v["all"]["n"]),
    } for k, v in M["cases"].items()])
    st.dataframe(ct, width="stretch", hide_index=True)

    gal = M["galileo"]
    cg1, cg2 = st.container(), st.container()
    with cg1:
        st.markdown("**Galileo**")
        gt = pd.DataFrame({
            "": ["GNSS values (validation)", "Hours with no GNSS value",
                 "Median time to detect 'readings 35 cm too low'", "Precision of one value"],
            "With Galileo": [str(gal["values_with"]), str(gal["hours_no_gnss_with"]),
                             mins(gal["low_median_with_min"]), f"Galileo values: {gal['noise_galileo_cm']:.1f} cm"],
            "Without Galileo": [str(gal["values_without"]), str(gal["hours_no_gnss_without"]),
                                mins(gal["low_median_without_min"]),
                                f"GPS+GLONASS values: {gal['noise_gps_glonass_cm']:.1f} cm"],
        })
        st.dataframe(gt, width="stretch", hide_index=True)
    with cg2:
        nr = M["near_rt"]
        st.markdown("**Closer to real time** (replay with a delay, not a live feed)")
        nt = pd.DataFrame({
            "": ["Typical delay of a GNSS value", "Median time to detect 'readings 35 cm too low'",
                 "False alarms (validation)"],
            "Replay (value ready when the satellite arc ends)": [mins(nr["delay_replay_min"]),
                                                                 mins(nr["low_median_replay_min"]),
                                                                 str(nr["false_alarms_replay"])],
            "Hourly files (+15 min)": [mins(nr["delay_hourly_min"]), mins(nr["low_median_hourly_min"]),
                                       str(nr["false_alarms_hourly"])],
        })
        st.dataframe(nt, width="stretch", hide_index=True)

    st.markdown("**How good is the GNSS-based value used as operational level?** (real data, validation period)")
    rows_op = []
    for o in M["operational"]:
        if o["max_time_utc"]:
            tt = local(pd.Timestamp(o["max_time_utc"]))
            largest = f"{o['max']:.0f} cm ({tt.day:02d} {tt:%b %H:%M})"
        else:
            largest = ""
        rows_op.append({"Age of the last GNSS value": o["age"],
                        "Typical error (RMS)": "" if o["rms"] is None else f"{o['rms']:.1f} cm",
                        "95% of errors below": "" if o["p95"] is None else f"{o['p95']:.0f} cm",
                        "Largest error": largest, "Within the ± shown": pct(o["within"]), "Steps": str(o["steps"])})
    st.dataframe(pd.DataFrame(rows_op), width="stretch", hide_index=True)
    hr = M["hourly"]
    st.markdown(f"<div class='lp-small'>Hourly comparison (3-hour moving mean, as in published studies): correlation "
                f"{hr['corr']:.3f}, standard deviation {hr['std']:.1f} cm over {hr['hours']} hours. Per-value "
                f"correlation {nz['corr']:.3f}. One station: these are prototype numbers, not a certified accuracy."
                "</div>", unsafe_allow_html=True)
    st.markdown("")
    with st.expander("Where each setting comes from"):
        prov = M.get("provenance", {})
        st.dataframe(pd.DataFrame([{"Setting": k, "Value": str(v["value"]), "From": v["origin"], "Rule": v["rule"]}
                                   for k, v in prov.items()]), width="stretch", hide_index=True)


# ---------------------------------------------------------------- Data & credits

with tab_cred:
    lag = D["prep"].get("lag_min", "")
    st.markdown(f"""
**What this prototype shows.** A second, independent measurement of the water level, made from satellite
navigation signals reflected by the water (GNSS interferometric reflectometry, also with Galileo), is compared
with the tide gauge that operators rely on. When they disagree, simple checks on each source and the level
expected from the tide and the Copernicus sea model are used to say which source is not reliable, or
"source uncertain" when the checks cannot tell. The cases shown are cases where the gauge readings become
wrong; they are simulated only on the gauge data.

**Limits.** One station (VEN1), {MONTHS}. This is a replay of archived data: the engine
receives each value only when it would have been available, but no live feed is connected. The 110 cm line is
the MOSE threshold: MOSE has operated since 2020, so the scene is "if this happened today". When the GNSS
station has no data, this is shown as it is. The gauge clock is taken as local standard time (UTC+1); the data
confirm it (best agreement with GNSS at +{lag} min after this shift).

**Data sources and credits**
- GNSS station VEN1 (VEN100ITA), EUREF Permanent GNSS Network (EPN), operated by ASI – Agenzia Spaziale Italiana
  (Matera GNSS team); RINEX data from the BKG data centre. Licence CC BY 4.0.
- Tide gauge Venezia – Punta della Salute: ISPRA, Servizio Laguna di Venezia – Rete Meteo-Mareografica della
  Laguna di Venezia (RMLV). Licence IODL 2.0. Levels on the Zero Mareografico di Punta della Salute (ZMPS).
- Generated using E.U. Copernicus Marine Service Information; Mediterranean Sea Physics Reanalysis
  (MEDSEA_MULTIYEAR_PHY_006_004, dataset cmems_mod_med_phy-ssh_my_4.2km_PT1H-m),
  https://doi.org/10.25423/CMCC/MEDSEA_MULTIYEAR_PHY_006_004_E3R1.
- Satellite orbits: GFZ multi-GNSS products (IGS MGEX), via NASA CDDIS.
- Astronomical tide constants for Punta della Salute: Comune di Venezia (CPSM), ISPRA, CNR-ISMAR.
- Processing: gnssrefl (K. M. Larson and the GNSS-IR community).
""")
    if not COPERNICUS:
        st.markdown(f"<div style='color:{C['warn']}'>Copernicus sea level not loaded: the expected level uses the "
                    "astronomical tide only.</div>", unsafe_allow_html=True)
