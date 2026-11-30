"""Floor heating pipes embedded in a concrete slab. The slab has a large thermal mass,
so the room response is slow; water exchanges heat with the slab, the slab with the room."""
from __future__ import annotations

from ..component import (CP_WATER, LPM_TO_KG_S, Component, FieldSpec, PortSpec,
                         register)


@register
class FloorHeating(Component):
    type_name = "floor"

    controls = {}
    sensors = {
        "heat_kw": FieldSpec("number", 0.0, unit="kW", description="Heat emitted to the room"),
        "slab_temp": FieldSpec("number", 20.0, unit="°C", description="Slab temperature"),
        "return_temp": FieldSpec("number", 20.0, unit="°C"),
    }
    params = {
        "rated_power_kw": FieldSpec("number", 3.0, 0.0, 50.0, "kW"),
        "slab_capacity_kj_per_k": FieldSpec("number", 250.0, 1.0, 100000.0, "kJ/K",
                                            description="Slab thermal mass"),
        "pipe_ua_w_per_k": FieldSpec("number", 400.0, 1.0, 100000.0, "W/K",
                                     description="Water-to-slab conductance"),
        "floor_ua_w_per_k": FieldSpec("number", 8.0, 0.1, 1000.0, "W/K",
                                      description="Slab-to-room conductance"),
        "initial_slab_temp": FieldSpec("number", 20.0, 0.0, 60.0, "°C"),
        "circuit": FieldSpec("string", "main", description="Hydraulic circuit name"),
    }
    input_ports = {
        "supply_temp": PortSpec("input", "number", "°C", combine="last"),
        "flow": PortSpec("input", "number", "L/min", combine="last"),
        "room_temp": PortSpec("input", "number", "°C", combine="last"),
    }
    output_ports = {
        "return_temp": PortSpec("output", "number", "°C"),
        "heat_kw": PortSpec("output", "number", "kW"),
    }

    def __init__(self, comp_id, params=None, controls=None):
        super().__init__(comp_id, params, controls)
        self._sensors["slab_temp"] = self._params["initial_slab_temp"]

    def step(self, dt: float, inputs: dict) -> None:
        supply = inputs.get("supply_temp")
        flow = inputs.get("flow") or 0.0
        room = inputs.get("room_temp")
        if supply is None:
            supply = self._sensors["return_temp"]
        slab = self._sensors["slab_temp"]

        if flow > 1e-6:
            cap = flow * LPM_TO_KG_S * CP_WATER
            q_water = min(cap, self._params["pipe_ua_w_per_k"]) * (supply - slab)
            ret = supply - q_water / cap
        else:
            q_water = 0.0
            ret = supply

        if room is None:
            room = slab
        q_room = self._params["floor_ua_w_per_k"] * (slab - room)
        q_room = min(q_room, self._params["rated_power_kw"] * 1000.0)

        c_slab = self._params["slab_capacity_kj_per_k"] * 1000.0
        slab += (q_water - q_room) * dt / c_slab

        self._sensors["slab_temp"] = slab
        self._sensors["heat_kw"] = q_room / 1000.0
        self._sensors["return_temp"] = ret
        self._outputs["heat_kw"] = q_room / 1000.0
        self._outputs["return_temp"] = ret
