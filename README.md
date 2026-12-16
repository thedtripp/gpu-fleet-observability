# GPU Fleet Observability

**Independent project, built December 2026. All data is simulated.** Not
affiliated with, or built for, any employer or GPU cloud provider.

A deterministic simulator of a 256-GPU multi-tenant training cluster, built
up stage by stage into a full observability stack. **Stage 4 of 7:** alert
rules, plus tests that every injected fault trips the alert it exists to
demonstrate.

## What works now

* Stages 1 to 3: cluster model, scrape pipeline, storage, query engine, panels.
* `core/factory_core/alerts.py`: threshold rules with `for` durations,
  evaluated into firing intervals.
* Eight rules: `FleetOversubscribed`, `TenantOverQuota`, `QueueWaitP99High`,
  `JobFailureRatioHigh`, `XidErrors`, `NodeDown`, `GPUThermalThrottling`,
  `CardinalityCapTripped`.
* Fault-injection tests. The `normal` day trips no domain alert, and every
  fault scenario trips its intended alert.

## Run it

```bash
python run.py alerts                      # every scenario, the alerts it fires
python run.py alerts --scenario ecc
python -m unittest discover -s tests -v   # ~2 min
```

## Build stages

Each stage is a working, tested, smaller version of the final project.

- [x] 1. Simulated GPU cluster with Prometheus-style instrumentation
- [x] 2. Scrape pipeline: ingestion with cardinality caps, tiered storage
- [x] 3. PromQL-subset query engine and golden-signal panels
- [x] 4. Alerting and fault-injection tests
- [ ] 5. Static dashboard, deployed to GitHub Pages
- [ ] 6. HTTP query API and benchmarks
- [ ] 7. Write-ups: README, incident review, screenshots
