# GPU Fleet Observability

**Independent project, built December 2026. All data is simulated.** Not
affiliated with, or built for, any employer or GPU cloud provider.

A deterministic simulator of a 256-GPU multi-tenant training cluster, watched
by a from-scratch observability pipeline: Prometheus-style instrumentation,
ingestion with per-metric label-cardinality caps, tiered ring-buffer storage, a
PromQL-subset query engine, threshold alerting, and a static dashboard with a
golden-signals view, a GPU topology heatmap and an incident timeline.

* **Live dashboard: https://thedtripp.github.io/gpu-fleet-observability/**.
  The guide to reading it, with a five-stop tour of the day, is
  [docs/dashboard.md](docs/dashboard.md).
* Querying the data (PromQL subset, CLI, HTTP API, recipes):
  [docs/query-language.md](docs/query-language.md).
* Worked incident: [docs/incident.md](docs/incident.md). An ECC "black-hole"
  node kills a 32-GPU training run and its retries.

![Golden signals during the ECC incident](docs/screenshots/golden-signals.png)

## The problem

A shared GPU cluster fails in ways a plain CPU fleet does not:

* **Gang jobs.** A 32-GPU training job needs 4 whole nodes at the same time,
  and it runs only as fast as its slowest GPU. One overheating GPU slows down
  31 others.
* **Fragmentation.** Small jobs scattered across nodes can leave 60 GPUs free
  without a single empty node, so a large job waits anyway.
* **Hardware errors.** NVIDIA Xid errors (48: double-bit ECC, 79: GPU fell off
  the bus) kill jobs. Retries can land straight back on the same bad GPU.
* **Tenants.** One tenant's hyperparameter sweep should not starve everyone
  else.

The four golden signals mean something specific here:

| Signal | What this adapter measures | Query |
|---|---|---|
| Throughput | jobs completed / submitted per minute | `sum(rate(gpu_jobs_completed_total[15m])) * 60` |
| Latency | scheduler queue wait p50 / p99 (time waiting for capacity) | `histogram_quantile(0.99, sum by (le) (rate(gpu_job_queue_wait_seconds_bucket[15m])))` |
| Saturation | demand vs capacity, allocation, SM utilization | `(sum(gpu_node_allocated_gpus) + sum(gpu_scheduler_queued_gpus{reason="capacity"})) / sum(gpu_cluster_schedulable_gpus)` |
| Errors | failed job attempts / all finished attempts | `sum(rate(gpu_jobs_failed_total[15m])) / (failed + completed)` |

## Architecture

```mermaid
flowchart LR
  subgraph adapter["adapter (this repo's domain code)"]
    SIM["sim/cluster.py<br/>32 nodes x 8 GPUs, 6 tenants<br/>gang scheduler, quotas<br/>thermal model, Xid faults"]
    SC["sim/scenarios.py<br/>load profiles + fault timelines"]
    AD["adapter/<br/>metric budgets, panels,<br/>alert rules, topology view"]
  end
  subgraph core["core/ (vendored factory core, version pinned)"]
    REG["metrics.py<br/>Counter / Gauge / Histogram"]
    ING["ingest.py<br/>cardinality caps,<br/>drop counters"]
    TSDB["tsdb.py<br/>raw 10s / 1m / 1h<br/>ring buffers"]
    Q["promql.py<br/>parser + range evaluator"]
    AL["alerts.py<br/>for-duration rules"]
    EX["export.py + dashboard/<br/>static site"]
    API["server.py<br/>/api/v1/query_range, /metrics"]
  end
  SC --> SIM --> REG -- "scrape every 10 s" --> ING --> TSDB --> Q
  AD --> Q
  Q --> AL --> EX
  Q --> EX
  Q --> API
```

The simulator steps every 10 s of simulated time. After each step the registry
is scraped into the ingestor, like a Prometheus scrape of a DCGM-style
exporter. Everything after that point is the generic factory core.

### The simulated cluster (`sim/cluster.py`)

* **Hardware:** 4 racks x 8 nodes x 8 GPUs (80 GB). Each GPU tracks utilization,
  memory and temperature. Temperature follows a first-order thermal lag toward a
  target set by load, node ambient and cooling faults. GPUs throttle to 55%
  clock at 87 °C and recover below 82 °C (hysteresis).
* **Workload:** 6 tenants submit three job kinds as Poisson arrivals: training
  (8/16/32 GPUs, ~1 h), fine-tune (1 to 8 GPUs, ~25 min) and inference batch
  (1 to 2 GPUs, ~5 min). Runtimes are lognormal, and load follows a diurnal
  curve. The cluster is warmed up for 6 simulated hours before t=0, so every
  scenario starts in steady state.
* **Scheduler:**
  * FIFO with backfill.
  * Two-ended packing to limit fragmentation: partial-node jobs best-fit from
    node 0 up, while whole-node and gang jobs take empty nodes from the top
    down.
  * A job that has waited 15 min for capacity gets a node reservation (at most
    2 at once), so backfill cannot starve large gang jobs.
  * Per-tenant GPU quotas (oversubscribed: they sum to 520 of 256 GPUs).
    Over-quota work waits with pending reason `quota` and blocks no one else.
* **Failures:**
  * User errors (0.6% of non-training jobs).
  * Xid 48 on a specific GPU, which kills whatever job holds it.
  * Xid 79 / node loss, which kills every job on the node. Its exporter goes
    silent, so its series show gaps.
  * Failed training and fine-tune jobs retry up to twice from their last
    30-minute checkpoint.

### Metrics (`adapter/__init__.py` budgets, `sim/cluster.py` definitions)

| Metric | Type | Labels | Series |
|---|---|---|---|
| `gpu_utilization_ratio`, `gpu_memory_used_ratio`, `gpu_temperature_celsius` | gauge | node, gpu | 256 each, cap 512 |
| `gpu_node_up`, `gpu_node_allocated_gpus`, `gpu_node_throttled_gpus` | gauge | node | 32 each |
| `gpu_xid_errors_total` | counter | node, xid | 64 (pre-initialized at 0 so the first error shows up in `rate()`) |
| `gpu_jobs_submitted_total`, `gpu_jobs_completed_total` | counter | tenant, kind | 18 each |
| `gpu_jobs_failed_total` | counter | tenant, reason | 18 |
| `gpu_job_queue_wait_seconds` | histogram | kind | 3 x (11 buckets + sum + count) |
| `gpu_scheduler_queue_depth`, `gpu_tenant_allocated_gpus`, `gpu_tenant_quota_gpus` | gauge | tenant | 6 each |
| `gpu_scheduler_queued_gpus` | gauge | tenant, reason | 12 |
| `gpu_tenant_gpu_seconds_total` | counter | tenant | 6 (accounting) |
| `gpu_cluster_schedulable_gpus`, `gpu_cluster_gpus_total` | gauge | | 1 each |
| `gpu_job_progress_ratio` | gauge | **job** | unbounded. **Cap 250**: the deliberate cardinality-cap demo |

The per-job metric is the classic mistake: a job id as a label. In a 24 h run
about 4,000 jobs pass through, and a job leaves the budget an hour after its
last sample. A normal day stays under 250. On the incident day the noisy
tenant's extra jobs fill the budget from about 12:05 to 12:55. In that window
the ingestor drops new job series and counts them in
`factory_ingest_dropped_samples_total{metric="gpu_job_progress_ratio"}`. The
`CardinalityCapTripped` alert fires and the drop rate shows on the dashboard.
Existing series keep flowing.

### Scenarios and the alerts each one must trip

Checked by `tests/test_gpu_fleet.py` (seed 42). The `normal` day must trip no
domain alert. Seeds 1, 2 and 3 were also checked by hand during calibration.

| Scenario | Fault | Alerts it must fire |
|---|---|---|
| `normal` | none, 24 h diurnal | none |
| `surge` | submissions x2.2 for 2 h | `FleetOversubscribed`, `QueueWaitP99High` |
| `noisy_tenant` | tenant-foxtrot fine-tune sweep x25 | `TenantOverQuota{tenant="foxtrot"}` only |
| `node_failure` | rack-1 (8 nodes) loses power for 90 min | `NodeDown` x8, `XidErrors` (79) |
| `thermal` | cooling fault on gpu-node-07 | `GPUThermalThrottling{node="gpu-node-07"}` |
| `ecc` | Xid 48 on one GPU, cordoned after 2 h | `XidErrors`, `JobFailureRatioHigh`; no ECC failures once cordoned |
| `incident` | all of the above in one 24 h day (the dashboard) | see [docs/incident.md](docs/incident.md) |

Alert rules (`adapter/__init__.py`): `FleetOversubscribed` (demand > 180%,
15 min), `TenantOverQuota` (> 48 GPUs held by quota, 10 min),
`QueueWaitP99High` (p99 > 60 min, 15 min), `JobFailureRatioHigh` (> 6%, 10 min),
`XidErrors` (any), `NodeDown` (2 min), `GPUThermalThrottling` (5 min),
`CardinalityCapTripped` (any drop).

## Measured numbers

Measured on a 4-vCPU Intel Xeon @ 2.30 GHz cloud container, single-threaded
CPython 3.13, in three consecutive builds. Every build re-measures these and
prints them on the dashboard.

| What | Result |
|---|---|
| Simulated | 24 h, 256 GPUs, 8,641 scrapes at 10 s |
| Samples ingested (incident run) | 9.44 M (4.5 K dropped by the cardinality cap) |
| Stored series | 4,590 |
| Points held across all tiers | 11.1 M (~177 MB at 16 B/point) |
| End-to-end (simulate + scrape + ingest + store) | ~25 s wall, ~370 K samples/s |
| Ingestion + storage only (`bench_ingest`) | 0.91 to 1.07 M samples/s |
| Query latency, 24 h range at 60 s step (125 queries: every panel and alert) | p50 ~10 ms, **p99 72 to 79 ms** |
| Query latency, last hour at 10 s step (raw tier) | p50 ~2.7 ms, **p99 17 to 19 ms** |

**Latency budget:** p99 under 100 ms for a full-day dashboard query and under
25 ms for a last-hour raw query. Both are met with margin. Reproduce with
`python run.py bench`.

## Tradeoffs

* **Storage tiers.** Raw 10 s for 7 days, 1 min for 30 days, 1 h for 13 months,
  each a fixed ring buffer, so memory per series is bounded. Rollups are
  computed on write: no compaction job, at the cost of 3 appends per sample.
  Gauge rollups keep the **mean**, so a spike shorter than the bucket is
  smoothed out of the 1 h tier. Keeping min/max as well would double rollup
  memory; the raw tier covers recent spikes. Counter rollups keep the last
  value, so `rate()` still works on any tier. The query planner picks the
  coarsest tier whose resolution is no larger than the step and whose
  retention still covers the range.
* **Compression.** None. 16 bytes per point (int64 timestamp + float64). A
  Gorilla-style delta-of-delta / XOR encoding would cut that by roughly 10x and
  is the obvious next step if this held real data.
* **Cardinality.** Budgets are per metric, counted in distinct label sets
  (histogram buckets share their metric's budget). Over budget, *new* series
  are dropped and counted. A series that is still being scraped is never
  evicted, because silently breaking a dashboard that already works is worse
  than refusing a new series. One with no samples for an hour stops counting
  against the budget, and its history stays queryable.
* **Sampling.** Every series is scraped every 10 s. There is no sampling, and
  no per-job tracing: per-job data is exactly the cardinality problem above.
* **Query engine.** A PromQL subset: selectors and matchers, `rate`,
  `increase`, `*_over_time`, `histogram_quantile`, aggregations with `by`, and
  arithmetic. `rate()` handles counter resets but does not extrapolate to the
  window edges the way Prometheus does. Vector matching is exact-label only
  (no `on`/`ignoring`). Missing data is a gap, never a zero.
* **Queue wait excludes quota time.** Time a job spends held by its own
  tenant's quota is the tenant's choice, not scheduler latency, so it is shown
  separately (`gpu_scheduler_queued_gpus{reason="quota"}`). Otherwise one
  tenant's sweep would page on-call for latency.
* **No per-node failure metric.** It would localize the ECC black hole
  immediately (see the incident follow-ups), at a cost of 32 x tenants x
  reasons series. It is left out on purpose so that gap is visible.

## Simulated vs real

| Simulated | Real (code that would run unchanged against real data) |
|---|---|
| Cluster, jobs, tenants, thermal behaviour, faults | Instrumentation types and Prometheus text exposition (`/metrics`) |
| Xid codes are real NVIDIA meanings (48 = DBE ECC, 79 = fell off bus); their rates are invented | Ingestion, cardinality caps, tiered storage, query engine, alert evaluation |
| Load numbers are tuned for a busy-but-stable fleet (~70% mean allocation) | Dashboard, static export, query API |

The simulator is not calibrated against any real cluster's telemetry, and the
numbers above say nothing about real GPU fleets. What the project shows is the
pipeline and the reasoning.

## Run it

Python 3.10+, standard library only. No installs.

```bash
python run.py build                 # simulate the incident day, measure, write site/
python -m http.server -d site       # open http://localhost:8000
python run.py serve                 # same, plus the query API on :8000
python run.py alerts                # every scenario and the alerts it fires
python run.py bench                 # measured numbers as JSON
python run.py query 'max by (node) (gpu_temperature_celsius)' --scenario thermal
python -m unittest discover -s tests -v   # 31 tests, ~2 min
```

Query API (with `serve`):

```bash
curl -g 'localhost:8000/api/v1/query_range?query=sum(rate(gpu_jobs_failed_total[15m]))&start=0&end=86400&step=600'
curl localhost:8000/api/v1/alerts
curl localhost:8000/metrics
```

## Where the keywords are evidenced

| Claim | Evidence |
|---|---|
| GPU infrastructure | `sim/cluster.py`: 8-GPU nodes, SM utilization, framebuffer memory, thermal throttling, Xid 48/79 handling |
| Scheduling | `GpuCluster._schedule` / `_place` / `_reserve`: gang scheduling, best-fit + two-ended packing, backfill, starvation reservations |
| Multi-tenancy, accounting | `TENANT_QUOTA`, pending reasons, `gpu_tenant_gpu_seconds_total`, `TenantOverQuota` alert, `noisy_tenant` scenario |
| Capacity, utilization | demand / allocation / utilization saturation panel; `FleetOversubscribed`; schedulable-GPU accounting under cordons and node loss |
| Prometheus-style metrics | `core/factory_core/metrics.py` (exposition format, cumulative histograms), `promql.py` (`histogram_quantile`, `rate` with resets) |
| Observability pipeline | `ingest.py`, `tsdb.py`, `alerts.py`, `export.py`; measured numbers above |
| Incident response | `docs/incident.md`, `ecc` scenario and its cordon test |

Not claimed: Kubernetes. The scheduler borrows the ideas (cordon, pending
reasons, quotas), but nothing here runs on or talks to Kubernetes.

## Layout

```
core/        vendored factory core (core/VERSION pins it)
adapter/     metric budgets, golden-signal panels, alert rules, topology view
sim/         cluster model and fault scenarios
tests/       golden-output, determinism and fault-injection tests (+ core tests)
docs/        dashboard guide, query reference, incident write-up, screenshots
run.py       CLI
```

Generated from the observability project factory (core v0.3.0).
