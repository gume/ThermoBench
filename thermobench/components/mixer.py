"""Three-way mixer valve with pulsed open/close control.

position 1.0 = fully hot (boiler water), 0.0 = fully recirculated return water.
The pulsed controls move the position at `pulse_rate` while active; the valve has a
small actuator/thermal lag on the resulting supply temperature."""
from __future__ import annotations

from ..component import Component, FieldSpec, PortSpec, register


@register
class ThreeWayMixer(Component):
    type_name = "mixer"

    controls = {
        "pulse_open": FieldSpec("bool", False, momentary=True,
                                description="Pulse: move valve towards hot"),
        "pulse_close": FieldSpec("bool", False, momentary=True,
                                 description="Pulse: move valve towards cold/return"),
    }
    sensors = {
        "position": FieldSpec("number", 0.5, unit="0..1",
                              description="1 = full hot, 0 = full return"),
        "supply_temp": FieldSpec("number", 20.0, unit="°C",
                                 description="Mixed supply temperature to the circuit"),
    }
    params = {
        "pulse_rate": FieldSpec("number", 0.1, 0.001, 1.0, "1/s",
                                description="Position change per second while pulsed"),
        "lag_s": FieldSpec("number", 3.0, 0.0, 120.0, "s", "Actuator/thermal lag"),
        "initial_position": FieldSpec("number", 0.5, 0.0, 1.0),
        "before_pump": FieldSpec("bool", False,
                                 description="Plumbing/layout hint: mixer sits before the "
                                             "pump on the forward line"),
    }
    input_ports = {
        "hot_temp": PortSpec("input", "number", "°C", combine="last",
                             description="Hot port (from boiler)"),
        "cold_temp": PortSpec("input", "number", "°C", combine="average",
                              description="Cold port (circuit return)"),
    }
    output_ports = {
        "supply_temp": PortSpec("output", "number", "°C"),
    }

    def __init__(self, comp_id, params=None, controls=None):
        super().__init__(comp_id, params, controls)
        self._position = self._params["initial_position"]
        self._sensors["position"] = self._position

    def step(self, dt: float, inputs: dict) -> None:
        po = self._controls["pulse_open"]
        pc = self._controls["pulse_close"]
        rate = self._params["pulse_rate"]
        if po and not pc:
            self._position += rate * dt
        elif pc and not po:
            self._position -= rate * dt
        self._position = max(0.0, min(1.0, self._position))

        hot = inputs.get("hot_temp")
        cold = inputs.get("cold_temp")
        cur = self._sensors["supply_temp"]
        if hot is None:
            hot = cur
        if cold is None:
            cold = hot
        target = self._position * hot + (1.0 - self._position) * cold
        lag = self._params["lag_s"]
        supply = target if lag <= 0 else cur + (target - cur) * dt / (lag + dt)

        self._sensors["position"] = self._position
        self._sensors["supply_temp"] = supply
        self._outputs["supply_temp"] = supply
