"""Room: air temperature sensor. Heat inputs from connected heating units are summed;
the room loses heat to ambient through its envelope (UA).

The room is passive: it has no thermostat and never switches heating itself. It only
integrates the heat its emitters deliver and reports the air temperature, which is what
a controller reads to decide. ``setpoint`` is kept as an inert comfort reference for
dashboards and controllers; writing it never changes the simulation.
"""
from __future__ import annotations

from ..component import Component, FieldSpec, PortSpec, register


@register
class Room(Component):
    type_name = "room"

    AIR_J_PER_M3_K = 1.2 * 1005.0  # volumetric heat capacity of air ~1206 J/(m3*K)

    controls = {
        "setpoint": FieldSpec("number", 21.0, 5.0, 30.0, "°C",
                              description="Comfort reference only: the room has no "
                                          "thermostat and never switches heating. "
                                          "Heating follows the controllers and the AC "
                                          "unit's own setpoint."),
    }
    sensors = {
        "temperature": FieldSpec("number", 18.0, unit="°C", description="Air temperature"),
        "heat_in_kw": FieldSpec("number", 0.0, unit="kW", description="Heat received"),
        "loss_kw": FieldSpec("number", 0.0, unit="kW", description="Envelope loss"),
    }
    params = {
        "volume_m3": FieldSpec("number", 60.0, 1.0, 10000.0, "m3"),
        "ua_w_per_k": FieldSpec("number", 30.0, 0.0, 5000.0, "W/K",
                                description="Envelope loss coefficient"),
        "internal_capacity_kj_per_k": FieldSpec("number", 150.0, 0.0, 100000.0, "kJ/K",
                                                description="Furniture/floor thermal mass"),
        "outdoor_temp": FieldSpec("number", 0.0, -50.0, 50.0, "°C",
                                  description="Ambient (defaults to scenario weather)"),
        "solar_gain_kw": FieldSpec("number", 0.0, 0.0, 100.0, "kW"),
        "initial_temp": FieldSpec("number", 18.0, -30.0, 50.0, "°C"),
    }
    input_ports = {
        "heat_kw": PortSpec("input", "number", "kW", combine="sum",
                            description="Heat inputs from heating units (summed)"),
        "outdoor_temp": PortSpec("input", "number", "°C", combine="last",
                                 description="Optional ambient temperature override"),
    }
    output_ports = {
        "temperature": PortSpec("output", "number", "°C"),
    }

    def __init__(self, comp_id, params=None, controls=None):
        super().__init__(comp_id, params, controls)
        self._sensors["temperature"] = self._params["initial_temp"]
        self._outputs["temperature"] = self._sensors["temperature"]

    def step(self, dt: float, inputs: dict) -> None:
        q_in = (inputs.get("heat_kw") or 0.0) * 1000.0
        tout = inputs.get("outdoor_temp")
        if tout is None:
            tout = self._params["outdoor_temp"]
        t = self._sensors["temperature"]
        c = (self._params["volume_m3"] * self.AIR_J_PER_M3_K
             + self._params["internal_capacity_kj_per_k"] * 1000.0)
        loss = self._params["ua_w_per_k"] * (t - tout)
        solar = self._params["solar_gain_kw"] * 1000.0
        t += (q_in + solar - loss) * dt / c

        self._sensors["temperature"] = t
        self._sensors["heat_in_kw"] = q_in / 1000.0
        self._sensors["loss_kw"] = loss / 1000.0
        self._outputs["temperature"] = t
