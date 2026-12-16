"""GPU fleet adapter: metric budgets, golden signals, alerts, topology."""

from factory_core.adapter import Adapter, Panel, Query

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
    # metric is deliberately capped low to show the cap tripping.
    cardinality_caps = {
        "gpu_utilization_ratio": 512,
        "gpu_memory_used_ratio": 512,
        "gpu_temperature_celsius": 512,
        "gpu_job_progress_ratio": 2000,
    }

    def scenarios(self):
        return _scenarios()

    def build_model(self, scenario, seed):
        return cluster.GpuCluster(scenario, seed)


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


ADAPTER = GpuFleetAdapter()
