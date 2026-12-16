# GPU Fleet Observability

**Independent project, built December 2026. All data is simulated.** Not
affiliated with, or built for, any employer or GPU cloud provider.

A deterministic simulator of a 256-GPU multi-tenant training cluster, built
up stage by stage into a full observability stack. **Stage 6 of 7:** an HTTP
query API, and measured ingestion and query-latency numbers.

## What works now

* Stages 1 to 5: simulator, pipeline, storage, queries, alerts, dashboard.
* `core/factory_core/server.py`: `/api/v1/query_range`, `/api/v1/golden`,
  `/api/v1/alerts`, `/api/v1/series` and `/metrics`, plus the dashboard.
* `core/factory_core/bench.py`: ingestion rate (storage only) and query
  latency p50/p99 for every panel and alert query. Each build re-measures
  these and shows them on the dashboard.

## Run it

```bash
python run.py serve                       # dashboard + API on :8000
curl -g 'localhost:8000/api/v1/query_range?query=sum(rate(gpu_jobs_failed_total[15m]))&step=600'
python run.py bench
```

## Build stages

Each stage is a working, tested, smaller version of the final project.

- [x] 1. Simulated GPU cluster with Prometheus-style instrumentation
- [x] 2. Scrape pipeline: ingestion with cardinality caps, tiered storage
- [x] 3. PromQL-subset query engine and golden-signal panels
- [x] 4. Alerting and fault-injection tests
- [x] 5. Static dashboard, deployed to GitHub Pages
- [x] 6. HTTP query API and benchmarks
- [ ] 7. Write-ups: README, incident review, screenshots
