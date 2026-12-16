"""Unit tests for factory_core: storage tiers, ingestion caps, query engine, alerts."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from factory_core.metrics import Registry  # noqa: E402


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
