"""Pump: on/off control driving hydraulic circuits. Ramps flow up/down over `ramp_s`.

The pump also carries the two pipe thermometers of its circuit: the forward pipe it
pushes (`flow_temp`) and the return pipe that comes back next to it (`return_temp`).
A pump moves water, it does not make temperature, so both readings come in over
connections — `flow_temp` from whatever feeds the circuit (boiler or mixer outlet) and
`return_temp` from the emitters of that circuit. Unwired, the meters keep their last
reading and report no drop, which is what a pipe with no thermometer on it shows.
"""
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
        "flow_temp": FieldSpec("number", 20.0, unit="°C",
                               description="Forward pipe: the water this pump pushes"),
        "return_temp": FieldSpec("number", 20.0, unit="°C",
                                 description="Return pipe beside it, back from the circuit"),
        "delta_t": FieldSpec("number", 0.0, unit="K",
                             description="Forward minus return: what the circuit gave up"),
    }
    params = {
        "rated_flow_lpm": FieldSpec("number", 12.0, 0.0, 200.0, "L/min"),
        "ramp_s": FieldSpec("number", 5.0, 0.1, 600.0, "s", "Spin-up/down time"),
        "power_w": FieldSpec("number", 60.0, 0.0, 5000.0, "W",
                             description="Electrical power at rated flow"),
    }
    input_ports = {
        # the two thermometers: the forward pipe it pushes, the return pipe beside it
        "flow_temp": PortSpec("input", "number", "°C", combine="last",
                              description="Supply water temperature at the pump"),
        "return_temp": PortSpec("input", "number", "°C", combine="average",
                                description="Return water temperature, averaged over the "
                                            "emitters when several come back to one pump"),
    }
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

        forward = inputs.get("flow_temp")
        back = inputs.get("return_temp")
        if forward is None:
            forward = back if back is not None else self._sensors["flow_temp"]
        if back is None:
            back = forward
        self._sensors["flow_temp"] = float(forward)
        self._sensors["return_temp"] = float(back)
        self._sensors["delta_t"] = float(forward) - float(back)
