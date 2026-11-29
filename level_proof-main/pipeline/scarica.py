"""Download the VEN1 RINEX files (BKG, https) and the GFZ multi-GNSS orbits (NASA CDDIS).

Only the Python standard library. This is the only script that needs internet.
Example (inside the Docker box):
  python /cassini/codice-prova/pipeline/scarica.py --email you@example.org
"""
import argparse
import datetime as dt
import ftplib
import gzip
import os
import shutil
import time
import urllib.request

RINEX_URL = ("https://igs.bkg.bund.de/root_ftp/EUREF/obs/{year}/{doy:03d}/"
             "VEN100ITA_R_{year}{doy:03d}0000_01D_30S_MO.crx.gz")
ORBIT_NAME = "GFZ0MGXRAP_{year}{doy:03d}0000_01D_05M_ORB.SP3.gz"
CDDIS_HOST = "gdc.cddis.eosdis.nasa.gov"
ORBIT_DIRS = ["/gps/products/{week}", "/gnss/products/{week}",
              "/gnss/products/mgex/{week}", "/gps/products/mgex/{week}"]


def days(start, end):
    d = start
    while d <= end:
        yield d
        d += dt.timedelta(days=1)


def gps_week(d):
    return (d - dt.date(1980, 1, 6)).days // 7


def download(url, dest, tries=3, pause=3):
    """Download url to dest through a .part file; True if it worked."""
    part = dest + ".part"
    for k in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r, open(part, "wb") as fh:
                shutil.copyfileobj(r, fh)
            os.replace(part, dest)
            return True
        except Exception as e:  # network errors are reported and retried
            if os.path.exists(part):
                os.remove(part)
            if k == tries - 1:
                print(f"   failed: {url} ({e})")
            else:
                time.sleep(pause)
    return False


def cddis_connect(email):
    ftp = ftplib.FTP_TLS(CDDIS_HOST, timeout=120)
    ftp.login("anonymous", email)
    ftp.prot_p()
    return ftp


def orbit_done(folder, name_gz):
    base = os.path.join(folder, name_gz[:-3])
    return any(os.path.exists(base + ext) for ext in ("", ".xz", ".gz"))


def get_orbit(ftp, d, folder):
    """Download one orbit file and decompress it to .SP3; return (ok, last error)."""
    doy = d.timetuple().tm_yday
    name = ORBIT_NAME.format(year=d.year, doy=doy)
    week = gps_week(d)
    last = "not found"
    for pattern in ORBIT_DIRS:
        try:
            ftp.cwd(pattern.format(week=week))
        except ftplib.all_errors as e:
            last = str(e)
            continue
        part = os.path.join(folder, name + ".part")
        try:
            with open(part, "wb") as fh:
                ftp.retrbinary("RETR " + name, fh.write)
            out = os.path.join(folder, name[:-3])
            with gzip.open(part, "rb") as src, open(out + ".part", "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(out + ".part", out)
            os.remove(part)
            return True, ""
        except ftplib.all_errors + (OSError, EOFError) as e:
            last = str(e)
            for p in (part, os.path.join(folder, name[:-3] + ".part")):
                if os.path.exists(p):
                    os.remove(p)
    return False, last


def main():
    ap = argparse.ArgumentParser(description="Download VEN1 RINEX (BKG) and GFZ orbits (NASA CDDIS).")
    ap.add_argument("--email", required=True, help="your email, used as anonymous password at NASA CDDIS")
    ap.add_argument("--start", default="2019-10-01")
    ap.add_argument("--end", default="2019-12-31")
    ap.add_argument("--dati", default="/cassini/dati")
    a = ap.parse_args()
    start, end = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)

    rinex_dir = os.path.join(a.dati, "rinex")
    os.makedirs(rinex_dir, exist_ok=True)
    print("1/2 VEN1 RINEX from BKG (https)")
    missing_rinex = []
    for d in days(start, end):
        doy = d.timetuple().tm_yday
        url = RINEX_URL.format(year=d.year, doy=doy)
        dest = os.path.join(rinex_dir, os.path.basename(url))
        if os.path.exists(dest):
            continue
        print(f"   {d} (day {doy:03d})")
        if not download(url, dest):
            missing_rinex.append(str(d))

    missing_orbit = []
    todo = {}
    for d in days(start, end):
        folder = os.path.join(a.dati, "orbits", str(d.year), "sp3")
        os.makedirs(folder, exist_ok=True)
        name = ORBIT_NAME.format(year=d.year, doy=d.timetuple().tm_yday)
        if not orbit_done(folder, name):
            todo.setdefault(d, folder)
    print("2/2 GFZ orbits from NASA CDDIS (FTP over TLS, anonymous with your email)")
    if todo:
        ftp = None
        try:
            ftp = cddis_connect(a.email)
        except ftplib.all_errors + (OSError,) as e:
            print(f"   cannot connect to NASA CDDIS ({e})")
        for d, folder in todo.items():
            name = ORBIT_NAME.format(year=d.year, doy=d.timetuple().tm_yday)
            if ftp is None:
                missing_orbit.append(str(d))
                continue
            print(f"   {d} (week {gps_week(d)})")
            ok, err = get_orbit(ftp, d, folder)
            if not ok:       # one new connection, then one more try
                try:
                    ftp.close()
                    ftp = cddis_connect(a.email)
                    ok, err = get_orbit(ftp, d, folder)
                except ftplib.all_errors + (OSError,) as e:
                    err = str(e)
            if not ok:
                print(f"   failed: {name} ({err})")
                missing_orbit.append(str(d))
        if ftp is not None:
            try:
                ftp.quit()
            except ftplib.all_errors + (OSError,):
                pass

    n = len([f for f in os.listdir(rinex_dir) if f.endswith(".crx.gz")])
    print()
    print(f"RINEX files in {rinex_dir}: {n}")
    print("Missing RINEX days: " + (", ".join(missing_rinex) if missing_rinex else "none"))
    print("Missing orbit days: " + (", ".join(missing_orbit) if missing_orbit else "none"))


if __name__ == "__main__":
    main()
