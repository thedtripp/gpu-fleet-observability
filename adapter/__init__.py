"""GPU fleet adapter: metric budgets, golden signals, alerts, topology."""

from factory_core.adapter import Adapter, Panel, Query
from factory_core.alerts import AlertRule

from sim import cluster
from sim.scenarios import scenarios as _scenarios

ALLOCATION = "sum(gpu_node_allocated_gpus) / sum(gpu_cluster_schedulable_gpus)"
DEMAND = ("(sum(gpu_node_allocated_gpus) + sum(gpu_scheduler_queued_gpus{reason=\"capacity\"})) "
          "/ sum(gpu_cluster_schedulable_gpus)")
FAILED = "sum(rate(gpu_jobs_failed_total[15m]))"
COMPLETED = "sum(rate(gpu_jobs_completed_total[15m]))"
FAILURE_RATIO = f"{FAILED} / ({FAILED} + {COMPLETED})"
WAIT_P = "histogram_quantile({q}, sum by (le) (rate(gpu_job_queue_wait_seconds_bucket[15m])))"


class GpuFleetAdapter(Adapter):
    name = "gpu_fleet"
    title = "GPU Fleet Observability"
    tagline = ("A simulated 256-GPU multi-tenant cluster: gang scheduling, thermal throttling, "
               "ECC and node faults, watched through golden signals.")
    default_scenario = "incident"
    topology_interval_s = 300
    # Label-cardinality budgets (distinct label sets per metric). The per-job
    # metric is capped just above a normal day's peak, so the incident day trips it.
    cardinality_caps = {
        "gpu_utilization_ratio": 512,
        "gpu_memory_used_ratio": 512,
        "gpu_temperature_celsius": 512,
        "gpu_job_progress_ratio": 250,
    }

    def scenarios(self):
        return _scenarios()

    def build_model(self, scenario, seed):
        return cluster.GpuCluster(scenario, seed)

    def panels(self):
        return [
            Panel("throughput", "Job throughput", "throughput", "per_min", [
                Query("Completed", "sum(rate(gpu_jobs_completed_total[15m])) * 60"),
                Query("Submitted", "sum(rate(gpu_jobs_submitted_total[15m])) * 60"),
            ], "Jobs per minute, 15 m rate. Submitted includes automatic retries."),
            Panel("latency", "Queue wait (submit to start)", "latency", "seconds", [
                Query("p50", WAIT_P.format(q=0.5)),
                Query("p99", WAIT_P.format(q=0.99)),
            ], "Scheduler latency from the gpu_job_queue_wait_seconds histogram, 15 m window.",
                references=[{"label": "p99 alert", "value": 3600}]),
            Panel("saturation", "GPU saturation", "saturation", "ratio", [
                Query("Demand / schedulable", DEMAND),
                Query("Allocated / schedulable", ALLOCATION),
                Query("Mean SM utilization", "avg(gpu_utilization_ratio)"),
            ], "Demand adds GPUs queued for capacity (not quota) to allocations; above 1.0 the "
               "fleet is oversubscribed. Utilization is what the allocated GPUs actually do.",
                references=[{"label": "demand alert", "value": 1.8}]),
            Panel("errors", "Job failure ratio", "errors", "ratio", [
                Query("Failed / (failed + completed)", FAILURE_RATIO),
            ], "Failed job attempts over all finished attempts, 15 m rate.",
                references=[{"label": "alert", "value": 0.06}]),
            Panel("tenant_alloc", "GPUs allocated by tenant", "breakdown", "count", [
                Query("{tenant}", "sum by (tenant) (gpu_tenant_allocated_gpus)"),
            ], "Multi-tenant accounting: who holds the fleet right now."),
            Panel("queue_depth", "Queued GPUs by tenant", "breakdown", "count", [
                Query("{tenant}", "sum by (tenant) (gpu_scheduler_queued_gpus)"),
            ], "GPUs requested by waiting jobs, whether waiting for capacity or held by quota."),
            Panel("quota_held", "GPUs held back by quota", "breakdown", "count", [
                Query("{tenant}", "sum by (tenant) (gpu_scheduler_queued_gpus{reason=\"quota\"})"),
            ], "Work a tenant submitted beyond its GPU quota. Quotas keep one tenant from starving the rest.",
                references=[{"label": "alert", "value": 48}]),
            Panel("failures", "Failed attempts by reason", "breakdown", "per_hour", [
                Query("{reason}", "sum by (reason) (rate(gpu_jobs_failed_total[15m])) * 3600"),
            ], "Per hour, 15 m rate."),
            Panel("hot_gpu", "Hottest GPU", "breakdown", "celsius", [
                Query("Max temperature", "max(gpu_temperature_celsius)"),
            ], "Hottest die in the fleet.",
                references=[{"label": "throttle", "value": cluster.THROTTLE_ON_C}]),
            Panel("xid", "Xid errors by code", "breakdown", "per_hour", [
                Query("Xid {xid}", "sum by (xid) (rate(gpu_xid_errors_total[10m])) * 3600"),
            ], "48 = double-bit ECC, 79 = GPU fell off the bus. Per hour, 10 m rate."),
            Panel("schedulable", "Schedulable GPUs", "breakdown", "count", [
                Query("Schedulable", "sum(gpu_cluster_schedulable_gpus)"),
            ], "Drops when nodes go down or are cordoned.", y_max=cluster.NODES * cluster.GPUS_PER_NODE),
            Panel("ingest_series", "Stored series", "ingestion", "count", [
                Query("Series", "factory_tsdb_series"),
            ], "Distinct series in the TSDB."),
            Panel("ingest_drops", "Samples dropped by cardinality cap", "ingestion", "per_min", [
                Query("{metric}", "sum by (metric) (rate(factory_ingest_dropped_samples_total[5m])) * 60"),
            ], "New label sets refused once a metric exceeds its budget."),
        ]

    def alert_rules(self):
        return [
            AlertRule("FleetOversubscribed", DEMAND, ">", 1.8, 15 * 60, "warning",
                      "GPU demand (allocated + queued) above 180% of schedulable capacity for 15 m",
                      "saturation", "ratio"),
            AlertRule("TenantOverQuota", "sum by (tenant) (gpu_scheduler_queued_gpus{reason=\"quota\"})",
                      ">", 48, 10 * 60, "warning",
                      "A tenant has more than 48 GPUs of work held back by its quota for 10 m",
                      "quota_held", "count"),
            AlertRule("QueueWaitP99High", WAIT_P.format(q=0.99), ">", 3600, 15 * 60, "warning",
                      "p99 queue wait above 60 m for 15 m", "latency", "seconds"),
            AlertRule("JobFailureRatioHigh", FAILURE_RATIO, ">", 0.06, 10 * 60, "critical",
                      "More than 6% of job attempts failing for 10 m", "errors", "ratio"),
            AlertRule("XidErrors", "sum by (node, xid) (rate(gpu_xid_errors_total[10m])) * 3600", ">", 0, 0,
                      "critical", "GPU hardware errors (Xid) reported", "errors", "per_hour"),
            AlertRule("NodeDown", "1 - sum by (node) (gpu_node_up)", ">", 0, 120, "critical",
                      "Node exporter unreachable for 2 m", "saturation", "count"),
            AlertRule("GPUThermalThrottling", "sum by (node) (gpu_node_throttled_gpus)", ">", 0, 300,
                      "warning", "GPUs clock-throttling for 5 m", "saturation", "count"),
            AlertRule("CardinalityCapTripped",
                      "sum by (metric) (rate(factory_ingest_dropped_samples_total[5m]))", ">", 0, 0,
                      "warning", "A metric exceeded its label-cardinality budget; new series dropped",
                      "ingestion", "per_second"),
        ]

    def topology(self, model):
        groups = []
        for node in model.nodes:
            if not node.up:
                status = "down"
            elif node.cordoned:
                status = "cordoned"
            elif any(g.throttled for g in node.gpus):
                status = "throttled"
            else:
                status = "ok"
            cells = []
            for g in node.gpus:
                job = g.job
                cells.append({
                    "id": f"{node.name}/gpu{g.index}",
                    "values": {} if not node.up else {
                        "util": round(g.util, 2), "temp": round(g.temp), "mem": round(g.mem, 2)},
                    "tag": job.id if job else None,
                    "category": f"tenant-{job.tenant}" if job else None,
                })
            groups.append({"id": node.name, "label": node.name.replace("gpu-node-", "node "),
                           "section": node.rack, "status": status, "cells": cells})
        return {"layout": "grid", "groups": groups}

    def topology_meta(self):
        return {
            "title": "Cluster topology",
            "group_noun": "node",
            "cell_noun": "GPU",
            "tag_noun": "job",
            "category_noun": "tenant",
            "modes": [
                {"id": "util", "label": "Utilization", "kind": "sequential", "value": "util",
                 "min": 0, "max": 1, "format": "percent"},
                {"id": "temp", "label": "Temperature", "kind": "sequential", "value": "temp",
                 "min": 30, "max": 95, "format": "celsius", "ramp": "orange", "mark": cluster.THROTTLE_ON_C,
                 "mark_label": "throttle"},
                {"id": "placement", "label": "Job placement", "kind": "categorical",
                 "categories": [f"tenant-{t}" for t in cluster.TENANTS]},
            ],
            "statuses": {
                "ok": {"label": "Healthy", "level": "good"},
                "throttled": {"label": "Throttling", "level": "warning"},
                "cordoned": {"label": "Cordoned", "level": "serious"},
                "down": {"label": "Down", "level": "critical"},
            },
        }

    def headline_stats(self, run):
        m = run.model
        completed = sum(m.m_completed._children.values())
        failed = sum(m.m_failed._children.values())
        gpu_hours = sum(m.m_tenant_gpu_s._children.values()) / 3600
        total_gpus = cluster.NODES * cluster.GPUS_PER_NODE
        hours = run.scenario.duration_s / 3600
        return [
            {"label": "GPUs simulated", "value": total_gpus, "unit": "count",
             "note": f"{cluster.NODES} nodes x {cluster.GPUS_PER_NODE}"},
            {"label": "Jobs completed", "value": int(completed), "unit": "count",
             "note": f"{int(failed)} failed attempts"},
            {"label": "GPU-hours delivered", "value": round(gpu_hours), "unit": "count",
             "note": f"{gpu_hours / (total_gpus * hours):.0%} of capacity"},
        ]


ADAPTER = GpuFleetAdapter()
