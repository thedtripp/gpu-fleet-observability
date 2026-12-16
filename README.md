# GPU Fleet Observability

**Independent project, built December 2026. All data is simulated.** Not
affiliated with, or built for, any employer or GPU cloud provider.

A deterministic simulator of a 256-GPU multi-tenant training cluster, built
up stage by stage into a full observability stack. **Stage 1 of 7:** the
cluster model and its Prometheus-style instrumentation.

## What works now

* `sim/cluster.py`: 4 racks x 8 nodes x 8 GPUs, 6 tenants with GPU quotas,
  three job kinds (training gangs of 8/16/32 GPUs, fine-tunes, inference
  batches). It also has a FIFO scheduler with backfill, two-ended packing and
  starvation reservations; a thermal model with throttling at 87 °C;
  Xid 48 (ECC) and Xid 79 (node loss) faults; and checkpointed retries.
* `sim/scenarios.py`: `normal`, `surge`, `noisy_tenant`, `node_failure`,
  `thermal`, `ecc` and a 24 h `incident` day that combines them.
* `core/factory_core/metrics.py`: Counter, Gauge and Histogram with labels, and
  Prometheus text exposition.

## Run it

Python 3.10+, standard library only.

```bash
python run.py simulate --scenario ecc --hours 3     # event log + counter totals
python run.py metrics --hours 0.5 | less            # what a /metrics scrape would return
python -m unittest discover -s tests -v
```

## Build stages

Each stage is a working, tested, smaller version of the final project.

- [x] 1. Simulated GPU cluster with Prometheus-style instrumentation
- [ ] 2. Scrape pipeline: ingestion with cardinality caps, tiered storage
- [ ] 3. PromQL-subset query engine and golden-signal panels
- [ ] 4. Alerting and fault-injection tests
- [ ] 5. Static dashboard, deployed to GitHub Pages
- [ ] 6. HTTP query API and benchmarks
- [ ] 7. Write-ups: README, incident review, screenshots
