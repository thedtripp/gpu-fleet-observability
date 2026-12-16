"""Unit tests for factory_core: storage tiers, ingestion caps, query engine, alerts."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from factory_core.ingest import Ingestor  # noqa: E402
from factory_core.metrics import Registry  # noqa: E402
from factory_core.tsdb import TSDB, RingBuffer, TierSpec  # noqa: E402


class RingBufferTest(unittest.TestCase):
    def test_grows_then_wraps_keeping_newest(self):
        rb = RingBuffer(4)
        for t in range(10):
            rb.append(t, float(t))
        self.assertEqual(len(rb), 4)
        self.assertEqual(rb.oldest(), 6)
        self.assertEqual(rb.range(0, 100), ([6, 7, 8, 9], [6.0, 7.0, 8.0, 9.0]))
        self.assertEqual(rb.range(7, 8), ([7, 8], [7.0, 8.0]))

    def test_range_before_full(self):
        rb = RingBuffer(10)
        for t in (0, 10, 20):
            rb.append(t, 1.0)
        self.assertEqual(rb.range(5, 20)[0], [10, 20])


class TsdbTest(unittest.TestCase):
    def setUp(self):
        self.db = TSDB()
        for t in range(0, 3600 * 3 + 1, 10):
            self.db.append("g", (("k", "a"),), "gauge", t, float(t % 60))  # 0..50 sawtooth
            self.db.append("c", (), "counter", t, float(t))

    def test_gauge_rollup_is_bucket_mean(self):
        s = self.db.select("g")[0]
        ts, vs = s.tier_range(1, 0, 3600)
        self.assertEqual(vs[0], 25.0)  # mean of 0,10,...,50
        self.assertEqual(ts[0], 50)  # stamped at last sample in bucket

    def test_counter_rollup_is_last_value(self):
        s = self.db.select("c")[0]
        ts, vs = s.tier_range(1, 0, 600)
        self.assertEqual(list(zip(ts, vs))[:2], [(50, 50.0), (110, 110.0)])

    def test_hour_tier_and_open_bucket_visible(self):
        s = self.db.select("c")[0]
        ts, vs = s.tier_range(2, 0, 10**9)
        self.assertEqual(ts, [3590, 7190, 10790, 10800])  # 3 closed buckets + open one

    def test_tier_choice(self):
        self.assertEqual(self.db.choose_tier(0, 10), 0)
        self.assertEqual(self.db.choose_tier(0, 60), 1)
        self.assertEqual(self.db.choose_tier(0, 3600), 2)

    def test_tier_falls_back_when_raw_retention_exceeded(self):
        db = TSDB(tiers=(TierSpec("raw", 10, 600), TierSpec("1m", 60, 86400)))
        for t in range(0, 7200, 10):
            db.append("x", (), "gauge", t, 1.0)
        self.assertEqual(db.choose_tier(0, 10), 1)  # raw only holds the last 10 min
        self.assertEqual(db.choose_tier(7200 - 300, 10), 0)


class IngestTest(unittest.TestCase):
    def test_cardinality_cap_drops_new_label_sets_only(self):
        db = TSDB()
        ing = Ingestor(db, lambda n: "gauge", default_cap=3)
        for t in (0, 10):
            ing.ingest(t, [("m", (("id", str(i)),), 1.0) for i in range(5)])
        self.assertEqual(len(db.select("m")), 3)
        self.assertEqual(ing.dropped, {"m": 4})  # 2 extra label sets x 2 scrapes
        drop = db.select("factory_ingest_dropped_samples_total")[0]
        self.assertEqual(drop.raw.range(0, 10)[1], [2.0, 4.0])

    def test_histogram_buckets_share_one_budget(self):
        reg = Registry()
        h = reg.histogram("lat", "x", ("route",), buckets=(1, 2))
        for r in ("a", "b"):
            h.observe(0.5, r)
        db = TSDB()
        ing = Ingestor(db, reg.kind_of, default_cap=1)
        ing.ingest(0, reg.collect())
        routes = {dict(s.labels).get("route") for n in db.by_name for s in db.by_name[n] if n.startswith("lat")}
        self.assertEqual(routes, {"a"})  # all of route=a's buckets kept, route=b dropped


class MetricsTest(unittest.TestCase):
    def test_histogram_is_cumulative_and_exposition_parses(self):
        reg = Registry()
        h = reg.histogram("wait_seconds", "help", ("kind",), buckets=(1, 5))
        for v in (0.5, 3, 3, 100):
            h.observe(v, "x")
        samples = {(n, dict(l).get("le")): v for n, l, v in reg.collect()}
        self.assertEqual(samples[("wait_seconds_bucket", "1")], 1)
        self.assertEqual(samples[("wait_seconds_bucket", "5")], 3)
        self.assertEqual(samples[("wait_seconds_bucket", "+Inf")], 4)
        self.assertEqual(samples[("wait_seconds_count", None)], 4)
        text = reg.exposition()
        self.assertIn('# TYPE wait_seconds histogram', text)
        self.assertIn('wait_seconds_bucket{kind="x",le="+Inf"} 4', text)
        self.assertEqual(reg.kind_of("wait_seconds_bucket"), "counter")

    def test_counter_rejects_negative(self):
        c = Registry().counter("c", "h")
        with self.assertRaises(ValueError):
            c.inc(amount=-1)


if __name__ == "__main__":
    unittest.main()
