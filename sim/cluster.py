"""Simulated multi-tenant GPU cluster: nodes, GPUs, tenants, jobs, a gang
scheduler, thermal physics and injected hardware faults.

Everything here is synthetic. Numbers are chosen to be plausible for a
fleet of 8-GPU, 80 GB nodes, not measured from any real cluster.

Model, per 10 s step:
  1. Faults transition (node failures, cordons, thermal and ECC faults).
  2. Tenants submit jobs (Poisson arrivals x load profile x tenant multiplier).
  3. Scheduler places queued jobs: best-fit for partial-node jobs, whole free
     nodes (taken from the other end of the fleet) for 8+ GPU gang jobs, FIFO with backfill; jobs that have
     waited too long get node reservations so backfill cannot starve them.
  4. GPUs update: utilization, memory, temperature (first-order thermal lag),
     clock throttling with hysteresis. A gang job runs at the speed of its
     slowest GPU, so one hot GPU slows a 32-GPU training run.
  5. Jobs progress, complete, or fail (ECC Xid 48, node loss Xid 79, user
     errors). Failed training/fine-tune jobs retry from their last checkpoint.
  6. Metrics are updated in the registry for the next scrape.
"""

from __future__ import annotations

import math
import random

from factory_core.metrics import Registry

NODES = 32
GPUS_PER_NODE = 8
NODES_PER_RACK = 8
GPU_MEM_BYTES = 80 * 2**30

TENANTS = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot")

# Jobs per hour at load multiplier 1.0, per tenant and kind.
TENANT_RATES = {
    "alpha": {"training": 3.4, "finetune": 4, "inference": 10},
    "bravo": {"training": 2.6, "finetune": 6, "inference": 15},
    "charlie": {"training": 1.6, "finetune": 8, "inference": 20},
    "delta": {"training": 1.2, "finetune": 5, "inference": 35},
    "echo": {"training": 0.6, "finetune": 4, "inference": 25},
    "foxtrot": {"training": 0.2, "finetune": 3, "inference": 15},
}

# Per-tenant GPU quotas. They sum past the fleet size on purpose (quotas are
# oversubscribed, as in most shared clusters); they cap a single tenant, not the fleet.
TENANT_QUOTA = {"alpha": 128, "bravo": 112, "charlie": 96, "delta": 80, "echo": 64, "foxtrot": 40}

KINDS = {
    #            gpu-count choices, weights,           median minutes, util, mem ratio range
    "training": ((8, 16, 32), (0.6, 0.3, 0.1), 60, 0.94, (0.85, 0.95)),
    "finetune": ((1, 2, 4, 8), (0.3, 0.3, 0.25, 0.15), 25, 0.86, (0.55, 0.80)),
    "inference": ((1, 2), (0.6, 0.4), 5, 0.55, (0.30, 0.50)),
}

QUEUE_WAIT_BUCKETS = (10, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200)
CHECKPOINT_EVERY_S = 1800  # training/fine-tune checkpoint interval (work seconds)
MAX_RETRIES = 2
STARVATION_S = 900  # a job waiting this long gets a node reservation
MAX_RESERVATIONS = 2
USER_ERROR_P = 0.006
WARMUP_S = 6 * 3600
LOAD_SCALE = 0.95  # global calibration knob on TENANT_RATES

IDLE_TEMP_C = 34.0
TEMP_PER_UTIL_C = 40.0
THERMAL_TAU_S = 120.0
THROTTLE_ON_C = 87.0
THROTTLE_OFF_C = 82.0
THROTTLED_SPEED = 0.55


def node_name(i: int) -> str:
    return f"gpu-node-{i:02d}"


class Gpu:
    __slots__ = ("index", "job", "temp", "util", "mem", "throttled")

    def __init__(self, index: int, temp: float):
        self.index = index
        self.job = None
        self.temp = temp
        self.util = 0.0
        self.mem = 0.0
        self.throttled = False


class Node:
    __slots__ = ("index", "name", "rack", "gpus", "up", "cordoned", "ambient", "thermal_extra")

    def __init__(self, index: int, rng: random.Random):
        self.index = index
        self.name = node_name(index)
        self.rack = f"rack-{index // NODES_PER_RACK}"
        self.ambient = rng.uniform(-1.5, 3.0)
        self.gpus = [Gpu(g, IDLE_TEMP_C + self.ambient) for g in range(GPUS_PER_NODE)]
        self.up = True
        self.cordoned = False
        self.thermal_extra = 0.0

    @property
    def schedulable(self) -> bool:
        return self.up and not self.cordoned

    def free(self) -> int:
        return sum(1 for g in self.gpus if g.job is None)


class Job:
    __slots__ = ("id", "tenant", "kind", "gpus", "work_total", "work_left", "submitted",
                 "started", "placement", "retries", "util", "mem", "fail_at", "slow_noted",
                 "pending", "quota_held")

    def __init__(self, jid, tenant, kind, gpus, work, submitted, retries=0):
        self.id = jid
        self.tenant = tenant
        self.kind = kind
        self.gpus = gpus
        self.work_total = work
        self.work_left = work
        self.submitted = submitted
        self.started = None
        self.placement = []  # list[(Node, Gpu)]
        self.retries = retries
        self.util = 0.0
        self.mem = 0.0
        self.fail_at = None  # work_left value at which a user error fires
        self.slow_noted = False
        self.pending = "capacity"  # why it is still queued: capacity | quota
        self.quota_held = 0  # seconds spent held by the tenant's own quota

    def checkpointed_left(self) -> float:
        """Work remaining if restarted from the last checkpoint."""
        if self.kind == "inference":
            return self.work_total
        done = self.work_total - self.work_left
        saved = math.floor(done / CHECKPOINT_EVERY_S) * CHECKPOINT_EVERY_S
        return self.work_total - saved


class GpuCluster:
    def __init__(self, scenario, seed: int):
        self.scenario = scenario
        self.rng = random.Random(seed)
        self.nodes = [Node(i, self.rng) for i in range(NODES)]
        self.queue: list[Job] = []
        self.running: list[Job] = []
        self.next_id = 0
        self.events: list[dict] = []
        self._active_faults: set = set()
        self.t = 0
        self.dt = 10
        self._build_metrics()
        self._warmup()
        self._update_metrics()

    # -- metrics ------------------------------------------------------------
    def _build_metrics(self):
        r = self.registry = Registry()
        self.m_util = r.gauge("gpu_utilization_ratio", "GPU SM utilization, 0-1", ("node", "gpu"))
        self.m_mem = r.gauge("gpu_memory_used_ratio", "GPU framebuffer memory used, 0-1", ("node", "gpu"))
        self.m_temp = r.gauge("gpu_temperature_celsius", "GPU die temperature", ("node", "gpu"))
        self.m_node_up = r.gauge("gpu_node_up", "1 if the node exporter is reachable", ("node",))
        self.m_node_alloc = r.gauge("gpu_node_allocated_gpus", "GPUs allocated to jobs", ("node",))
        self.m_node_throttled = r.gauge("gpu_node_throttled_gpus", "GPUs clock-throttled for thermal reasons", ("node",))
        self.m_xid = r.counter("gpu_xid_errors_total", "NVIDIA Xid error events", ("node", "xid"))
        self.m_sched = r.gauge("gpu_cluster_schedulable_gpus", "GPUs on nodes that are up and not cordoned")
        self.m_total = r.gauge("gpu_cluster_gpus_total", "GPUs installed")
        self.m_submitted = r.counter("gpu_jobs_submitted_total", "Job submissions (including retries)", ("tenant", "kind"))
        self.m_completed = r.counter("gpu_jobs_completed_total", "Jobs finished successfully", ("tenant", "kind"))
        self.m_failed = r.counter("gpu_jobs_failed_total", "Job attempts that failed", ("tenant", "reason"))
        self.m_wait = r.histogram("gpu_job_queue_wait_seconds", "Time a job waits for capacity (submit to start, minus time held by its tenant's quota)", ("kind",), QUEUE_WAIT_BUCKETS)
        self.m_qdepth = r.gauge("gpu_scheduler_queue_depth", "Jobs waiting for placement", ("tenant",))
        self.m_qgpus = r.gauge("gpu_scheduler_queued_gpus",
                               "GPUs requested by queued jobs, by pending reason (capacity | quota)",
                               ("tenant", "reason"))
        self.m_quota = r.gauge("gpu_tenant_quota_gpus", "Per-tenant GPU quota", ("tenant",))
        self.m_tenant_alloc = r.gauge("gpu_tenant_allocated_gpus", "GPUs allocated per tenant", ("tenant",))
        self.m_tenant_gpu_s = r.counter("gpu_tenant_gpu_seconds_total", "GPU-seconds consumed (accounting)", ("tenant",))
        # Deliberately unbounded label (job id). Its cardinality budget in the
        # adapter is what keeps it from flooding storage: see README.
        self.m_job_progress = r.gauge("gpu_job_progress_ratio", "Per-job progress (high-cardinality demo)", ("job",))
        self.m_total.set(NODES * GPUS_PER_NODE)
        for tenant, quota in TENANT_QUOTA.items():
            self.m_quota.set(quota, tenant)
        for tenant in TENANTS:
            for kind in KINDS:
                self.m_submitted.inc(tenant, kind, amount=0)
                self.m_completed.inc(tenant, kind, amount=0)
            for reason in ("user_error", "xid_48_ecc", "node_failure"):
                self.m_failed.inc(tenant, reason, amount=0)
        # Initialise error counters at 0 so the first error shows up in rate();
        # a counter born at 1 has no earlier sample to diff against.
        for node in self.nodes:
            for xid in ("48", "79"):
                self.m_xid.inc(node.name, xid, amount=0)
        for kind in KINDS:  # create empty histograms so rate() has a baseline
            self.m_wait._children.setdefault((kind,), [[0.0] * len(self.m_wait.buckets), 0.0, 0.0])

    def _update_metrics(self):
        alloc_by_tenant = dict.fromkeys(TENANTS, 0)
        sched = 0
        for node in self.nodes:
            n = node.name
            self.m_node_up.set(1 if node.up else 0, n)
            if node.schedulable:
                sched += GPUS_PER_NODE
            if not node.up:
                # Exporter unreachable: GPU series go stale (gaps), like a real scrape failure.
                for g in node.gpus:
                    gi = str(g.index)
                    self.m_util.remove(n, gi)
                    self.m_mem.remove(n, gi)
                    self.m_temp.remove(n, gi)
                self.m_node_alloc.set(0, n)
                self.m_node_throttled.set(0, n)
                continue
            allocated = throttled = 0
            for g in node.gpus:
                gi = str(g.index)
                self.m_util.set(round(g.util, 4), n, gi)
                self.m_mem.set(round(g.mem, 4), n, gi)
                self.m_temp.set(round(g.temp, 2), n, gi)
                if g.job is not None:
                    allocated += 1
                    alloc_by_tenant[g.job.tenant] += 1
                throttled += g.throttled
            self.m_node_alloc.set(allocated, n)
            self.m_node_throttled.set(throttled, n)
        self.m_sched.set(sched)
        depth = dict.fromkeys(TENANTS, 0)
        queued = {(t, r): 0 for t in TENANTS for r in ("capacity", "quota")}
        for job in self.queue:
            depth[job.tenant] += 1
            queued[(job.tenant, job.pending)] += job.gpus
        for tenant in TENANTS:
            self.m_qdepth.set(depth[tenant], tenant)
        for (tenant, reason), n in queued.items():
            self.m_qgpus.set(n, tenant, reason)
            self.m_tenant_alloc.set(alloc_by_tenant[tenant], tenant)

    # -- helpers ---------------------------------------------------------------
    def _event(self, kind: str, text: str):
        self.events.append({"t": self.t, "kind": kind, "text": text})

    def _poisson(self, lam: float) -> int:
        if lam <= 0:
            return 0
        if lam > 30:  # normal approximation for big surges
            return max(0, int(round(self.rng.gauss(lam, math.sqrt(lam)))))
        L, k, p = math.exp(-lam), 0, 1.0
        while True:
            p *= self.rng.random()
            if p <= L:
                return k
            k += 1

    def _new_job(self, tenant: str, kind: str) -> Job:
        choices, weights, median_min, _, _ = KINDS[kind]
        gpus = self.rng.choices(choices, weights)[0]
        minutes = median_min * math.exp(self.rng.gauss(0, 0.5))
        minutes = min(max(minutes, median_min * 0.25), median_min * 3.5)
        self.next_id += 1
        return Job(f"j{self.next_id:05d}", tenant, kind, gpus, minutes * 60, self.t)

    def _submit(self, job: Job):
        self.queue.append(job)
        self.m_submitted.inc(job.tenant, job.kind)

    # -- faults ------------------------------------------------------------------
    def _apply_faults(self):
        sc = self.scenario
        active_now = set()
        for idx, f in enumerate(sc.faults):
            if f.active(self.t):
                active_now.add(idx)
        started = active_now - self._active_faults
        ended = self._active_faults - active_now
        for idx in sorted(started):
            self._fault_start(sc.faults[idx])
        for idx in sorted(ended):
            self._fault_end(sc.faults[idx])
        self._active_faults = active_now

        for node in self.nodes:
            node.thermal_extra = 0.0
        for f in sc.faults_of("thermal", self.t):
            for i in f.params["nodes"]:
                self.nodes[i].thermal_extra = f.params.get("extra_c", 24.0)

    def _fault_start(self, f):
        nodes = [self.nodes[i] for i in f.params.get("nodes", [])]
        names = ", ".join(n.name for n in nodes)
        if f.kind == "node_failure":
            for node in nodes:
                node.up = False
                self.m_xid.inc(node.name, "79")
                for g in node.gpus:
                    if g.job is not None:
                        self._fail(g.job, "node_failure")
                    g.util, g.mem, g.throttled = 0.0, 0.0, False
            self._event("fault", f"{names} fell off the bus (Xid 79); node down, its jobs failed")
        elif f.kind == "cordon":
            for node in nodes:
                node.cordoned = True
            self._event("mitigation", f"{names} cordoned: no new placements ({f.params.get('reason', 'operator action')})")
        elif f.kind == "thermal":
            self._event("fault", f"Cooling degraded on {names} (+{f.params.get('extra_c', 30.0):.0f} C to GPU temperature targets)")
        elif f.kind == "ecc":
            self._event("fault", f"Double-bit ECC errors (Xid 48) begin on {names}")
        elif f.kind == "noisy_tenant":
            kinds = "/".join(f.params.get("kinds", ("finetune", "inference")))
            self._event("load", f"tenant-{f.params['tenant']} floods the queue: {kinds} submissions "
                                f"x{f.params['multiplier']:g}")
        elif f.kind == "surge":
            self._event("load", f.params.get("text", "load surge"))

    def _fault_end(self, f):
        nodes = [self.nodes[i] for i in f.params.get("nodes", [])]
        names = ", ".join(n.name for n in nodes)
        if f.kind == "node_failure":
            for node in nodes:
                node.up = True
                for g in node.gpus:
                    g.temp = IDLE_TEMP_C + node.ambient
            self._event("recovery", f"{names} rebooted and rejoined the pool")
        elif f.kind == "cordon":
            for node in nodes:
                node.cordoned = False
            self._event("recovery", f"{names} uncordoned ({f.params.get('end_reason', 'returned to service')})")
        elif f.kind == "thermal":
            self._event("recovery", f"Cooling restored on {names}")
        elif f.kind == "ecc":
            self._event("recovery", f"ECC errors stop on {names}")
        elif f.kind == "noisy_tenant":
            self._event("load", f"tenant-{f.params['tenant']} submission rate back to normal")

    def _ecc_events(self, dt: int):
        """A degraded GPU raises double-bit ECC errors (Xid 48). Each error
        kills whatever job holds that GPU. Errors are counted whether or not
        a job is there: the hardware is broken either way."""
        for f in self.scenario.faults_of("ecc", self.t):
            rate = f.params.get("per_hour", 20.0)
            for i in f.params["nodes"]:
                node = self.nodes[i]
                if not node.up:
                    continue
                g = node.gpus[f.params.get("gpu", 0)]
                for _ in range(self._poisson(rate * dt / 3600)):
                    self.m_xid.inc(node.name, "48")
                    if g.job is not None:
                        self._fail(g.job, "xid_48_ecc")

    # -- scheduling ------------------------------------------------------------
    def _place(self, job: Job, exclude=frozenset()) -> bool:
        """Two-ended packing to limit fragmentation: partial-node jobs best-fit
        onto the fullest node that fits (scanning from node 0); whole-node and
        gang jobs take empty nodes from the top of the index range down."""
        if job.gpus < GPUS_PER_NODE:
            best = None
            for node in self.nodes:
                if not node.schedulable or node.index in exclude:
                    continue
                free = node.free()
                if free >= job.gpus and (best is None or free < best[0]):
                    best = (free, node)
            if best is None:
                return False
            node = best[1]
            gpus = [g for g in node.gpus if g.job is None][: job.gpus]
            placement = [(node, g) for g in gpus]
        else:
            need = job.gpus // GPUS_PER_NODE
            empty = [n for n in reversed(self.nodes)
                     if n.schedulable and n.index not in exclude and n.free() == GPUS_PER_NODE]
            if len(empty) < need:
                return False
            placement = [(n, g) for n in empty[:need] for g in n.gpus]
        _, _, _, util, (mlo, mhi) = KINDS[job.kind]
        job.util = util
        job.mem = self.rng.uniform(mlo, mhi)
        job.placement = placement
        job.started = self.t
        for _, g in placement:
            g.job = job
        if job.kind != "training" and self.rng.random() < USER_ERROR_P:
            job.fail_at = job.work_left * self.rng.uniform(0.1, 0.9)
        # Scheduler latency: time waiting for capacity. Time held by the tenant's
        # own quota is excluded (tracked separately as quota-held GPUs).
        self.m_wait.observe(self.t - job.submitted - job.quota_held, job.kind)
        self.running.append(job)
        return True

    def _reserve(self, job: Job, reserved: set) -> set:
        """Pick the nodes a starving job will get: the ones closest to having
        enough free GPUs. Nothing else is placed on them until it starts."""
        need = max(1, job.gpus // GPUS_PER_NODE)
        candidates = [n for n in self.nodes if n.schedulable and n.index not in reserved]
        candidates.sort(key=lambda n: (-n.free(), n.index))
        return {n.index for n in candidates[:need]}

    def _schedule(self):
        """FIFO with backfill and per-tenant quotas. A job over its tenant's
        quota waits (pending reason "quota") without blocking anyone else.
        A job that has waited STARVATION_S for capacity gets a node
        reservation (at most MAX_RESERVATIONS at once) so small jobs cannot
        starve it forever; everything else backfills around the reservations."""
        if not self.queue:
            return
        still = []
        reserved: set = set()
        reservations = 0
        used = dict.fromkeys(TENANTS, 0)
        for job in self.running:
            used[job.tenant] += job.gpus
        for job in self.queue:
            if used[job.tenant] + job.gpus > TENANT_QUOTA[job.tenant]:
                job.pending = "quota"
                job.quota_held += self.dt
                still.append(job)
                continue
            if self._place(job, reserved):
                used[job.tenant] += job.gpus
                continue
            job.pending = "capacity"
            still.append(job)
            if reservations < MAX_RESERVATIONS and self.t - job.submitted >= STARVATION_S:
                reserved |= self._reserve(job, reserved)
                reservations += 1
        self.queue = still

    def _release(self, job: Job):
        for _, g in job.placement:
            g.job = None
        job.placement = []
        if job in self.running:
            self.running.remove(job)
        self.m_job_progress.remove(job.id)

    def _fail(self, job: Job, reason: str):
        if job.started is None or job not in self.running:
            return
        self.m_failed.inc(job.tenant, reason)
        left = job.checkpointed_left()
        self._release(job)
        if job.gpus >= 16:
            self._event("failure", f"{job.id} ({job.gpus}-GPU {job.kind}, tenant-{job.tenant}) failed: {reason}")
        if reason != "user_error" and job.retries < MAX_RETRIES:
            retry = Job(job.id + f"-r{job.retries + 1}", job.tenant, job.kind, job.gpus,
                        left, self.t, job.retries + 1)
            self._submit(retry)

    # -- physics & progress ------------------------------------------------------------
    def _step_gpus(self, dt: int):
        alpha = 1 - math.exp(-dt / THERMAL_TAU_S)
        rng = self.rng
        for node in self.nodes:
            if not node.up:
                continue
            for g in node.gpus:
                if g.job is None:
                    g.util = max(0.0, rng.gauss(0.01, 0.005))
                    g.mem = 0.01
                target = IDLE_TEMP_C + node.ambient + TEMP_PER_UTIL_C * g.util + node.thermal_extra * (0.4 + 0.6 * g.util)
                g.temp += (target - g.temp) * alpha + rng.gauss(0, 0.15)
                if g.throttled and g.temp < THROTTLE_OFF_C:
                    g.throttled = False
                elif not g.throttled and g.temp >= THROTTLE_ON_C:
                    g.throttled = True

        finished = []
        for job in self.running:
            speed = min(THROTTLED_SPEED if g.throttled else 1.0 for _, g in job.placement)
            for _, g in job.placement:
                busy = job.util if g.throttled else job.util * speed
                g.util = min(1.0, max(0.0, rng.gauss(busy, 0.02)))
                g.mem = min(1.0, max(0.0, job.mem + rng.gauss(0, 0.005)))
            if speed < 1.0 and job.gpus >= 16 and not job.slow_noted:
                job.slow_noted = True
                hot = sorted({n.name for n, g in job.placement if g.throttled})
                self._event("degradation", f"{job.id} ({job.gpus}-GPU training, tenant-{job.tenant}) "
                            f"running at {speed:.0%} speed: throttled GPUs on {', '.join(hot)}")
            job.work_left -= dt * speed
            self.m_tenant_gpu_s.inc(job.tenant, amount=dt * job.gpus)
            if job.fail_at is not None and job.work_left <= job.fail_at:
                finished.append((job, "user_error"))
            elif job.work_left <= 0:
                finished.append((job, None))
            else:
                self.m_job_progress.set(round(1 - job.work_left / job.work_total, 3), job.id)
        for job, reason in finished:
            if reason:
                self._fail(job, reason)
            else:
                self.m_completed.inc(job.tenant, job.kind)
                self._release(job)

    # -- main loop ----------------------------------------------------------------
    def _warmup(self, seconds: int = WARMUP_S, dt: int = 10):
        """Run the cluster before t=0 so the scenario starts in steady state
        (jobs running, queue populated, GPUs warm) instead of an empty fleet.
        Faults are never active at negative times."""
        for t in range(-seconds, 0, dt):
            self.step(t, dt)
        self.events.clear()

    def step(self, t: int, dt: int):
        self.t = t
        self.dt = dt
        self._apply_faults()
        load = self.scenario.load_at(t)
        noisy = {f.params["tenant"]: f.params for f in self.scenario.faults_of("noisy_tenant", t)}
        for tenant in TENANTS:
            flood = noisy.get(tenant)
            for kind, per_hour in TENANT_RATES[tenant].items():
                kind_mult = 1.0
                if flood and kind in flood.get("kinds", ("finetune", "inference")):
                    kind_mult = flood["multiplier"]
                for _ in range(self._poisson(per_hour * LOAD_SCALE * load * kind_mult * dt / 3600)):
                    self._submit(self._new_job(tenant, kind))
        self._schedule()
        self._ecc_events(dt)
        self._step_gpus(dt)
        self._update_metrics()
