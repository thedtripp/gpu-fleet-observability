# GPU Fleet Observability

**Independent project, built December 2026. All data is simulated.** Not
affiliated with, or built for, any employer or GPU cloud provider.

A deterministic simulator of a 256-GPU multi-tenant training cluster, built
up stage by stage into a full observability stack. **Stage 3 of 7:** stored
metrics can be queried with a PromQL subset, and the golden signals are
defined as queries.

## What works now

* Stages 1 and 2: cluster model, scrape pipeline, tiered storage.
* `core/factory_core/promql.py`: a parser and range evaluator covering
  selectors with `= != =~ !~` matchers, `rate`, `increase`,
  `avg_over_time`, `max_over_time`, `histogram_quantile`, `sum/avg/max/min/count by`,
  and arithmetic. The query planner picks the storage tier.
* `adapter/`: golden-signal panels (throughput, queue-wait latency,
  saturation, failure ratio) and breakdowns, all written as queries.
* A golden-output test pins the aggregated values of a 2 h run.

## Run it

```bash
python run.py query 'max by (node) (gpu_temperature_celsius)' --scenario thermal
python run.py query 'histogram_quantile(0.99, sum by (le) (rate(gpu_job_queue_wait_seconds_bucket[15m])))'
python -m unittest discover -s tests -v
```

## Build stages

Each stage is a working, tested, smaller version of the final project.

- [x] 1. Simulated GPU cluster with Prometheus-style instrumentation
- [x] 2. Scrape pipeline: ingestion with cardinality caps, tiered storage
- [x] 3. PromQL-subset query engine and golden-signal panels
- [ ] 4. Alerting and fault-injection tests
- [ ] 5. Static dashboard, deployed to GitHub Pages
- [ ] 6. HTTP query API and benchmarks
- [ ] 7. Write-ups: README, incident review, screenshots
