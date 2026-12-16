"""Load profiles and fault scenarios for the GPU fleet.

Times are seconds from scenario start; the 24 h scenarios start at 00:00.
"""

from factory_core.adapter import Fault, Scenario

H = 3600
M = 60

DIURNAL = [(0, 0.80), (6 * H, 0.70), (10 * H, 1.05), (15 * H, 1.10), (20 * H, 0.90), (24 * H, 0.80)]


def scenarios() -> dict:
    return {
        "normal": Scenario(
            "normal",
            "24 h of ordinary diurnal load. No faults. Baseline for every alert: none should fire.",
            24 * H,
            DIURNAL,
        ),
        "surge": Scenario(
            "surge",
            "6 h: cluster-wide submission surge to 2.2x for two hours, then recovery.",
            6 * H,
            [(0, 0.9), (1 * H, 0.9), (1 * H + 10 * M, 2.2), (3 * H, 2.2), (3 * H + 10 * M, 0.9), (6 * H, 0.9)],
        ),
        "noisy_tenant": Scenario(
            "noisy_tenant",
            "6 h: tenant-foxtrot launches a fine-tuning sweep (fine-tune submissions x25) for two hours.",
            6 * H,
            [(0, 0.9)],
            [Fault("noisy_tenant", 1 * H, 3 * H, {"tenant": "foxtrot", "multiplier": 25, "kinds": ["finetune"]})],
        ),
        "node_failure": Scenario(
            "node_failure",
            "6 h: a rack loses power. rack-1 (nodes 8-15) falls off the bus for 90 minutes, then reboots.",
            6 * H,
            [(0, 0.9)],
            [Fault("node_failure", 2 * H, 3 * H + 30 * M, {"nodes": list(range(8, 16))})],
        ),
        "thermal": Scenario(
            "thermal",
            "6 h: cooling degrades on gpu-node-07 for 2.5 hours; GPUs there throttle and slow gang jobs.",
            6 * H,
            [(0, 0.9)],
            [Fault("thermal", 1 * H + 30 * M, 4 * H, {"nodes": [7], "extra_c": 30})],
        ),
        "ecc": Scenario(
            "ecc",
            "6 h: GPU 3 on gpu-node-21 starts throwing double-bit ECC errors (Xid 48); retried jobs keep landing "
            "back on it until it is cordoned at 3 h.",
            6 * H,
            [(0, 0.9)],
            [
                Fault("ecc", 1 * H, 5 * H, {"nodes": [21], "per_hour": 120, "gpu": 3}),
                Fault("cordon", 3 * H, 5 * H, {"nodes": [21], "reason": "Xid 48 health check"}),
            ],
        ),
        "incident": Scenario(
            "incident",
            "24 h day in the life: diurnal load, a noisy tenant at 09:00, a cooling fault at 13:00, "
            "an ECC black-hole node at 16:00 (cordoned 16:50), and a node dropping off the bus at 20:00.",
            24 * H,
            DIURNAL,
            [
                Fault("noisy_tenant", 9 * H, 11 * H, {"tenant": "foxtrot", "multiplier": 25, "kinds": ["finetune"]}),
                Fault("thermal", 13 * H, 15 * H + 30 * M, {"nodes": [19], "extra_c": 30}),
                Fault("ecc", 16 * H, 18 * H + 30 * M, {"nodes": [21], "per_hour": 120, "gpu": 3}),
                Fault("cordon", 16 * H + 50 * M, 18 * H + 30 * M,
                      {"nodes": [21], "reason": "on-call cordoned after Xid 48 alert",
                       "end_reason": "GPU replaced, burn-in passed"}),
                Fault("node_failure", 20 * H, 21 * H, {"nodes": [4]}),
            ],
        ),
    }
