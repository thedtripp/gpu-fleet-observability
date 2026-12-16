# GPU Fleet Observability

**Independent project, built December 2026. All data is simulated.** Not
affiliated with, or built for, any employer or GPU cloud provider.

A deterministic simulator of a 256-GPU multi-tenant training cluster, built
up stage by stage into a full observability stack. **Stage 5 of 7:** a static
dashboard, deployed to GitHub Pages on every push to `main`.

## What works now

* Stages 1 to 4: cluster model, scrape pipeline, storage, query engine, alerts.
* `core/factory_core/export.py`: runs every panel and alert query and bakes the
  results into `data.json`, with 5-minute topology snapshots.
* `core/dashboard/`: no build step. It has golden-signal charts with alert
  bands and threshold lines, a GPU topology view (utilization, temperature and
  job-placement modes), a time scrubber, an incident timeline, table views,
  and light and dark mode.
* `.github/workflows/pages.yml`: test, build, deploy.

## Run it

```bash
python run.py build                       # site/
python -m http.server -d site             # http://localhost:8000
python -m unittest discover -s tests -v
```

## Build stages

Each stage is a working, tested, smaller version of the final project.

- [x] 1. Simulated GPU cluster with Prometheus-style instrumentation
- [x] 2. Scrape pipeline: ingestion with cardinality caps, tiered storage
- [x] 3. PromQL-subset query engine and golden-signal panels
- [x] 4. Alerting and fault-injection tests
- [x] 5. Static dashboard, deployed to GitHub Pages
- [ ] 6. HTTP query API and benchmarks
- [ ] 7. Write-ups: README, incident review, screenshots
