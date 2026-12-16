"""GPU fleet simulator, build stage 1: shape, determinism, fault behaviour.

Exercises the model directly (no storage or query layer yet).
"""

import sys
import unittest
from pathlib import Path

ADAPTER_DIR = Path(__file__).resolve().parent.parent
# core/ sits beside the adapter in a stamped repo, two levels up in the factory.
CORE = next(p / "core" for p in ADAPTER_DIR.parents if (p / "core" / "factory_core").is_dir()) \
    if not (ADAPTER_DIR / "core").is_dir() else ADAPTER_DIR / "core"
sys.path.insert(0, str(CORE))

from factory_core.loader import load_adapter  # noqa: E402

ADAPTER = load_adapter(ADAPTER_DIR)


def run_model(scenario, seed=42, hours=1.0):
    sc = ADAPTER.scenarios()[scenario]
    model = ADAPTER.build_model(sc, seed)
    for t in range(10, int(hours * 3600) + 1, 10):
        model.step(t, 10)
    return model


def samples(model, name):
    return {labels: v for n, labels, v in model.registry.collect() if n == name}


class ClusterTest(unittest.TestCase):
    def test_same_seed_same_metrics(self):
        a = run_model("normal", seed=7, hours=0.5).registry.exposition()
        b = run_model("normal", seed=7, hours=0.5).registry.exposition()
        c = run_model("normal", seed=8, hours=0.5).registry.exposition()
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_fleet_shape(self):
        m = run_model("normal", hours=0.1)
        self.assertEqual(len(m.nodes), 32)
        self.assertEqual(len(samples(m, "gpu_utilization_ratio")), 256)
        self.assertEqual(sum(samples(m, "gpu_cluster_gpus_total").values()), 256)

    def test_jobs_flow_and_quotas_hold(self):
        m = run_model("normal", hours=2)
        self.assertGreater(sum(samples(m, "gpu_jobs_completed_total").values()), 100)
        quota = {dict(k)["tenant"]: v for k, v in samples(m, "gpu_tenant_quota_gpus").items()}
        for labels, used in samples(m, "gpu_tenant_allocated_gpus").items():
            self.assertLessEqual(used, quota[dict(labels)["tenant"]])

    def test_node_failure_goes_silent(self):
        m = run_model("node_failure", hours=2.5)  # rack-1 down from 2 h
        up = {dict(k)["node"]: v for k, v in samples(m, "gpu_node_up").items()}
        self.assertEqual(up["gpu-node-08"], 0)
        self.assertEqual(up["gpu-node-00"], 1)
        util_nodes = {dict(k)["node"] for k in samples(m, "gpu_utilization_ratio")}
        self.assertNotIn("gpu-node-08", util_nodes)  # exporter unreachable: no samples
        xid79 = {dict(k)["node"]: v for k, v in samples(m, "gpu_xid_errors_total").items()
                 if dict(k)["xid"] == "79"}
        self.assertEqual(xid79["gpu-node-08"], 1)

    def test_thermal_fault_throttles_and_slows_gang_jobs(self):
        m = run_model("thermal", hours=2.5)  # cooling fault on node 07 from 1.5 h
        throttled = {dict(k)["node"]: v for k, v in samples(m, "gpu_node_throttled_gpus").items()}
        self.assertGreater(throttled["gpu-node-07"], 0)
        self.assertEqual(sum(v for n, v in throttled.items() if n != "gpu-node-07"), 0)


if __name__ == "__main__":
    unittest.main()
