# Querying the data: PromQL subset, CLI and HTTP API

Every chart and alert on the dashboard is a query in a small subset of PromQL,
evaluated by [`core/factory_core/promql.py`](../core/factory_core/promql.py).
You can run the same queries yourself from the command line or over HTTP.

## Three ways to run a query

**CLI** (simulates the scenario, then evaluates):

```bash
python run.py query 'sum by (tenant) (gpu_tenant_allocated_gpus)' --scenario incident
python run.py query 'max by (node) (gpu_temperature_celsius)' --scenario thermal --hours 3 --step 300
```

Flags: `--scenario` (default `incident`; see `python run.py alerts` for the
list), `--seed` (default 42), `--hours` (shorten the run), `--step` (seconds
between points, default 600). Prints the storage tier used, and min/mean/max
for each series.

**HTTP API** (`python run.py serve` simulates once, then answers on
`127.0.0.1:8000`):

| Endpoint | Returns |
|---|---|
| `GET /api/v1/query_range?query=&start=&end=&step=` | `{"status": "success", "data": {timestamps, tier, series: [{labels, values}], took_ms}}`. Times are seconds since the start of the run. `start` defaults to 0, `end` to the run end, `step` to 60. |
| `GET /api/v1/golden?step=` | All four golden-signal panels with their queries and results |
| `GET /api/v1/alerts` | Firing intervals for every alert rule |
| `GET /api/v1/series` | Store statistics (series count, points held per tier) |
| `GET /metrics` | Prometheus text exposition of the simulator's final state |
| `GET /` | The dashboard |

```bash
curl -g 'localhost:8000/api/v1/query_range?query=sum(rate(gpu_jobs_failed_total[15m]))&start=57600&end=64800&step=60'
```

Use `curl -g`, or curl will try to expand the `[15m]` as a URL pattern. A bad
query returns HTTP 400 with `{"status": "error", "error": "..."}`.

**Python:**

```python
from factory_core.promql import query_range
res = query_range(run.tsdb, 'avg(gpu_utilization_ratio)', 0, 86400, 300)
```

## What the language supports

```
selector    metric{label="v", label!="v", label=~"re", label!~"re"}
range       metric[15m]                    durations: s m h d
functions   rate  increase  avg_over_time  max_over_time   (take a range)
            histogram_quantile(φ, v)   clamp_min(v, s)   clamp_max(v, s)
aggregate   sum  avg  max  min  count      with "by (labels)" before or after
arithmetic  + - * /  and parentheses, between vectors and/or numbers
```

Where it behaves like Prometheus:

* Regex matchers are anchored: `node=~"gpu-node-1."` means the whole value.
* `rate`/`increase` handle counter resets (a drop is read as a restart).
* `histogram_quantile` interpolates linearly inside a bucket, the same way
  Prometheus does. Use it on `sum by (le) (rate(..._bucket[w]))`.
* A missing label matches as the empty string.

Where it's simpler (deliberately; see the README's Tradeoffs section):

* **No extrapolation** in `rate`/`increase` to the edges of the window. Over a
  full window the difference is small.
* **Vector-to-vector arithmetic matches only on identical label sets.** There
  is no `on()`, `ignoring()` or `group_left`. Aggregate both sides to the same
  labels first, as the failure-ratio query does.
* **Missing data is a gap (`null`), never 0.** Division by zero is also a gap,
  not `Inf`/`NaN`.
* An instant selector uses the latest sample within the last 5 minutes.
* No `without`, `offset`, `topk`, comparison operators or `bool`. Thresholds
  live in alert rules instead (`expr`, `op`, `threshold`, `for`).

## Which resolution you get

Storage keeps three tiers: raw 10 s for 7 days, 1 m for 30 days, 1 h for
395 days. A query reads the coarsest tier whose resolution is at or below
`step` and whose retention still covers `start`. So `step=60` over a day reads
the 1 m tier, and `step=10` reads raw data. The `tier` field in the response
says which tier answered. Gauges roll up to the mean of each bucket, and
counters to the last value, so `rate` stays correct on rolled-up data.

## Recipes

Every one of these runs against the simulator. Metric names and labels are
listed in the README's [Metrics](../README.md#metrics-adapter__init__py-budgets-simclusterpy-definitions)
section.

```promql
# Golden signals, exactly as the dashboard computes them
sum(rate(gpu_jobs_completed_total[15m])) * 60
histogram_quantile(0.99, sum by (le) (rate(gpu_job_queue_wait_seconds_bucket[15m])))
(sum(gpu_node_allocated_gpus) + sum(gpu_scheduler_queued_gpus{reason="capacity"})) / sum(gpu_cluster_schedulable_gpus)
sum(rate(gpu_jobs_failed_total[15m])) / (sum(rate(gpu_jobs_failed_total[15m])) + sum(rate(gpu_jobs_completed_total[15m])))

# Who is using the fleet, and how much is each tenant using of its quota?
sum by (tenant) (gpu_tenant_allocated_gpus)
sum by (tenant) (gpu_tenant_allocated_gpus) / sum by (tenant) (gpu_tenant_quota_gpus)

# GPU-hours consumed per tenant in the last hour (accounting)
sum by (tenant) (increase(gpu_tenant_gpu_seconds_total[1h])) / 3600

# Hottest GPU per node, and how many GPUs are throttling where
max by (node) (gpu_temperature_celsius)
sum by (node) (gpu_node_throttled_gpus)

# Hardware errors per hour, by node and Xid code
sum by (node, xid) (rate(gpu_xid_errors_total[10m])) * 3600

# Why are jobs failing?
sum by (reason) (rate(gpu_jobs_failed_total[15m])) * 3600

# Average SM utilization per node, for nodes 00-07 (regex matcher)
avg by (node) (gpu_utilization_ratio{node=~"gpu-node-0[0-7]"})

# The pipeline watching itself
factory_tsdb_series
sum by (metric) (rate(factory_ingest_dropped_samples_total[5m])) * 60
```

## Adding a panel or alert

Panels and alert rules are plain data in
[`adapter/__init__.py`](../adapter/__init__.py):

```python
Panel("hot_gpu", "Hottest GPU", "breakdown", "celsius", [
    Query("Max temperature", "max(gpu_temperature_celsius)"),
]),

AlertRule("GPUThermalThrottling", "sum by (node) (gpu_node_throttled_gpus)", ">", 0, 300,
          "warning", "GPUs clock-throttling for 5 m", "saturation", "count"),
```

A query label can use `{label}` to take a value from each series, such as
`"{tenant}"`. After a change, run `python run.py alerts` to see what fires in
each scenario, and `python -m unittest discover -s tests` to check that the
normal day stays quiet and every fault scenario still trips its alert.
