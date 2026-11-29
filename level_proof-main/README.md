# LevelProof – prototype

An independent check of a tide gauge. A second water level, measured from GNSS satellite
signals reflected by the water (GNSS-IR, with GPS, GLONASS and Galileo) at the EPN station
VEN1, is compared with the ISPRA tide gauge of Venezia – Punta della Salute (about 1.4 km away).
The level expected from the astronomical tide and the Copernicus Marine sea model helps to say
which source is not reliable, or "source uncertain". Everything is a **replay of archived data**
(October–December 2019): the engine receives each value only when it would have been available.

## Files

| File | What it does |
|---|---|
| `ambiente/Dockerfile`, `ambiente/vincoli.txt` | Recipe of the Docker image `levelproof` (all library versions fixed) |
| `pipeline/scarica.py` | Downloads the VEN1 RINEX files (BKG) and the GFZ orbits (NASA CDDIS). The only step with internet |
| `pipeline/prepara.py` | 7 steps without internet: checks the files, RINEX → SNR, gnssir, expected level, GNSS levels, settings, numbers |
| `levelproof/config.py` | Paths, station, gnssir options, periods, Italian local time (CET/CEST) |
| `levelproof/astro_tide.py` | Astronomical tide from the published harmonic constants |
| `levelproof/io_data.py` | Reads ISPRA, Copernicus (NetCDF) and gnssir results |
| `levelproof/prep.py` | Copernicus anomaly, GNSS levels, causal outlier filter, expected level |
| `levelproof/simulate.py` | Cases where the gauge readings become wrong (simulated on the gauge only) |
| `levelproof/engine.py` | The engine: one value every 10 min, only past data |
| `levelproof/evaluate.py` | Calibration (settings) and validation (numbers) |
| `app/app.py` | Streamlit dashboard (reads only `dati/prodotti`) |
| `tests/test_levelproof.py` | 13 checks |

## Periods

- Calibration (settings are chosen here only): 1–31 October 2019 (UTC).
- Validation (all numbers are measured here only): 1 November – 31 December 2019 (UTC).

## Folders

```
~/cassini/
  codice-prova/      this repository
  dati/              rinex/  orbits/2019/sp3/  ispra/  cmems/   (input data)
                     refl_code/  log/  prodotti/                (created by prepara.py)
```

## 1. Build the Docker image

```
docker build -t levelproof ~/cassini/codice-prova/ambiente
docker run --rm levelproof python -c "import h5py; print(h5py.__version__)"
```
The second command must print `3.16.0`.
On a laptop with an ARM processor (for example a Mac with Apple chip) add `--platform linux/amd64`
to `docker build` and to every `docker run` (CRX2RNX is an Intel/AMD program; it is slower).
On Windows, write the full path of your `cassini` folder in the `-v` option.

## 2. Get the data

**Tide gauge (by hand, in the browser).** https://www.venezia.isprambiente.it – station
"Venezia – Punta della Salute", tide level every 10 minutes, one month at a time (October,
November, December 2019), with the verification code. Put all the zip files in `dati/ispra/`
(any name ending in `.zip`). The file clock is local standard time (UTC+1) all year.

**Copernicus Marine (by hand, free account).** https://marine.copernicus.eu → Access data → subset.
Product `MEDSEA_MULTIYEAR_PHY_006_004`, dataset `cmems_mod_med_phy-ssh_my_4.2km_PT1H-m`,
variable `zos`, NetCDF, hourly, 2019-10-01 00:00 – 2019-12-31 23:00 UTC,
latitude 45.35–45.50, longitude 12.35–12.55. Check time and area before downloading
(2208 hours expected). Put the file in `dati/cmems/` (any name ending in `.nc`).

**RINEX and orbits (script, with internet, your own email).**
```
docker run --rm -v ~/cassini:/cassini levelproof python /cassini/codice-prova/pipeline/scarica.py --email YOUR_EMAIL
```
Your email is the anonymous password at NASA CDDIS; it is not saved anywhere.
Files already present are skipped.

## 3. The three commands

Prepare everything (no internet; the first time RINEX → SNR takes a while):
```
docker run --rm --network none -v ~/cassini:/cassini -w /cassini/codice-prova levelproof python pipeline/prepara.py --par 4
```
Add `--rapido` for validation tests every 6 h instead of 3 h (numbers change a little).

Run the 13 checks (no internet):
```
docker run --rm --network none -v ~/cassini:/cassini -w /cassini/codice-prova levelproof python -m unittest -v
```

Start the dashboard, then open http://localhost:8501:
```
docker run --rm -p 127.0.0.1:8501:8501 -v ~/cassini:/cassini -w /cassini/codice-prova/app levelproof streamlit run app.py --server.address 0.0.0.0 --server.port 8501
```
Stop it with Ctrl + C.

## 4. The demo

- **Guided demo**: one click, 5 steps on 12 November 2019 (real data, then readings 35 cm too low
  from 19:00, detection, switch of the operational level, event log). It can be repeated.
- **⟲ Restart**: back to the start of the day. **▶ Play** replays the chosen day and case.
- **Event log**: every change of decision or source, downloadable as `levelproof_event_log.csv`.
- **Numbers** tab: precision, false alarms, time to detect each case, smallest offset caught,
  what Galileo adds, closer to real time, quality of the operational value, where each setting comes from.
- **Data & credits** tab: data sources and licences.

## Limits

- One station (VEN1) and one month of calibration.
- Replay of archived data, not a live feed.
- During the peak of 12 November 2019 the GNSS station stopped recording: the operational value then
  follows the expected level and can be wrong by up to about 40 cm. This is shown, not hidden.
