"""Command line shared by the factory repo and every stamped adapter repo.

Build stage 1: the simulator and its instrumentation only.

    simulate  run a scenario and print the event log and counter totals
    metrics   run a scenario and print the final /metrics exposition
"""

from __future__ import annotations

import argparse

from .loader import load_adapter

COMMANDS = ("simulate", "metrics")


def _clock(t):
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}"


def _run(adapter, args):
    scenario = adapter.scenarios()[args.scenario or adapter.default_scenario]
    if args.hours:
        scenario.duration_s = int(args.hours * 3600)
    model = adapter.build_model(scenario, args.seed)
    for t in range(10, scenario.duration_s + 1, 10):
        model.step(t, 10)
    return model


def cmd_simulate(adapter, args):
    model = _run(adapter, args)
    for e in getattr(model, "events", []):
        print(f"{_clock(e['t'])}  {e['kind']:<12} {e['text']}")
    totals = {}
    for name, _labels, value in model.registry.collect():
        if name.endswith("_total"):
            totals[name] = totals.get(name, 0.0) + value
    for name, value in sorted(totals.items()):
        print(f"{name:40s} {value:>14,.0f}")


def cmd_metrics(adapter, args):
    model = _run(adapter, args)
    print(model.registry.exposition(), end="")


def main(adapter_dir, argv=None, default_out=None):
    ap = argparse.ArgumentParser(prog="run.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in COMMANDS:
        p = sub.add_parser(name)
        p.add_argument("--scenario", default=None)
        p.add_argument("--seed", type=int, default=42)
        p.add_argument("--hours", type=float, default=None, help="override scenario length")
    args = ap.parse_args(argv)
    adapter = load_adapter(adapter_dir)
    globals()[f"cmd_{args.cmd}"](adapter, args)
    return 0
