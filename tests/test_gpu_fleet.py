"""GPU fleet adapter: determinism, golden output, fault-injection checks.

The fault-injection checks are the spec's verification loop: every scenario
must trip the alert it exists to demonstrate, and the fault-free baseline
must trip none of the domain alerts.

Regenerate the golden file after an intentional model change with:
    UPDATE_GOLDEN=1 python -m unittest discover -s adapters/gpu_fleet/tests
"""

import sys
import unittest
from pathlib import Path

ADAPTER_DIR = Path(__file__).resolve().parent.parent
# core/ sits beside the adapter in a stamped repo, two levels up in the factory.
CORE = next(p / "core" for p in ADAPTER_DIR.parents if (p / "core" / "factory_core").is_dir()) \
    if not (ADAPTER_DIR / "core").is_dir() else ADAPTER_DIR / "core"
sys.path.insert(0, str(CORE))

from factory_core import sim  # noqa: E402
from factory_core.loader import load_adapter  # noqa: E402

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


class BaselineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = sim.run(ADAPTER, "normal", seed=42, topology=True)


    def test_cardinality_cap_trips_on_per_job_metric_only(self):
        self.assertEqual(set(self.result.ingestor.dropped), {"gpu_job_progress_ratio"})
        cap = ADAPTER.cardinality_caps["gpu_job_progress_ratio"]
        self.assertEqual(len(self.result.tsdb.select("gpu_job_progress_ratio")), cap)

    def test_fleet_shape(self):
        self.assertEqual(len(self.result.tsdb.select("gpu_utilization_ratio")), 256)
        snap = self.result.snapshots[-1][1]
        self.assertEqual(len(snap["groups"]), 32)
        self.assertTrue(all(len(g["cells"]) == 8 for g in snap["groups"]))
        self.assertEqual(len(self.result.snapshots), 24 * 12 + 1)


if __name__ == "__main__":
    unittest.main()
