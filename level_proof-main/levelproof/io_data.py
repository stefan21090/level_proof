"""Reading the input files: ISPRA tide gauge, Copernicus Marine, gnssir results."""
import glob
import os
import re
import zipfile

import numpy as np
import pandas as pd

from . import config


class DataError(Exception):
    """A problem with the input data, explained in one sentence."""


# ---------------------------------------------------------------- ISPRA tide gauge

def _parse_ispra_text(text):
    times, values = [], []
    for line in text.splitlines():
        if len(line) < 4 or not line[:4].isdigit():
            continue
        f = line.strip().split(";")
        if len(f) < 3:
            continue
        times.append(f[0].strip())
        v = f[2].strip().replace(",", ".")
        try:
            values.append(float(v) if v else np.nan)
        except ValueError:
            values.append(np.nan)
    return times, values


def load_ispra(folder=None):
    """All ISPRA files (.zip with .txt inside, or .txt) -> Series level_cm, index t_utc."""
    folder = folder or os.path.join(config.DATI, "ispra")
    texts = []
    for path in sorted(glob.glob(os.path.join(folder, "*.zip"))):
        with zipfile.ZipFile(path) as z:
            for name in sorted(z.namelist()):
                if name.lower().endswith(".txt"):
                    texts.append(z.read(name).decode("latin-1"))
    for path in sorted(glob.glob(os.path.join(folder, "*.txt"))):
        with open(path, "rb") as fh:
            texts.append(fh.read().decode("latin-1"))
    if not texts:
        raise DataError(f"No ISPRA files in {folder}")
    times, values = [], []
    for text in texts:
        t, v = _parse_ispra_text(text)
        times += t
        values += v
    if not times:
        raise DataError(f"ISPRA files found but no readable rows in {folder}")
    try:
        local = pd.to_datetime(pd.Series(times), format="ISO8601")
    except (ValueError, TypeError):
        local = pd.to_datetime(pd.Series(times), format="mixed")
    s = pd.Series(values, index=pd.DatetimeIndex(local.values), dtype=float)
    s = s[~s.index.duplicated(keep="first")].sort_index()
    s.index = s.index - pd.Timedelta(hours=config.GAUGE_UTC_OFFSET_H)
    s.index.name = "t_utc"
    s.name = "level_cm"
    return s


def check_gauge(g):
    """Short messages about gaps and strange values of the gauge series."""
    msgs = []
    if len(g) == 0:
        return ["gauge: no values"]
    full = pd.date_range(g.index[0], g.index[-1], freq="10min")
    missing = len(full.difference(g.index))
    if missing:
        msgs.append(f"gauge: {missing} missing 10-min values")
    empty = int(g.isna().sum())
    if empty:
        msgs.append(f"gauge: {empty} empty values")
    if (g.abs() > 300).any():
        msgs.append("gauge: values beyond +-300 cm")
    return msgs


# ---------------------------------------------------------------- Copernicus Marine (NetCDF read with h5py)

def _attr(ds, name, default=None):
    if name not in ds.attrs:
        return default
    v = ds.attrs[name]
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, np.ndarray) and v.size == 1:
        v = v.item()
        if isinstance(v, bytes):
            return v.decode("utf-8", "replace")
    return v


def _read_values(ds):
    v = np.asarray(ds[()], dtype=float)
    fill = _attr(ds, "_FillValue")
    if fill is not None:
        v[v == float(fill)] = np.nan
    scale = _attr(ds, "scale_factor")
    offset = _attr(ds, "add_offset")
    if scale is not None:
        v = v * float(scale)
    if offset is not None:
        v = v + float(offset)
    return v


def _read_time(ds):
    units = str(_attr(ds, "units", ""))
    m = re.match(r"\s*(\w+)\s+since\s+(.+)", units)
    if not m:
        raise DataError(f"unknown time units: {units!r}")
    unit, origin = m.group(1).lower(), m.group(2).strip()
    origin = pd.Timestamp(origin.replace("T", " ").replace("Z", "").replace("UTC", "").strip())
    if origin.tzinfo is not None:
        origin = origin.tz_convert(None)
    step = {"seconds": "s", "second": "s", "minutes": "min", "minute": "min",
            "hours": "h", "hour": "h", "days": "D", "day": "D"}.get(unit)
    if step is None:
        raise DataError(f"unknown time units: {units!r}")
    vals = np.asarray(ds[()], dtype=float)
    return pd.DatetimeIndex(origin + pd.to_timedelta(vals, unit=step)).round("s")


def _first(f, names):
    for n in names:
        if n in f:
            return f[n]
    return None


def load_cmems(folder=None):
    """All Copernicus .nc files -> (time, z [m] with shape time x lat x lon, lats, lons)."""
    import h5py
    folder = folder or os.path.join(config.DATI, "cmems")
    paths = sorted(glob.glob(os.path.join(folder, "*.nc")))
    if not paths:
        raise DataError(f"No Copernicus .nc files in {folder}")
    parts = []
    for path in paths:
        name = os.path.basename(path)
        try:
            with h5py.File(path, "r") as f:
                if "zos" not in f:
                    print(f"   skipped (no zos): {name}")
                    continue
                t = _read_time(_first(f, ["time"]))
                lat = np.asarray(_first(f, ["latitude", "lat"])[()], dtype=float)
                lon = np.asarray(_first(f, ["longitude", "lon"])[()], dtype=float)
                z = _read_values(f["zos"])
        except (OSError, KeyError, TypeError) as e:
            print(f"   skipped (no zos): {name} ({e})")
            continue
        if z.ndim == 4:
            z = z[:, 0, :, :]
        if z.ndim != 3:
            print(f"   skipped (no zos): {name}")
            continue
        z[np.abs(z) > 10] = np.nan
        parts.append({"name": name, "t": t, "z": z, "lat": lat, "lon": lon,
                      "key": (tuple(np.round(lat, 4)), tuple(np.round(lon, 4)))})
    if not parts:
        raise DataError("No usable Copernicus file")
    groups = {}
    for p in parts:
        groups.setdefault(p["key"], []).append(p)

    def hours(group):
        return len(pd.DatetimeIndex(np.concatenate([p["t"].values for p in group])).unique())

    best_key = max(groups, key=lambda k: hours(groups[k]))
    for k, group in groups.items():
        if k != best_key:
            for p in group:
                print(f"   skipped (different area): {p['name']}")
    group = groups[best_key]
    t = pd.DatetimeIndex(np.concatenate([p["t"].values for p in group]))
    z = np.concatenate([p["z"] for p in group], axis=0)
    order = np.argsort(t.values, kind="stable")
    t, z = t[order], z[order]
    keep = ~t.duplicated(keep="first")
    return t[keep], z[keep], group[0]["lat"], group[0]["lon"]


# ---------------------------------------------------------------- gnssir results

GNSSIR_COLUMNS = ["year", "doy", "rh", "sat", "utc_h", "azim", "amp", "emin", "emax", "nval",
                  "freq", "rise", "edotf", "pk2noise", "delT_min", "mjd", "refr"]
CONSTELLATIONS = {0: "GPS", 1: "GLONASS", 2: "Galileo", 3: "BeiDou"}


def load_gnssir(folder=None):
    folder = folder or os.path.join(config.REFL_CODE, str(config.YEAR), "results",
                                    config.STATION, config.GNSSIR["extension"])
    rows = []
    for path in sorted(glob.glob(os.path.join(folder, "*.txt"))):
        a = np.loadtxt(path, comments="%", ndmin=2)
        if a.size:
            rows.append(a[:, :17])
    if not rows:
        raise DataError(f"No gnssir results in {folder}")
    df = pd.DataFrame(np.vstack(rows), columns=GNSSIR_COLUMNS)
    for c in ["year", "doy", "sat", "nval", "freq", "rise", "refr"]:
        df[c] = df[c].round().astype(int)
    df["t_utc"] = (pd.Timestamp("1858-11-17") + pd.to_timedelta(df["mjd"], unit="D")).dt.round("s")
    df["constellation"] = (df["freq"] // 100).map(CONSTELLATIONS).fillna("other")
    return df
