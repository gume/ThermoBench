"""Headless runner, useful on a remote host without the web UI.

    python3 -m thermobench.cli --scenario scenarios/demo_house.yaml --steps 720
    python3 -m thermobench.cli --scenario ... --live 30 --set boiler1.setpoint=70
"""
from __future__ import annotations

import argparse
import json
import time

from .engine import SimulationEngine


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="thermobench-cli",
                                description="Run the ThermoBench simulation headless")
    p.add_argument("--scenario", required=True, help="path to scenario YAML")
    p.add_argument("--steps", type=int, default=0, help="number of steps to simulate")
    p.add_argument("--dt", type=float, default=None, help="override step size (sim-seconds)")
    p.add_argument("--live", type=float, default=0.0,
                   help="run live mode for this many real seconds")
    p.add_argument("--set", action="append", default=[], metavar="COMP.CONTROL=VALUE",
                   help="set a control before running (repeatable)")
    p.add_argument("--json", action="store_true", help="print full state as JSON")
    args = p.parse_args(argv)

    eng = SimulationEngine(args.scenario)
    for item in args.set:
        ref, _, raw = item.partition("=")
        cid, _, name = ref.partition(".")
        eng.set_control(cid, name, raw)

    if args.live > 0:
        eng.start_live()
        time.sleep(args.live)
        eng.stop_live()
    if args.steps > 0:
        eng.step(args.steps, args.dt)

    if args.json:
        print(json.dumps(eng.snapshot(), indent=2, default=str))
    else:
        st = eng.status()
        print(f"scenario={st['name']} running={st['running']} sim_time={st['sim_time']:.0f}s")
        for cid, comp in eng.components.items():
            print(f"[{comp.type_name}] {cid}")
            for k, v in comp.sensor_values().items():
                if isinstance(v, float):
                    print(f"    {k} = {v:.3f}")
                else:
                    print(f"    {k} = {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
