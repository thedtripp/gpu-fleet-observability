# Reading the dashboard

Live: **https://thedtripp.github.io/gpu-fleet-observability/**

The page replays one simulated 24-hour day (the `incident` scenario, seed 42)
on a 256-GPU cluster: 32 nodes of 8 GPUs, in 4 racks, shared by 6 tenants.
Everything on it is computed at build time by the pipeline in this repo, from
the simulator's metrics, through ingestion and storage, to PromQL-subset
queries and alert evaluation. The page itself is static: one `data.json` plus
vanilla JS and SVG, with no backend.

All data is simulated. See [Simulated vs real](../README.md#simulated-vs-real).

![Golden signals](screenshots/golden-signals.png)

## The one control that matters: the time cursor

Every part of the page shows the cluster **at one moment**, the time cursor.

* **Drag the slider** in the sticky bar, or **click any chart**, to move it.
* **Play** steps through the day in 5-minute jumps.
* **Click a timeline row** to jump to that event.
* The URL keeps the cursor as `#t=<seconds since midnight>`, so any moment can
  be shared as a link (see the [tour](#a-five-stop-tour) below).

On first load, the cursor sits 10 minutes after the first critical alert
(about 16:11, during the ECC incident), so the page opens on something
happening.

## Top of the page

* **Provenance line.** Scenario, seed, scrape interval, build date and core
  version. The same inputs always produce the same page.
* **Alert banner.** The alerts firing at the cursor, critical first. Hover a
  chip for the rule's summary. Green "No alerts firing" means a quiet moment.
* **Headline numbers.** Totals for the whole day: GPUs, jobs completed (with
  failed attempts), and GPU-hours delivered as a share of capacity.

## Golden signals

The four standard signals, given a GPU-cluster meaning:

| Chart | Read it as | Alerts drawn on it |
|---|---|---|
| **Job throughput** | Jobs completed and submitted per minute. Submitted well above completed means a queue is building. | — |
| **Queue wait** | p50 and p99 time from submit to start, for jobs waiting on *capacity*. Time held back by a tenant's own quota is excluded, so one tenant's sweep doesn't look like a cluster-wide slowdown. | QueueWaitP99High |
| **GPU saturation** | *Demand / schedulable*: allocated GPUs plus GPUs queued for capacity, over GPUs that can take work. Above 1.0 means more work than room. *Allocated / schedulable* is how full the fleet is. *Mean SM utilization* is how hard the allocated GPUs are working. | FleetOversubscribed, NodeDown, GPUThermalThrottling |
| **Job failure ratio** | Failed attempts / (failed + completed), over a 15-minute window. | JobFailureRatioHigh, XidErrors |

How to read the marks:

* **Shaded bands** are intervals when an alert on that chart was firing.
  Red is critical, amber is warning.
* **Dashed horizontal lines** are alert thresholds.
* **Gaps** in a line mean there was no data, never zero. When a node goes
  down, its series stop rather than drop to 0.
* Hover a chart for exact values. **Table view** under each chart gives the
  same numbers every 30 minutes, for screen readers or copying.

## Topology

One cell per GPU, one block per node, grouped by rack. The buttons choose what
colour means:

* **Utilization.** SM utilization, light (idle) to dark (busy).
* **Temperature.** Light to dark orange. **▲** marks a GPU at or above 87 °C,
  the throttle point. A throttled GPU runs at 55% speed, and a multi-node
  "gang" job runs at its slowest GPU's speed.
* **Job placement.** Colour = tenant. **Hover a GPU** to highlight every other
  GPU running the same job. This shows how a 32-GPU training run spans 4
  whole nodes, and how small jobs pack into partial nodes.

A chip on a node's top edge shows when it isn't healthy: ▲ **Throttling**,
⊘ **Cordoned** (no new jobs placed) or ✕ **Down** (cells greyed, no data). Hovering a cell shows its node,
utilization, temperature, memory, job and tenant at the cursor. The topology
is snapshotted every 5 minutes, so it moves in 5-minute steps.

![Topology during the thermal fault](screenshots/topology-thermal.png)

## Incident timeline

Every injected fault, its effects, the mitigations, and every alert that fired,
in time order. Each alert row gives how long it fired and its peak value. The
row nearest before the cursor is highlighted. The timeline mixes **causes**
(fault, load, mitigation, recovery, written by the scenario) with **evidence**
(alerts, computed by the pipeline). It never shows a cause the pipeline didn't
surface on its own.

## Breakdowns

Small charts that answer "which one?" once a golden signal moves:

| Chart | Answers |
|---|---|
| GPUs allocated by tenant | Who holds the fleet right now |
| Queued GPUs by tenant | Who is waiting, for capacity or quota |
| GPUs held back by quota | Who is over their quota (TenantOverQuota is drawn here) |
| Failed attempts by reason | Xid 48 ECC, Xid 79 node loss, or user error |
| Hottest GPU | Peak temperature anywhere in the fleet |
| Xid errors by code | Hardware error rate per Xid code |
| Schedulable GPUs | Capacity after cordons and down nodes |

## Pipeline health and measured numbers

The pipeline monitoring itself:

* **Stored series.** How many time series the store holds.
* **Samples dropped by cardinality cap.** Each metric has a budget of label
  combinations. `gpu_job_progress_ratio{job=...}` gets a new series per job,
  so it is deliberately capped at 250. A job leaves the budget an hour after
  its last sample. The noisy tenant's extra jobs fill the budget from about
  12:05 to 12:55. In that window new jobs' progress series are dropped and
  counted, and the `CardinalityCapTripped` meta-alert fires. The demo shows that an unbounded
  label is caught and costs a known amount, instead of growing memory forever.
* **Measured numbers.** Real benchmarks from the CI machine that built this
  page: ingestion samples/s, and query latency p50/p99 for every panel and
  alert query. They change slightly between builds.

## A five-stop tour

| Link | What to look for |
|---|---|
| [10:00, noisy tenant](https://thedtripp.github.io/gpu-fleet-observability/#t=36000) | foxtrot floods the queue with fine-tunes. *GPUs held back by quota* climbs and **TenantOverQuota** fires. QueueWaitP99High never fires: quota time is excluded from queue wait, so the sweep shows up as a quota problem, not a cluster-wide slowdown. |
| [12:30, cardinality cap](https://thedtripp.github.io/gpu-fleet-observability/#t=45000) | Bottom of the page: the drop counter goes up and **CardinalityCapTripped** fires. |
| [13:30, cooling fault](https://thedtripp.github.io/gpu-fleet-observability/#t=48600) | Switch topology to **Temperature**: node 19 is covered in ▲. **GPUThermalThrottling** fires, and a 16-GPU job crawls at 55% because of one node. |
| [16:45, ECC black hole](https://thedtripp.github.io/gpu-fleet-observability/#t=60300) | A bad GPU on node 21 kills a 32-GPU run, and its retries land back on it. **XidErrors** and **JobFailureRatioHigh** fire. At 16:50 the node is cordoned, and new jobs stop landing on it. Full write-up: [incident.md](incident.md). |
| [20:10, node off the bus](https://thedtripp.github.io/gpu-fleet-observability/#t=72600) | Node 4 shows ✕ Down, with greyed cells and no data. **NodeDown** fires, and *Schedulable GPUs* drops by 8. |

## Dark mode

The button at top right switches theme. It follows your OS setting by default.
Colour ramps flip in dark mode, so "near zero" always blends into the
background.

![Dark mode](screenshots/dark-mode.png)

## Building it yourself

```bash
python run.py build                # simulate, measure, write site/
python -m http.server -d site      # http://localhost:8000
```

`python run.py serve` serves the same page plus a live query API. See
[query-language.md](query-language.md).
