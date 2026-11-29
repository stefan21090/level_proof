"""Prepare everything the dashboard needs, in 7 steps, WITHOUT internet.

  python pipeline/prepara.py --par 4            (inside the Docker box, with --network none)
  python pipeline/prepara.py --par 4 --rapido   (validation tests every 6 h instead of 3 h)

Writes 8 files in dati/prodotti: gauge_true.csv, gnss.csv, model.csv, prep.json,
params.json, provenance.json, metrics.json, qualita.json.
"""
import argparse
import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from levelproof import config, io_data, prep  # noqa: E402

WARNINGS = []


def warn(msg):
    WARNINGS.append(msg)
    print("   WARNING: " + msg)


def title(n, text):
    print(f"\n[{n}/7] {text}")


def setup_env():
    """REFL_CODE from config; ORBITS and EXE from the box if set (EXE=/opt/exe holds CRX2RNX)."""
    os.environ["REFL_CODE"] = config.REFL_CODE
    os.environ.setdefault("ORBITS", os.path.join(config.DATI, "orbits"))
    os.environ.setdefault("EXE", os.path.join(config.DATI, "exe"))
    for k in ("REFL_CODE", "ORBITS", "EXE"):
        try:
            os.makedirs(os.environ[k], exist_ok=True)
        except OSError:
            pass
    for sub in ("log", "prodotti"):
        os.makedirs(os.path.join(config.DATI, sub), exist_ok=True)


def requested_days():
    a = min(config.CAL[0], config.VAL[0]).normalize()
    b = max(config.CAL[1], config.VAL[1]) - pd.Timedelta(seconds=1)
    return pd.date_range(a, b.normalize(), freq="D")


def snr_path(day):
    return os.path.join(config.REFL_CODE, str(day.year), "snr", config.STATION,
                        f"{config.STATION}{day.day_of_year:03d}0.{day.year % 100:02d}.snr66.gz")


def rinex_path(day):
    return os.path.join(config.DATI, "rinex",
                        f"VEN100ITA_R_{day.year}{day.day_of_year:03d}0000_01D_30S_MO.crx.gz")


def orbit_ok(day):
    base = os.path.join(os.environ["ORBITS"], str(day.year), "sp3",
                        f"GFZ0MGXRAP_{day.year}{day.day_of_year:03d}0000_01D_05M_ORB.SP3")
    return any(os.path.exists(base + e) for e in ("", ".gz", ".xz"))


def dm(t):
    return pd.Timestamp(t).strftime("%d/%m")


def dmy(t):
    return pd.Timestamp(t).strftime("%d/%m/%Y")


def period_text(p):
    return f"{dm(p[0])} - {dm(p[1] - pd.Timedelta(seconds=1))}"


# ---------------------------------------------------------------- step 1

def step1():
    title(1, "Checking the files")
    days = requested_days()
    ready = [d for d in days if os.path.exists(snr_path(d))]
    todo, no_gnss = [], []
    for d in days:
        if d in ready:
            continue
        has_r, has_o = os.path.exists(rinex_path(d)), orbit_ok(d)
        if has_r and has_o:
            todo.append(d)
        else:
            no_gnss.append(f"{d:%d/%m}" + (" (RINEX missing)" if not has_r else " (orbit missing)"))
    print(f"   days requested: {len(days)} ({dm(days[0])} - {dmy(days[-1])})")
    print(f"   days with SNR already ready: {len(ready)}; to convert now: {len(todo)}")
    if no_gnss:
        warn(f"{len(no_gnss)} days without GNSS data (they will be shown as 'GNSS missing'): "
             + ", ".join(no_gnss))

    try:
        gauge = io_data.load_ispra()
    except io_data.DataError as e:
        print(f"ERROR: {e}. Put the ISPRA zip files in {os.path.join(config.DATI, 'ispra')}")
        sys.exit(1)
    print(f"   ISPRA tide gauge: {len(gauge)} values, {dmy(gauge.index[0])} - {dmy(gauge.index[-1])} (UTC)")
    for m in io_data.check_gauge(gauge):
        warn(m)
    coverage = {}
    for name, p in (("calibration", config.CAL), ("validation", config.VAL)):
        expected = int((p[1] - p[0]) / pd.Timedelta(minutes=10))
        n = int(gauge[prep.in_period(gauge.index, p)].notna().sum())
        coverage[name] = [n, expected]
        print(f"   tide gauge in the {name} period: {n} of {expected} values")
        if n < 0.5 * expected:
            print(f"ERROR: tide gauge data are missing for the {name} period ({period_text(p)}). "
                  "Download the missing months from ISPRA.")
            sys.exit(1)

    cmems = None
    coverage["cmems_hours"] = 0
    try:
        cmems = io_data.load_cmems()
        t = cmems[0]
        coverage["cmems_hours"] = int(len(t))
        print(f"   Copernicus: {len(t)} hours, {t[0]:%d/%m/%Y %H:%M} - {t[-1]:%d/%m/%Y %H:%M} (UTC)")
        a = min(config.CAL[0], config.VAL[0])
        b = max(config.CAL[1], config.VAL[1])
        need = pd.date_range(a, b - pd.Timedelta(hours=1), freq="h")
        miss = len(need.difference(t.floor("h")))
        if miss:
            warn(f"Copernicus: {miss} hours missing in the period (filled by interpolation)")
    except io_data.DataError as e:
        warn(f"{e}: the expected level will use the astronomical tide only")
    return days, ready, todo, gauge, cmems, coverage


# ---------------------------------------------------------------- step 2

def _one_rinex(day):
    log = os.path.join(config.DATI, "log", f"rinex2snr_{day.day_of_year:03d}.txt")
    work = tempfile.mkdtemp(prefix="rnx_")        # temporary files stay inside the box
    try:
        with open(log, "w") as fh:
            subprocess.run(["rinex2snr", "-input_file", rinex_path(day), "-orb", "gnss"],
                           stdout=fh, stderr=subprocess.STDOUT, cwd=work, timeout=3600)
    except subprocess.TimeoutExpired:
        pass
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return day, os.path.exists(snr_path(day))


def step2(todo, par):
    title(2, f"RINEX -> SNR with gnssrefl ({len(todo)} days, {par} in parallel)")
    if not todo:
        print("   nothing to do")
        return
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=par) as ex:
        for day, ok in ex.map(_one_rinex, todo):
            d = f"{day.day_of_year:03d}"
            if ok:
                print(f"   day {d}: ok", flush=True)
            else:
                print(f"   day {d}: FAILED (see dati/log/rinex2snr_{d}.txt)", flush=True)
                warn(f"SNR not created for day {d}")
    print(f"   time: {time.time() - t0:.0f} s")


# ---------------------------------------------------------------- step 3

def step3(days):
    title(3, "gnssir: reflector height for each satellite arc")
    have = [d for d in days if os.path.exists(snr_path(d))]
    if not have:
        print("ERROR: no SNR files. Check dati/rinex and dati/orbits.")
        sys.exit(1)
    import gnssrefl
    pickle = os.path.join(os.path.dirname(gnssrefl.__file__), "gpt_1wA.pickle")
    if not os.path.exists(pickle):
        print("ERROR: refraction file gpt_1wA.pickle not found in the gnssrefl package.")
        sys.exit(1)
    inp = os.path.join(config.REFL_CODE, "input")
    os.makedirs(inp, exist_ok=True)
    shutil.copy(pickle, os.path.join(inp, "gpt_1wA.pickle"))
    g = config.GNSSIR
    cmd = ["gnssir_input", config.STATION, "-lat", str(config.LAT), "-lon", str(config.LON),
           "-height", str(config.HEIGHT_M), "-Hortho", str(config.HORTHO_M),
           "-e1", str(g["e1"]), "-e2", str(g["e2"]), "-h1", str(g["h1"]), "-h2", str(g["h2"]),
           "-azlist2", str(g["az1"]), str(g["az2"]), "-frlist", *[str(f) for f in g["freqs"]],
           "-extension", g["extension"]]
    work = tempfile.mkdtemp(prefix="gnssir_")
    t0 = time.time()
    try:
        with open(os.path.join(config.DATI, "log", "gnssir_input.txt"), "w") as fh:
            r = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=work)
        if r.returncode != 0:
            print("ERROR: gnssir_input failed (see dati/log/gnssir_input.txt)")
            sys.exit(1)
        first, last = have[0].day_of_year, have[-1].day_of_year
        cmd = ["gnssir", config.STATION, str(config.YEAR), str(first), "-doy_end", str(last),
               "-extension", g["extension"]]
        with open(os.path.join(config.DATI, "log", "gnssir.txt"), "w") as fh:
            try:
                r = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=work, timeout=3600)
            except subprocess.TimeoutExpired:
                print("ERROR: gnssir did not finish within 1 hour (see dati/log/gnssir.txt)")
                sys.exit(1)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    try:
        arcs = io_data.load_gnssir()
    except io_data.DataError as e:
        print(f"ERROR: {e} (gnssir exit code {r.returncode}, see dati/log/gnssir.txt)")
        sys.exit(1)
    ndays = arcs["doy"].nunique()
    print(f"   {len(arcs)} satellite arcs, {ndays} days, time {time.time() - t0:.0f} s")
    counts = arcs["constellation"].value_counts()
    order = [c for c in ("GPS", "GLONASS", "Galileo", "BeiDou", "other") if c in counts.index]
    print("   per constellation: " + ", ".join(f"{c} {int(counts[c])}" for c in order))
    return arcs


# ---------------------------------------------------------------- step 4

def step4(cmems, gauge):
    title(4, "Expected level: astronomical tide + Copernicus")
    if cmems is not None:
        try:
            surge, info = prep.cmems_anomaly(*cmems, gauge)
            print(f"   cells used: {len(info['cells'])}, lag chosen on calibration {info['lag_min']} min, "
                  f"correlation {info['corr']:.2f}")
            return surge, info
        except io_data.DataError as e:
            warn(f"{e}: the expected level will use the astronomical tide only")
    print("   astronomical tide only")
    return None, None


# ---------------------------------------------------------------- step 5

def _csv_time(df, cols):
    out = df.copy()
    for c in cols:
        out[c] = pd.to_datetime(out[c]).dt.strftime("%Y-%m-%d %H:%M:%S")
    return out


def step5(gauge, arcs, surge, cmems_info, coverage):
    title(5, "GNSS levels (past data only, constants from calibration)")
    try:
        gnss, model, info = prep.build(gauge, arcs, surge)
    except io_data.DataError as e:
        print(f"ERROR: {e}. GNSS data for the calibration period are needed.")
        sys.exit(1)
    weeks, jumpy = prep.lag_by_week(gnss, gauge)
    print(f"   tide gauge-GNSS lag: {info['lag_min']} min; per week: {[w['lag_min'] for w in weeks]}")
    if jumpy:
        warn("the tide gauge clock seems to change between weeks (daylight saving time?): "
             "check clock_check_by_week")
    print(f"   GNSS values accepted: {info['n_accepted']} of {info['n_gnss']}; "
          f"expected level error (calibration): {info['sigma_model_cm']:.1f} cm")
    out = config.PRODOTTI
    os.makedirs(out, exist_ok=True)
    g = gauge.rename("level_cm").reset_index()
    _csv_time(g, ["t_utc"]).to_csv(os.path.join(out, "gauge_true.csv"), index=False)
    _csv_time(gnss, ["t_utc", "t_eff", "t_avail"]).to_csv(os.path.join(out, "gnss.csv"), index=False)
    _csv_time(model, ["t_utc"]).to_csv(os.path.join(out, "model.csv"), index=False)
    info = dict(info)
    info.update({
        "cmems": cmems_info,
        "clock_check_by_week": weeks,
        "gauge_coverage": coverage,
        "cal": [str(config.CAL[0]), str(config.CAL[1])],
        "val": [str(config.VAL[0]), str(config.VAL[1])],
        "gauge_first_utc": str(gauge.index[0]),
        "gauge_last_utc": str(gauge.index[-1]),
    })
    with open(os.path.join(out, "prep.json"), "w") as fh:
        json.dump(info, fh, indent=1)
    return gnss, model, info


# ---------------------------------------------------------------- steps 6 and 7

def _write_json(name, obj):
    with open(os.path.join(config.PRODOTTI, name), "w") as fh:
        json.dump(obj, fh, indent=1, default=str)


def step6(bench, gauge, gnss, model, info, par):
    from levelproof import evaluate
    title(6, "Choosing the settings (calibration period only)")
    try:
        p, prov, grid, cinfo = evaluate.calibrate(bench, gauge, gnss, model, info, par=par)
    except RuntimeError as e:
        print(f"ERROR: {e}")
        sys.exit(1)
    print(f"   {cinfo['n_calibrated']} settings computed from the data, "
          f"{cinfo['n_design']} design choices (explained)")
    _write_json("params.json", p.to_dict())
    _write_json("provenance.json", prov)
    return p, prov, grid


def step7(bench, gauge, gnss, model, p, prov, grid, par, rapido):
    from levelproof import evaluate
    title(7, "Numbers for the jury (validation period only)")
    m, _ = evaluate.validate(bench, gauge, gnss, model, p, par=par, rapido=rapido)
    m["grid"] = grid
    m["provenance"] = prov
    m["rapido"] = bool(rapido)
    _write_json("metrics.json", m)
    return m


def main():
    ap = argparse.ArgumentParser(description="LevelProof preparation (no internet needed).")
    ap.add_argument("--par", type=int, default=4)
    ap.add_argument("--rapido", action="store_true", help="validation tests every 6 h instead of 3 h")
    a = ap.parse_args()
    t_start = time.time()
    setup_env()
    if a.rapido:
        print("validation with fewer tests (every 6 h)")
    days, ready, todo, gauge, cmems, coverage = step1()
    step2(todo, a.par)
    arcs = step3(days)
    coverage["snr_files"] = int(sum(os.path.exists(snr_path(d)) for d in days))
    surge, cmems_info = step4(cmems, gauge)
    gnss, model, info = step5(gauge, arcs, surge, cmems_info, coverage)

    from levelproof import evaluate
    bench = evaluate.Bench(gauge, gnss, model)
    p, prov, grid = step6(bench, gauge, gnss, model, info, a.par)
    m = step7(bench, gauge, gnss, model, p, prov, grid, a.par, a.rapido)
    _write_json("qualita.json", {"warnings": WARNINGS})

    nz = m["noise"]["val"]
    print("\nDONE. Summary:")
    print(f"   noise of one GNSS value: {nz['std']:.1f} cm (robust {nz['robust']:.1f} cm, {nz['n']} values)")
    print(f"   false alarms: calibration {m['false_alarms']['cal']}, validation {m['false_alarms']['val']}")
    so = m["smallest_offset_90pct_gnss_ok_cm"]
    print(f"   smallest offset detected: {so if so is not None else 'none below 30'} cm (GNSS available)")
    print(f"   warnings: {len(WARNINGS)}; files in {config.PRODOTTI}; total time {time.time() - t_start:.0f} s")


if __name__ == "__main__":
    main()
