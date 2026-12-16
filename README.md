# GPU Fleet Observability

**Independent project, built December 2026. All data is simulated.** Not
affiliated with, or built for, any employer or GPU cloud provider.

A deterministic simulator of a 256-GPU multi-tenant training cluster, built
up stage by stage into a full observability stack. **Stage 2 of 7:** the
simulator is scraped every 10 s into a time-series store.

## What works now

* Everything from stage 1 (cluster model, scenarios, instrumentation).
* `core/factory_core/sim.py`: steps the model and scrapes the registry every
  10 s of simulated time. It warms the cluster up for 6 h first.
* `core/factory_core/ingest.py`: per-metric label-cardinality budgets. Over
  budget, *new* series are dropped and counted in
  `factory_ingest_dropped_samples_total`. `gpu_job_progress_ratio` (a job id as
  a label) is capped at 2,000 on purpose, to show the cap tripping.
* `core/factory_core/tsdb.py`: ring-buffer tiers. Raw 10 s data is kept for
  7 days, 1 min rollups for 30 days and 1 h rollups for 13 months, all
  downsampled on write.

## Run it

```bash
python run.py simulate                   # 24 h incident day: events, samples, series, drops
python run.py simulate --scenario normal --hours 2
python -m unittest discover -s tests -v
```

## Build stages

Each stage is a working, tested, smaller version of the final project.

- [x] 1. Simulated GPU cluster with Prometheus-style instrumentation
- [x] 2. Scrape pipeline: ingestion with cardinality caps, tiered storage
- [ ] 3. PromQL-subset query engine and golden-signal panels
- [ ] 4. Alerting and fault-injection tests
- [ ] 5. Static dashboard, deployed to GitHub Pages
- [ ] 6. HTTP query API and benchmarks
- [ ] 7. Write-ups: README, incident review, screenshots
