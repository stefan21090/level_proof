"""Checks of the prototype (python -m unittest -v). The last 3 are skipped if
pipeline/prepara.py has not been run yet."""
import inspect
import json
import os
import unittest

import numpy as np
import pandas as pd

from levelproof import config, engine, simulate

T0 = pd.Timestamp("2019-11-05 00:00")


def synthetic(seed=1):
    """3 days of gauge, expected level and GNSS (one value every 20 min, 4 cm noise)."""
    t = pd.date_range(T0, T0 + pd.Timedelta(days=3) - pd.Timedelta(minutes=10), freq="10min")
    h = np.asarray((t - T0) / pd.Timedelta(hours=1), float)
    true = 40 + 45 * np.sin(2 * np.pi * h / 12.42) + 15 * np.sin(2 * np.pi * h / 24)
    gauge = pd.Series(np.round(true), index=t, name="level_cm")
    model = pd.DataFrame({"t_utc": t, "expected_cm": true + 3})
    rng = np.random.default_rng(seed)
    te = pd.date_range(T0 + pd.Timedelta(minutes=3), t[-1], freq="20min")
    he = np.asarray((te - T0) / pd.Timedelta(hours=1), float)
    lev = 40 + 45 * np.sin(2 * np.pi * he / 12.42) + 15 * np.sin(2 * np.pi * he / 24) + rng.normal(0, 4, len(te))
    k = np.arange(len(te))
    const = np.array(["GPS", "GLONASS", "Galileo"])[k % 3]
    sat = np.where(k % 3 == 0, 1 + k % 31, np.where(k % 3 == 1, 101 + k % 23, 201 + k % 29))
    gnss = pd.DataFrame({"t_eff": te, "t_avail": te + pd.Timedelta(minutes=15), "level_cm": lev,
                         "constellation": const, "sat": sat, "accepted": True})
    return gauge, gnss, model


def params():
    return engine.Params(sigma_model_cm=6, band_cm=18, persist=2, min_n_cmp=3)


def run(gauge, gnss, model, start=None, end=None):
    start = start or T0 + pd.Timedelta(hours=3)
    end = end or gauge.index[-1] + pd.Timedelta(minutes=10)
    return engine.run(gauge, gnss, model, params(), start, end)


def products(name):
    return os.path.join(config.PRODOTTI, name)


HAVE_PRODUCTS = all(os.path.exists(products(n)) for n in ("gnss.csv", "params.json", "metrics.json"))


class TestEngine(unittest.TestCase):

    def test_01_engine_never_gets_the_case(self):
        self.assertEqual(list(inspect.signature(engine.Monitor.step).parameters), ["self", "t", "gauge"])
        self.assertEqual(list(inspect.signature(engine.run).parameters),
                         ["gauge", "gnss", "expected", "p", "t_start", "t_end"])

    def test_02_no_future_data(self):
        gauge, gnss, model = synthetic()
        cut = T0 + pd.Timedelta(days=1, hours=12)
        a = run(gauge, gnss, model)
        g2 = gauge.copy()
        g2[g2.index >= cut] += 50
        n2 = gnss.copy()
        n2.loc[n2["t_avail"] > cut, "level_cm"] -= 40
        b = run(g2, n2, model)
        pa, pb = a[a["t_utc"] < cut], b[b["t_utc"] < cut]
        pd.testing.assert_frame_equal(pa.reset_index(drop=True), pb.reset_index(drop=True))

    def test_03_clean_data_no_alarm(self):
        rows = run(*synthetic())
        self.assertEqual(int(rows["alert"].sum()), 0)
        self.assertGreater((rows["decision"] == "agree").mean(), 0.95)

    def test_04_low_case_detected(self):
        gauge, gnss, model = synthetic()
        t0 = T0 + pd.Timedelta(days=1, hours=7)
        rows = run(simulate.apply(gauge, "low", t0), gnss, model)
        self.assertFalse(rows[rows["t_utc"] < t0]["alert"].any())
        hit = rows[(rows["t_utc"] >= t0) & rows["alert"] & (rows["decision"] == "gauge_bad")]
        self.assertFalse(hit.empty)
        first = hit.iloc[0]
        self.assertLessEqual((first["t_utc"] - t0) / pd.Timedelta(minutes=1), 90)
        self.assertTrue(first["reason"])
        self.assertEqual(first["op_source"], "GNSS (VEN1)")

    def test_05_frozen_case_detected(self):
        gauge, gnss, model = synthetic()
        h = np.asarray((gauge.index - T0) / pd.Timedelta(hours=1), float)
        day2 = (h > 30) & (h < 42)
        t0 = gauge.index[day2][np.argmin(gauge.values[day2])]      # low tide: then the water rises
        rows = run(simulate.apply(gauge, "frozen", t0), gnss, model)
        hit = rows[(rows["t_utc"] >= t0) & rows["alert"] & (rows["decision"] == "gauge_bad")]
        self.assertFalse(hit.empty)
        self.assertTrue(hit["frozen"].any())

    def test_06_gnss_missing_is_declared(self):
        gauge, gnss, model = synthetic()
        gnss = gnss[gnss["t_eff"] < T0 + pd.Timedelta(days=1)]
        rows = run(gauge, gnss, model)
        late = rows[rows["t_utc"] >= T0 + pd.Timedelta(days=2)]
        self.assertTrue((late["gnss_status"] == "missing").all())
        self.assertTrue((late["decision"] == "unverified").all())
        self.assertTrue((late["op_source"] == "gauge").all())
        self.assertTrue((late["gnss_n"] == 0).all())

    def test_07_two_frequencies_count_as_one_pass(self):
        t = pd.Timestamp("2019-11-05 10:00")
        g = pd.DataFrame({"t_eff": [t, t + pd.Timedelta(minutes=2)],
                          "t_avail": [t + pd.Timedelta(minutes=15), t + pd.Timedelta(minutes=16)],
                          "level_cm": [40.0, 45.0], "constellation": ["Galileo", "Galileo"],
                          "sat": [205, 205], "accepted": [True, True]})
        p = engine.per_pass(g)
        self.assertEqual(len(p), 1)
        self.assertAlmostEqual(float(p["level_cm"].iloc[0]), 42.5)
        self.assertEqual(int(p["n_freq"].iloc[0]), 2)


class TestSimulateAndTime(unittest.TestCase):

    def test_08_simulate_changes_only_after_t0(self):
        gauge, _, _ = synthetic()
        before = gauge.copy()
        t0 = T0 + pd.Timedelta(days=1)
        for case in ("drift", "jump", "frozen", "low"):
            out = simulate.apply(gauge, case, t0)
            pd.testing.assert_series_equal(gauge, before)
            self.assertTrue((out[out.index < t0] == gauge[gauge.index < t0]).all())
            self.assertFalse((out[out.index >= t0] == gauge[gauge.index >= t0]).all())

    def test_09_case_none_changes_nothing(self):
        gauge, _, _ = synthetic()
        out = simulate.apply(gauge, "none", T0 + pd.Timedelta(days=1))
        pd.testing.assert_series_equal(out, gauge.astype(float))

    def test_10_cet_cest(self):
        self.assertEqual(config.to_local(pd.Timestamp("2019-10-26 12:00")), pd.Timestamp("2019-10-26 14:00"))
        self.assertEqual(config.to_local(pd.Timestamp("2019-10-28 12:00")), pd.Timestamp("2019-10-28 13:00"))
        self.assertEqual(config.zone_name(pd.Timestamp("2019-10-26 12:00")), "CEST")
        self.assertEqual(config.zone_name(pd.Timestamp("2019-11-12 18:00")), "CET")
        self.assertEqual(config.from_local(pd.Timestamp("2019-11-12 19:00")), pd.Timestamp("2019-11-12 18:00"))


@unittest.skipUnless(HAVE_PRODUCTS, "run pipeline/prepara.py first")
class TestProducts(unittest.TestCase):

    def test_11_files_are_coherent(self):
        g = pd.read_csv(products("gnss.csv"), parse_dates=["t_eff", "t_avail"])
        self.assertTrue((g["t_avail"] >= g["t_eff"]).all())

    def test_12_settings_complete_and_explained(self):
        with open(products("params.json")) as fh:
            p = json.load(fh)
        with open(products("provenance.json")) as fh:
            prov = json.load(fh)
        names = set(engine.Params().to_dict())
        self.assertEqual(set(p), names)
        self.assertEqual(set(prov), names)
        for v in prov.values():
            self.assertIn(v["origin"], ("calibration data", "design choice"))
            self.assertTrue(v["rule"])

    def test_13_periods_and_calibration_false_alarms(self):
        self.assertLessEqual(config.CAL[1], config.VAL[0])
        with open(products("metrics.json")) as fh:
            m = json.load(fh)
        self.assertEqual(m["false_alarms"]["cal"], 0)


if __name__ == "__main__":
    unittest.main()
