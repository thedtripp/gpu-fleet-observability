# Incident: ECC black-hole node eats a 32-GPU training run

*Simulated incident. Scenario `incident`, seed 42. Every time, number and alert
below is from that deterministic run, so `python factory.py build gpu_fleet`
reproduces it exactly. Open the dashboard at `#t=60300` (16:45) to follow along.*

## Summary

At 16:00 GPU 3 on `gpu-node-21` started raising double-bit ECC errors (Xid 48).
For 21 minutes this did no visible harm: the GPU was idle. From 16:21 every job
placed on the node died within seconds, and each job's automatic retries were
placed straight back on it and died too. Jobs from tenant-alpha, tenant-bravo
and tenant-delta failed in runs of three (the original attempt plus two
retries). The worst case was a 32-GPU training run (`j03213`, tenant-alpha),
which used up all three attempts between 16:41 and 16:42. On-call cordoned the
node at 16:50 and job failures stopped. The node stayed cordoned until the GPU
was replaced at 18:30.

| | |
|---|---|
| Detection | `XidErrors` (critical) at 16:01, `JobFailureRatioHigh` (critical) at 16:34 |
| Customer impact | 14 failed job attempts across 3 tenants, including a 32-GPU training run (all 3 attempts). Peak failure ratio 17.8% |
| Mitigation | cordon `gpu-node-21` at 16:50 |
| Time to mitigate | 50 min from the first Xid, 28 min from the first job failure |
| Capacity cost | 8 GPUs unschedulable for 1 h 40 min (256 to 248) |

## Timeline

| Time | Signal | What happened |
|---|---|---|
| 16:00 | event | Xid 48 errors begin on `gpu-node-21` GPU 3 (injected fault, 120/h). |
| 16:01 | **XidErrors** fires | `node=gpu-node-21, xid=48`, at about 167/h on the Xid panel. No job holds GPU 3, so the failure ratio stays at 0. |
| 16:21 to 16:23 | first job failures | A tenant-alpha job and its two retries fail on the node, one after another. |
| 16:32 to 16:34 | more failures | The same thing happens to a tenant-bravo job and its retries, then to tenant-delta jobs. |
| 16:34 | **JobFailureRatioHigh** fires | `xid_48_ecc` reaches about 21 failures/h on the failures panel. |
| 16:41 | event | `j03213` (32-GPU training, tenant-alpha) fails with `xid_48_ecc`. |
| 16:42 | event | Retries `j03213-r1` and `j03213-r1-r2` fail the same way. The job is out of retries. |
| 16:45 | dashboard | Failure ratio 13.6%. In the Job placement view `gpu-node-21` is empty: the gang job's 32 GPUs were just released. |
| 16:50 | mitigation | `gpu-node-21` cordoned. Schedulable GPUs drop from 256 to 248. |
| 17:02 | JobFailureRatioHigh resolves | The 15-minute rate window drains. `xid_48_ecc` failures are 0 from 17:15 on. |
| 16:50 to 18:30 | XidErrors keeps firing | The hardware is still faulty. Cordoning protects jobs; it does not fix the GPU. |
| 18:30 | recovery | GPU replaced. Node uncordoned and back at 256 schedulable. |

## Dashboard evidence

![Golden signals at 16:45](screenshots/golden-signals.png)

* **Errors panel.** A red band from 16:34, peak 17.8%. The band ends 12 minutes
  after the cordon, which is about the length of the 15-minute rate window.
* **Xid errors by code.** Xid 48 jumps at 16:00, 21 minutes *before* any job
  failed. That gap is the window for an automated health check to cordon the
  node before a customer is hurt.
* **Failed attempts by reason.** `xid_48_ecc` is the only reason that moves.
  `user_error` stays at baseline, so this is not a bad batch of customer code.
* **Schedulable GPUs.** A step down to 248 at 16:50 and back up at 18:30. This
  is the price of the cordon.
* **Topology (Job placement).** `gpu-node-21` is the empty node in a busy rack-2.

![Topology, job placement at 16:45](screenshots/topology-placement.png)

## Root cause

1. **Hardware.** One GPU developed uncorrectable (double-bit) memory errors.
   Xid 48 means the driver has to kill the process using the GPU.
2. **Why it became a black hole.** The scheduler uses two-ended packing to
   reduce fragmentation (`sim/cluster.py`, `_place`). Partial-node jobs best-fit
   from node 0 upward. Whole-node and gang jobs take *empty* nodes from the top
   of the index range down. A failed job releases its GPUs at once, so the
   faulty node is empty again and is again among the first empty nodes the
   retry looks at. Nothing told the scheduler the node was unhealthy.
3. **Why detection lagged impact.** `XidErrors` fired at 16:01, but nothing
   acted on it. The alert was only a page, with no automated response.

## Fix

* **Done during the incident.** Cordon on Xid 48. Modeled as the `cordon` fault
  at 16:50 in `sim/scenarios.py`.
* **Follow-up 1: automate the cordon.** A health-check controller should cordon
  a node on its first Xid 48 or 79. In this run that would have happened at
  16:01, 20 minutes before the first job failed, and all 14 failures would have
  been avoided. The `ecc` scenario models this with a cordon at a fixed time,
  and its test checks that there are no ECC job failures from 30 minutes after
  the cordon onward (`tests/test_gpu_fleet.py::test_ecc_and_cordon`).
* **Follow-up 2: retry anti-affinity.** A retry should avoid the nodes its
  previous attempt ran on. That alone would have saved the second and third
  attempt of every job that hit the node: at least 8 of the 14 failures.
* **Follow-up 3: alert on failures concentrated in one place.** The failure
  ratio is fleet-wide, so one bad node is diluted by 31 healthy ones. A
  per-node failure counter would point at the node directly. It is left out of
  this adapter to keep the series count down; see README "Tradeoffs".

## Other faults in the same run (not written up)

* 09:00 to 11:00: tenant-foxtrot launches a fine-tuning sweep. **TenantOverQuota**
  fires at 09:38, peaking at 279 GPUs held back. The quota contains the flood,
  but the midday peak still pushes demand to 210% of capacity
  (**FleetOversubscribed**, 11:15).
* 13:00 to 15:30: cooling fault on `gpu-node-19`. Temperatures reach 99.5 °C and
  **GPUThermalThrottling** fires. The 16-GPU job `j02462` straddling the node
  runs at 55% speed on *all* of its GPUs, because a gang job is only as fast as
  its slowest member.
* 20:00 to 21:00: `gpu-node-04` falls off the bus (Xid 79). **NodeDown** fires,
  and its GPU series go stale (gaps, not zeros).
