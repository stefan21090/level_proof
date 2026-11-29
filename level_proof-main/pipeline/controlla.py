"""Compare the results in dati/prodotti with the expected numbers.

Expected numbers: version 6, updated on 28/11/2026 with the numbers measured at the event.
Known differences from version 6: 1 validation value (5907 instead of 5908); weekly clock
check [10, 0, 10, ...] instead of [0, 0, 30, ...]; hourly comparison 3.6 cm over 1388 hours
(gauge hourly means); a test is detected only before the simulated error ends (v6 also
counted the step when it ends): drift 90%, offsets 15/18/20/25 cm: 30/74/90/97%.

  python pipeline/controlla.py          (inside the Docker box, with --network none)

Prints only the differences and a summary. The full list is written to
dati/log/controllo.txt.
"""
import json
import os
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from levelproof import config, demo, engine  # noqa: E402

EXPECTED_WEEKS = [10, 0, 10, 0, 10, 0, 0, 0, 0, 0, 0, 0, 0, 0]
EXPECTED_CF = {"1": 1728.92, "5": 1722.98, "20": 1723.69, "101": 1730.14, "102": 1721.83,
               "205": 1723.80, "207": 1723.43}
EXPECTED_PARAMS = {
    "band_cm": 18, "last_k": 3, "persist": 2, "min_n_cmp": 3, "frozen_hard": 18, "frozen_model_cm": 8,
    "jump_cm": 10, "good_max_spread_cm": 29, "model_margin_cm": 8, "sigma_ret_cm": 5.9, "sigma_est_cm": 10.9,
    "sigma_age_cm_per_h": 2.4, "sigma_model_cm": 5.0,
    "window_min": 120, "clear_steps": 3, "frozen_soft": 4, "jump_memory_h": 3, "gnss_ok_age_min": 60,
    "gnss_max_age_min": 120, "good_min_n": 3, "good_min_const": 2, "anchor_h": 3,
}

LINES = []
DIFFS = []


def check(name, got, expected, decimals=None):
    if decimals is not None and got is not None:
        try:
            got = round(float(got), decimals)
        except (TypeError, ValueError):
            pass
    ok = got == expected
    line = f"{'  ok  ' if ok else '  DIFF'} {name}: {got}" + ("" if ok else f"  (expected {expected})")
    LINES.append(line)
    if not ok:
        DIFFS.append(line)


def hhmm(t):
    return None if t is None else config.to_local(pd.Timestamp(t)).strftime("%H:%M")


def main():
    P = config.PRODOTTI
    need = ["gauge_true.csv", "gnss.csv", "model.csv", "prep.json", "params.json", "metrics.json"]
    missing = [f for f in need if not os.path.exists(os.path.join(P, f))]
    if missing:
        print(f"Missing files in {P}: {', '.join(missing)}. Run pipeline/prepara.py first.")
        sys.exit(1)
    with open(os.path.join(P, "prep.json")) as fh:
        prep = json.load(fh)
    with open(os.path.join(P, "params.json")) as fh:
        params = json.load(fh)
    with open(os.path.join(P, "metrics.json")) as fh:
        m = json.load(fh)
    g = pd.read_csv(os.path.join(P, "gauge_true.csv"), parse_dates=["t_utc"])
    gnss = pd.read_csv(os.path.join(P, "gnss.csv"), parse_dates=["t_utc", "t_eff", "t_avail"])
    model = pd.read_csv(os.path.join(P, "model.csv"), parse_dates=["t_utc"])
    cov = prep.get("gauge_coverage", {})

    # input and preparation
    check("SNR files", cov.get("snr_files"), 92)
    check("ISPRA values", len(g), 13248)
    check("ISPRA first (UTC)", str(g["t_utc"].iloc[0]), "2019-09-30 23:00:00")
    check("ISPRA last (UTC)", str(g["t_utc"].iloc[-1]), "2019-12-31 22:50:00")
    check("gauge calibration", cov.get("calibration"), [4464, 4464])
    check("gauge validation", cov.get("validation"), [8778, 8784])
    check("Copernicus hours", cov.get("cmems_hours"), 2208)
    counts = gnss["constellation"].value_counts()
    check("gnssir arcs", len(gnss), 8651)
    check("arcs GPS", int(counts.get("GPS", 0)), 3782)
    check("arcs GLONASS", int(counts.get("GLONASS", 0)), 2458)
    check("arcs Galileo", int(counts.get("Galileo", 0)), 2411)
    cm = prep.get("cmems") or {}
    check("Copernicus cells", len(cm.get("cells", [])), 4)
    check("Copernicus lag (min)", cm.get("lag_min"), 70)
    check("Copernicus correlation", cm.get("corr"), 0.80, 2)
    check("gauge-GNSS lag (min)", prep.get("lag_min"), 7)
    check("lag per week", [w["lag_min"] for w in prep.get("clock_check_by_week", [])], EXPECTED_WEEKS)
    check("GNSS accepted", prep.get("n_accepted"), 8431)
    check("sigma_model (cm)", prep.get("sigma_model_cm"), 5.0, 1)
    for f, v in EXPECTED_CF.items():
        check(f"constant freq {f} (cm)", prep.get("C_f_cm", {}).get(f), v, 2)
    check("z0 (cm)", prep.get("z0_cm"), 37.57, 2)

    # settings
    for k, v in EXPECTED_PARAMS.items():
        check(f"setting {k}", params.get(k), v, 1 if isinstance(v, float) else None)

    # validation
    nz = m["noise"]["val"]
    check("noise of one value (cm)", nz["std"], 6.0, 1)
    check("noise robust (cm)", nz["robust"], 4.75, 2)
    check("values (validation)", nz["n"], 5907)
    check("per-value correlation", nz["corr"], 0.981, 3)
    check("hourly correlation", m["hourly"]["corr"], 0.993, 3)
    check("hourly std (cm)", m["hourly"]["std"], 3.6, 1)
    check("hourly comparison hours", m["hourly"]["hours"], 1388)
    check("false alarms calibration", m["false_alarms"]["cal"], 0)
    check("false alarms validation", m["false_alarms"]["val"], 1)
    check("false alarm time (UTC)", m["false_alarm_times_val_utc"], ["2019-11-08 21:00:00"])
    for case, frac, med in (("drift", 90, 250), ("jump", 95, 60), ("frozen", 100, 70), ("low", 95, 60)):
        c = m["cases"][case]["all"]
        check(f"{case} detected (%)", round(100 * c["frac"]) if c["frac"] is not None else None, frac)
        check(f"{case} median (min)", c["median"], med, 0)
    lo = m["cases"]["low"]["ok"]["frac"]
    check("low detected with GNSS available (%)", round(100 * lo) if lo is not None else None, 99)
    check("smallest offset, GNSS ok (cm)", m["smallest_offset_90pct_gnss_ok_cm"], 20)
    check("smallest offset, all (cm)", m["smallest_offset_90pct_cm"], 25)
    for x, pct in (("15", 30), ("18", 74), ("20", 90), ("25", 97)):
        v = m["offsets"][x]["ok"]
        check(f"offset {x} cm detected, GNSS ok (%)", round(100 * v) if v is not None else None, pct)
    check("hours with no GNSS", [m["hours_no_gnss"]["val"], m["hours_no_gnss"]["total"]], [163, 1464])
    gal = m["galileo"]
    check("values with / without Galileo", [gal["values_with"], gal["values_without"]], [5907, 4240])
    check("hours without GNSS with / without Galileo",
          [gal["hours_no_gnss_with"], gal["hours_no_gnss_without"]], [163, 258])
    check("low median without Galileo (min)", gal["low_median_without_min"], 70, 0)
    check("noise Galileo (cm)", gal["noise_galileo_cm"], 4.8, 1)
    check("noise GPS+GLONASS (cm)", gal["noise_gps_glonass_cm"], 6.4, 1)
    check("false alarms without Galileo", gal["false_alarms_without"], 1)
    nr = m["near_rt"]
    check("delay replay (min)", nr["delay_replay_min"], 18, 0)
    check("delay hourly files (min)", nr["delay_hourly_min"], 57, 0)
    check("low median hourly files (min)", nr["low_median_hourly_min"], 80, 0)
    check("jump median hourly files (min)", nr["jump_median_hourly_min"], 80, 0)
    check("false alarms hourly files", nr["false_alarms_hourly"], 1)
    fresh, old = m["operational"]
    check("operational <= 1 h RMS (cm)", fresh["rms"], 5.6, 1)
    check("operational <= 1 h max (cm)", fresh["max"], 40.4, 1)
    check("operational <= 1 h max time (UTC)", str(fresh["max_time_utc"])[:16], "2019-11-12 21:50")
    check("operational <= 1 h within the ± (%)", round(100 * fresh["within"]) if fresh["within"] else None, 94)
    check("operational 1-3 h RMS (cm)", old["rms"], 6.8, 1)
    check("operational 1-3 h within the ± (%)", round(100 * old["within"]) if old["within"] else None, 90)

    # guided demo (same code as the dashboard)
    gauge = pd.Series(g["level_cm"].values.astype(float), index=pd.DatetimeIndex(g["t_utc"])).dropna()
    p = engine.Params.from_dict(params)
    arrays = engine.gnss_arrays(gnss)
    exp = engine._expected_arrays(model)
    sc = demo.scenario(gauge, arrays, exp, p, "low", demo.DEMO_DAY, "19:00")
    f = demo.facts(sc, engine.per_pass(gnss))
    check("demo: alarm (local)", hhmm(f["detect"]), "19:40")
    check("demo: operational level reaches 110 cm (local)", hhmm(f["op110"]), "20:10")
    check("demo: wrong gauge reaches 110 cm (local)", hhmm(f["gauge110"]), "21:40")
    check("demo: last GNSS (local)", hhmm(f["last_gnss"]), "22:34")
    r = f["row_end"]
    if r is not None:
        check("demo at 23:40: value", f"{r['op_cm']:.0f} cm ± {r['op_sigma_cm']:.0f}", "138 cm ± 11")
        check("demo at 23:40: source", r["op_source"], "expected level + last GNSS (22:34)")
    real = gauge[(gauge.index >= sc["a"]) & (gauge.index <= sc["b"])]
    check("real peak (cm, local time)", f"{real.max():.0f} at {hhmm(real.idxmax())}", "189 at 22:50")

    os.makedirs(os.path.join(config.DATI, "log"), exist_ok=True)
    with open(os.path.join(config.DATI, "log", "controllo.txt"), "w") as fh:
        fh.write("\n".join(LINES) + "\n")
    print("Check against the expected numbers (version 6, updated at the event)")
    for line in DIFFS:
        print(line)
    print(f"{len(LINES) - len(DIFFS)} of {len(LINES)} as expected, {len(DIFFS)} different "
          "(full list: dati/log/controllo.txt)")


if __name__ == "__main__":
    main()
