"""GPU fleet adapter: determinism, golden output, fault-injection checks.

The fault-injection checks are the spec's verification loop: every scenario
must trip the alert it exists to demonstrate, and the fault-free baseline
must trip none of the domain alerts.

Regenerate the golden file after an intentional model change with:
    UPDATE_GOLDEN=1 python -m unittest discover -s adapters/gpu_fleet/tests
"""

import hashlib
import json
import os
import sys
import unittest
from pathlib import Path

ADAPTER_DIR = Path(__file__).resolve().parent.parent
# core/ sits beside the adapter in a stamped repo, two levels up in the factory.
CORE = next(p / "core" for p in ADAPTER_DIR.parents if (p / "core" / "factory_core").is_dir()) \
    if not (ADAPTER_DIR / "core").is_dir() else ADAPTER_DIR / "core"
sys.path.insert(0, str(CORE))

from factory_core import alerts, sim  # noqa: E402
from factory_core.loader import load_adapter  # noqa: E402
from factory_core.promql import query_range  # noqa: E402

ADAPTER = load_adapter(ADAPTER_DIR)
GOLDEN = ADAPTER_DIR / "tests" / "golden" / "gpu_fleet_normal_2h.json"
META_ALERTS = {"CardinalityCapTripped"}  # pipeline health, not a domain fault

# scenario -> alerts that must fire (seed 42)
EXPECTED = {
    "surge": {"FleetOversubscribed", "QueueWaitP99High"},
    "noisy_tenant": {"TenantOverQuota"},
    "node_failure": {"NodeDown", "XidErrors"},
    "thermal": {"GPUThermalThrottling"},
    "ecc": {"XidErrors", "JobFailureRatioHigh"},
    "incident": {"TenantOverQuota", "GPUThermalThrottling", "XidErrors", "JobFailureRatioHigh", "NodeDown"},
}


def fired(run):
    return alerts.evaluate_all(ADAPTER.alert_rules(), run.tsdb, 0, run.end)


def golden_digest(run):
    """Aggregated golden-signal values at 10-minute resolution."""
    out = {}
    for panel in ADAPTER.panels():
        for q in panel.queries:
            res = query_range(run.tsdb, q.expr, 0, run.end, 600)
            for s in res["series"]:
                key = f"{panel.id}|{q.label}|{json.dumps(s['labels'], sort_keys=True)}"
                out[key] = [None if v is None else round(v, 6) for v in s["values"]]
    return out


class DeterminismTest(unittest.TestCase):
    def test_same_seed_same_output(self):
        a = sim.run(ADAPTER, "normal", seed=7, duration_s=1800, topology=False)
        b = sim.run(ADAPTER, "normal", seed=7, duration_s=1800, topology=False)
        self.assertEqual(golden_digest(a), golden_digest(b))
        c = sim.run(ADAPTER, "normal", seed=8, duration_s=1800, topology=False)
        self.assertNotEqual(golden_digest(a), golden_digest(c))

    def test_golden_output(self):
        run = sim.run(ADAPTER, "normal", seed=42, duration_s=7200, topology=False)
        digest = golden_digest(run)
        if os.environ.get("UPDATE_GOLDEN"):
            GOLDEN.parent.mkdir(exist_ok=True)
            GOLDEN.write_text(json.dumps(digest, indent=1, sort_keys=True))
        expected = json.loads(GOLDEN.read_text())
        self.assertEqual(sorted(expected), sorted(digest))
        for key in expected:
            self.assertEqual(expected[key], digest[key], key)
        h = hashlib.sha256(json.dumps(digest, sort_keys=True).encode()).hexdigest()
        self.assertEqual(len(h), 64)


class BaselineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = sim.run(ADAPTER, "normal", seed=42, topology=True)

    def test_no_domain_alerts_in_normal_day(self):
        domain = [a for a in fired(self.result) if a["alert"] not in META_ALERTS]
        self.assertEqual(domain, [], [f"{a['alert']} @ {a['start'] / 3600:.2f}h" for a in domain])

    def test_per_job_label_stays_under_budget_on_a_normal_day(self):
        self.assertEqual(self.result.ingestor.dropped, {})

    def test_fleet_shape(self):
        self.assertEqual(len(self.result.tsdb.select("gpu_utilization_ratio")), 256)
        snap = self.result.snapshots[-1][1]
        self.assertEqual(len(snap["groups"]), 32)
        self.assertTrue(all(len(g["cells"]) == 8 for g in snap["groups"]))
        self.assertEqual(len(self.result.snapshots), 24 * 12 + 1)

    def test_utilization_plausible(self):
        res = query_range(self.result.tsdb, ADAPTER.panels()[2].queries[1].expr, 0, self.result.end, 600)
        vals = [v for v in res["series"][0]["values"] if v is not None]
        mean = sum(vals) / len(vals)
        self.assertTrue(0.5 < mean < 0.9, mean)


class FaultInjectionTest(unittest.TestCase):
    def check(self, scenario):
        run = sim.run(ADAPTER, scenario, seed=42, topology=False)
        names = {a["alert"] for a in fired(run)}
        missing = EXPECTED[scenario] - names
        self.assertFalse(missing, f"{scenario}: expected {sorted(EXPECTED[scenario])}, got {sorted(names)}")
        return run

    def test_surge(self):
        self.check("surge")

    def test_noisy_tenant(self):
        run = self.check("noisy_tenant")
        quota = [a for a in fired(run) if a["alert"] == "TenantOverQuota"]
        self.assertEqual({a["labels"]["tenant"] for a in quota}, {"foxtrot"})

    def test_node_failure(self):
        run = self.check("node_failure")
        down = {a["labels"]["node"] for a in fired(run) if a["alert"] == "NodeDown"}
        self.assertEqual(down, {f"gpu-node-{i:02d}" for i in range(8, 16)})
        # Down nodes stop exporting: their GPU series go stale (gaps), not zero.
        res = query_range(run.tsdb, 'gpu_utilization_ratio{node="gpu-node-08"}', 9000, 9000, 60)
        self.assertTrue(all(s["values"] == [None] for s in res["series"]))

    def test_thermal(self):
        run = self.check("thermal")
        nodes = {a["labels"]["node"] for a in fired(run) if a["alert"] == "GPUThermalThrottling"}
        self.assertEqual(nodes, {"gpu-node-07"})

    def test_ecc_and_cordon(self):
        run = self.check("ecc")
        # Cordon at 3 h stops the black hole: no ECC job failures from 30 min after it.
        res = query_range(run.tsdb, 'sum(increase(gpu_jobs_failed_total{reason="xid_48_ecc"}[30m]))',
                          3 * 3600 + 3600, 5 * 3600, 600)
        self.assertTrue(all(v == 0 for v in res["series"][0]["values"]), res["series"][0]["values"])

    def test_incident(self):
        run = self.check("incident")
        # The noisy tenant's extra jobs push the per-job metric over its budget, and only that one.
        self.assertEqual(set(run.ingestor.dropped), {"gpu_job_progress_ratio"})
        tripped = {a["labels"]["metric"] for a in fired(run) if a["alert"] == "CardinalityCapTripped"}
        self.assertEqual(tripped, {"gpu_job_progress_ratio"})


if __name__ == "__main__":
    unittest.main()
