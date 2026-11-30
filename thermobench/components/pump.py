"""Pump: on/off control driving hydraulic circuits. Ramps flow up/down over `ramp_s`."""
from __future__ import annotations

from ..component import Component, FieldSpec, PortSpec, register


@register
class Pump(Component):
    type_name = "pump"

    controls = {
        "on": FieldSpec("bool", True, description="Pump on/off"),
    }
    sensors = {
        "flow": FieldSpec("number", 0.0, unit="L/min", description="Delivered flow"),
        "running": FieldSpec("bool", False),
        "power_w": FieldSpec("number", 0.0, unit="W", description="Electrical power"),
        "energy_kwh": FieldSpec("number", 0.0, unit="kWh", description="Electrical energy"),
    }
    params = {
        "rated_flow_lpm": FieldSpec("number", 12.0, 0.0, 200.0, "L/min"),
        "ramp_s": FieldSpec("number", 5.0, 0.1, 600.0, "s", "Spin-up/down time"),
        "power_w": FieldSpec("number", 60.0, 0.0, 5000.0, "W",
                             description="Electrical power at rated flow"),
    }
    input_ports = {}
    output_ports = {
        "flow": PortSpec("output", "number", "L/min"),
    }

    def step(self, dt: float, inputs: dict) -> None:
        rated = self._params["rated_flow_lpm"]
        target = rated if self._controls["on"] else 0.0
        flow = self._sensors["flow"]
        max_delta = rated * dt / max(self._params["ramp_s"], 1e-9)
        flow += max(-max_delta, min(max_delta, target - flow))
        flow = max(0.0, flow)
        pw = self._params["power_w"] * (flow / rated if rated > 0 else 0.0)
        self._sensors["flow"] = flow
        self._sensors["running"] = bool(self._controls["on"]) and flow > 1e-6
        self._sensors["power_w"] = pw
        self._sensors["energy_kwh"] += pw * dt / 3.6e6
        self._outputs["flow"] = flow
