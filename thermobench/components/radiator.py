"""Radiator: emits heat into a room depending on mean water temperature vs room
temperature (Q = rated * ((Tmean - Troom)/nominal_delta_t)^exponent), and cools the
circuit water accordingly."""
from __future__ import annotations

from ..component import (CP_WATER, LPM_TO_KG_S, Component, FieldSpec, PortSpec,
                         register)


@register
class Radiator(Component):
    type_name = "radiator"

    controls = {}
    sensors = {
        "heat_kw": FieldSpec("number", 0.0, unit="kW", description="Heat emitted to the room"),
        "return_temp": FieldSpec("number", 20.0, unit="°C"),
        "mean_temp": FieldSpec("number", 20.0, unit="°C", description="Mean water temperature"),
    }
    params = {
        "rated_power_kw": FieldSpec("number", 2.0, 0.0, 50.0, "kW",
                                    description="Power at nominal_delta_t"),
        "nominal_delta_t": FieldSpec("number", 20.0, 1.0, 60.0, "K",
                                     description="Mean water minus room temp at rated power"),
        "exponent": FieldSpec("number", 1.3, 1.0, 2.0, description="Emission exponent"),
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

    def step(self, dt: float, inputs: dict) -> None:
        supply = inputs.get("supply_temp")
        flow = inputs.get("flow") or 0.0
        room = inputs.get("room_temp")
        if supply is None:
            supply = self._sensors["return_temp"]

        q = 0.0
        ret = supply
        if flow > 1e-6 and room is not None and supply > room:
            rated_w = self._params["rated_power_kw"] * 1000.0
            n_dt = self._params["nominal_delta_t"]
            expo = self._params["exponent"]
            cap = flow * LPM_TO_KG_S * CP_WATER  # W/K transport capacity
            # solve q = min(rated, rated*(tmean-room)/n_dt)^expo with ret = supply - q/cap
            q = min(rated_w, cap * (supply - room))
            for _ in range(30):
                ret_try = supply - q / cap
                tmean = 0.5 * (supply + ret_try)
                d = max(tmean - room, 0.0)
                q_new = min(rated_w, rated_w * (d / n_dt) ** expo)
                if abs(q_new - q) < 1e-9:
                    q = q_new
                    break
                q = q_new
            ret = supply - q / cap

        tmean = 0.5 * (supply + ret)
        self._sensors["heat_kw"] = q / 1000.0
        self._sensors["return_temp"] = ret
        self._sensors["mean_temp"] = tmean
        self._outputs["heat_kw"] = q / 1000.0
        self._outputs["return_temp"] = ret
