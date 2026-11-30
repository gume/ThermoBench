"""Simulation engine: wiring, tick loop, live mode, start/stop/restart, history."""
from __future__ import annotations

import math
import threading
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Tuple

from .component import Component, create_component
from .scenario import load_scenario


class EngineError(Exception):
    pass


def _combine(mode: str, values: List[Any]) -> Any:
    if not values:
        return None
    if mode == "sum":
        return sum(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
    if mode == "average":
        nums = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
        return sum(nums) / len(nums) if nums else None
    return values[-1]  # "last"


class SimulationEngine:
    """Runs a scenario: steps components, propagates connections, live mode thread."""

    def __init__(self, source: Any, autostart: bool = False):
        self.source = source
        self._lock = threading.RLock()
        self._listeners: List[Callable[[float, Dict[str, Any]], None]] = []
        self._reload_listeners: List[Callable[["SimulationEngine"], None]] = []
        self._load()
        if autostart:
            self.start_live()

    # ---- loading / wiring ---------------------------------------------------
    def _load(self) -> None:
        scenario = load_scenario(self.source)
        self.scenario = scenario
        self.name = scenario["name"]
        self.components: Dict[str, Component] = {}
        for c in scenario["components"]:
            self.components[c["id"]] = create_component(c["type"], c["id"], c)

        # scenario-level weather default for rooms without explicit outdoor_temp
        outdoor = scenario.get("weather", {}).get("outdoor_temp")
        if outdoor is not None:
            for c in scenario["components"]:
                if c["type"] == "room" and "outdoor_temp" not in (c.get("params") or {}):
                    self.components[c["id"]].set_param("outdoor_temp", outdoor)

        # wiring: comp_id -> input port -> [(source_comp, source_port)]
        self._wiring: Dict[str, Dict[str, List[Tuple[str, str]]]] = {
            cid: {p: [] for p in comp.input_ports} for cid, comp in self.components.items()
        }
        for conn in scenario["connections"]:
            sc, sp = conn["from"].split(".")
            dc, dp = conn["to"].split(".")
            self._wiring[dc][dp].append((sc, sp))

        t = scenario.get("time", {})
        self.dt = float(t.get("dt", 1.0))
        self.tick_interval = float(t.get("tick_interval", 1.0))
        self.max_dt = float(t.get("max_dt", 10.0))
        self.history_len = int(t.get("history", 7200))

        self.sim_time = 0.0
        self.running = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._pending: List[Tuple[float, str, str, Any]] = []  # (due, comp, control, release)
        self.history: deque = deque(maxlen=self.history_len)
        from .mqtt_map import MqttMap
        self.mqtt_map = MqttMap(scenario.get("mqtt"), self.components)
        self._record()

    def _get(self, comp_id: str) -> Component:
        comp = self.components.get(comp_id)
        if comp is None:
            raise EngineError(f"unknown component '{comp_id}' "
                              f"(known: {sorted(self.components)})")
        return comp

    # ---- controls / params ----------------------------------------------------
    def set_control(self, comp_id: str, name: str, value: Any,
                    duration: Optional[float] = None) -> Any:
        with self._lock:
            comp = self._get(comp_id)
            comp.set_control(name, value)
            if duration is not None:
                release = comp.controls[name].default
                self._pending.append((self.sim_time + float(duration), comp_id, name, release))
            return comp.get_control(name)

    def get_control(self, comp_id: str, name: str) -> Any:
        with self._lock:
            return self._get(comp_id).get_control(name)

    def set_param(self, comp_id: str, name: str, value: Any) -> Any:
        with self._lock:
            comp = self._get(comp_id)
            comp.set_param(name, value)
            return comp.get_param(name)

    def get_param(self, comp_id: str, name: str) -> Any:
        with self._lock:
            return self._get(comp_id).get_param(name)

    # ---- stepping ---------------------------------------------------------------
    def _tick(self, dt: float) -> None:
        # 1. release scheduled (momentary) controls that are due
        if self._pending:
            due = [p for p in self._pending if p[0] <= self.sim_time]
            self._pending = [p for p in self._pending if p[0] > self.sim_time]
            for _, cid, name, val in due:
                comp = self.components.get(cid)
                if comp is not None and name in comp.controls:
                    comp._controls[name] = val
        # 2. compute inputs from the output snapshot of the previous tick
        inputs: Dict[str, Dict[str, Any]] = {}
        for cid, comp in self.components.items():
            inp: Dict[str, Any] = {}
            for port, sources in self._wiring[cid].items():
                spec = comp.input_ports[port]
                vals = [self.components[sc]._outputs.get(sp) for sc, sp in sources]
                vals = [v for v in vals if v is not None]
                inp[port] = _combine(spec.combine, vals)
            inputs[cid] = inp
        # 3. step all components (parallel semantics: all read the same snapshot)
        for cid, comp in self.components.items():
            comp.inputs = inputs[cid]
            comp.step(dt, inputs[cid])
        self.sim_time += dt

    def step(self, steps: int = 1, dt: Optional[float] = None) -> float:
        """Advance `steps` steps of `dt` sim-seconds each (sub-stepped for stability)."""
        dt = self.dt if dt is None else float(dt)
        if steps < 1:
            raise EngineError("steps must be >= 1")
        if dt <= 0:
            raise EngineError("dt must be > 0")
        with self._lock:
            for _ in range(int(steps)):
                sub = max(1, int(math.ceil(dt / self.max_dt)))
                h = dt / sub
                for _ in range(sub):
                    self._tick(h)
                self._record()
            return self.sim_time

    def _record(self) -> None:
        flat = self.flat_sensors()
        flat["t"] = self.sim_time
        self.history.append(flat)
        for cb in self._listeners:
            try:
                cb(self.sim_time, {k: v for k, v in flat.items() if k != "t"})
            except Exception:
                pass  # listeners must never break the simulation

    def flat_sensors(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for cid, comp in self.components.items():
            for sname, val in comp.sensor_values().items():
                out[f"{cid}.{sname}"] = val
        return out

    # ---- live mode ----------------------------------------------------------------
    def start_live(self) -> None:
        with self._lock:
            self._start_live_locked()

    def _start_live_locked(self) -> None:
        if self.running:
            return
        self.running = True
        self._stop_event.clear()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._live_loop,
                                            name="thermobench-live", daemon=True)
            self._thread.start()

    def stop_live(self) -> None:
        with self._lock:
            self._stop_live_locked()

    def _stop_live_locked(self) -> None:
        self.running = False
        self._stop_event.set()
        if (self._thread is not None and self._thread.is_alive()
                and threading.current_thread() is not self._thread):
            self._thread.join(timeout=5)

    def _live_loop(self) -> None:
        while not self._stop_event.is_set():
            self.step(1, self.dt)
            self._stop_event.wait(self.tick_interval)

    def restart(self, run: Optional[bool] = None) -> None:
        """Stop, reload the scenario from its source, reset all state.

        `run`: True -> start live mode after reload, False -> stay stopped,
        None -> keep the previous running state.
        """
        with self._lock:
            was = self.running
            self._stop_live_locked()
            self._load()
            self._notify_reload()
            if (was if run is None else bool(run)):
                self._start_live_locked()

    def switch_scenario(self, source: Any, run: Optional[bool] = None) -> None:
        """Replace the running scenario with another one (path, YAML text or dict).

        Reload listeners (MQTT mapping, dashboards) are notified before live mode
        restarts, so they can re-bind to the new components and topics.
        """
        with self._lock:
            was = self.running
            self._stop_live_locked()
            self.source = source
            self._load()
            self._notify_reload()
            if (was if run is None else bool(run)):
                self._start_live_locked()

    def _notify_reload(self) -> None:
        for cb in self._reload_listeners:
            try:
                cb(self)
            except Exception:
                pass  # listeners must never break the simulation

    # ---- listeners / snapshots ------------------------------------------------------
    def add_listener(self, cb: Callable[[float, Dict[str, Any]], None]) -> None:
        """Register a callback invoked after every recorded tick: cb(sim_time, flat_sensors)."""
        self._listeners.append(cb)

    def add_reload_listener(self, cb: Callable[["SimulationEngine"], None]) -> None:
        """Register a callback invoked after the scenario is (re)loaded: cb(engine)."""
        self._reload_listeners.append(cb)

    def status(self) -> dict:
        with self._lock:
            return {
                "name": self.name,
                "running": self.running,
                "sim_time": self.sim_time,
                "dt": self.dt,
                "tick_interval": self.tick_interval,
                "components": len(self.components),
                "connections": len(self.scenario["connections"]),
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "status": self.status(),
                "components": {cid: comp.snapshot() for cid, comp in self.components.items()},
                "connections": list(self.scenario["connections"]),
                "scenario": {"name": self.name,
                             "time": self.scenario.get("time", {}),
                             "weather": self.scenario.get("weather", {})},
            }

    def history_series(self) -> dict:
        with self._lock:
            t = [h.get("t") for h in self.history]
            series: Dict[str, list] = {}
            for h in self.history:
                for k, v in h.items():
                    if k != "t":
                        series.setdefault(k, []).append(v)
            return {"t": t, "series": series}

    def describe_components(self) -> dict:
        return {cid: comp.describe_class() for cid, comp in self.components.items()}
