"""Boiler: on/off control + temperature setpoint. Heats an internal tank; the flow
temperature leaving the boiler equals the tank temperature.

The boiler has two switches, because a real one has two: the master switch (`on`) and
the heat request of an external thermostat or controller (`heat_request`). While the
boiler is on it runs its own control and cycles the burner; losing the heat request only
stops the burner, the boiler itself stays on. Switching the boiler off stops the burner
for good — nothing regulates it any more.
"""
from __future__ import annotations

from ..component import (CP_WATER, LPM_TO_KG_S, Component, FieldSpec, PortSpec,
                         register)


@register
class Boiler(Component):
    type_name = "boiler"

    controls = {
        "on": FieldSpec("bool", True,
                        description="Master on/off: while on, the boiler runs and "
                                    "regulates its burner"),
        "heat_request": FieldSpec("bool", True,
                                  description="External heat demand (thermostat or "
                                              "controller contact): the burner only fires "
                                              "while it is set. The boiler stays on"),
        "setpoint": FieldSpec("number", 60.0, 5.0, 90.0, "°C",
                              description="Target flow temperature"),
    }
    sensors = {
        "supply_temp": FieldSpec("number", 20.0, unit="°C",
                                 description="Flow temperature leaving the boiler"),
        "tank_temp": FieldSpec("number", 20.0, unit="°C"),
        "burner_on": FieldSpec("bool", False),
        "power_kw": FieldSpec("number", 0.0, unit="kW",
                              description="Thermal power delivered to the water"),
        "energy_kwh": FieldSpec("number", 0.0, unit="kWh",
                                description="Integrated delivered thermal energy"),
    }
    params = {
        "rated_power_kw": FieldSpec("number", 24.0, 0.0, 500.0, "kW"),
        "tank_l": FieldSpec("number", 10.0, 0.1, 2000.0, "L", "Internal water volume"),
        "hysteresis_c": FieldSpec("number", 2.0, 0.0, 10.0, "K", "Burner hysteresis"),
        "max_temp_c": FieldSpec("number", 85.0, 20.0, 110.0, "°C", "Safety limit"),
        "standby_loss_kw": FieldSpec("number", 0.05, 0.0, 5.0, "kW"),
        "initial_tank_temp": FieldSpec("number", 20.0, 0.0, 110.0, "°C"),
    }
    input_ports = {
        "return_temp": PortSpec("input", "number", "°C", combine="average",
                                description="Return water from the circuit"),
        "flow": PortSpec("input", "number", "L/min", combine="sum",
                         description="Total circuit flow driven by the pumps"),
    }
    output_ports = {
        "supply_temp": PortSpec("output", "number", "°C"),
    }

    def __init__(self, comp_id, params=None, controls=None):
        super().__init__(comp_id, params, controls)
        self._sensors["tank_temp"] = self._params["initial_tank_temp"]
        self._sensors["supply_temp"] = self._sensors["tank_temp"]
        self._outputs["supply_temp"] = self._sensors["tank_temp"]
        self._burner = False

    def step(self, dt: float, inputs: dict) -> None:
        ret = inputs.get("return_temp")
        flow = inputs.get("flow") or 0.0
        on = self._controls["on"]
        demand = self._controls["heat_request"]
        sp = self._controls["setpoint"]
        hyst = self._params["hysteresis_c"]
        max_t = self._params["max_temp_c"]
        tank = self._sensors["tank_temp"]

        if on and demand:
            if not self._burner and tank <= sp - hyst:
                self._burner = True
            elif self._burner and tank >= sp:
                self._burner = False
            if tank >= max_t:
                self._burner = False
        else:
            # boiler off: no regulation, the burner stays off. Heat request gone but
            # boiler on: the burner stops, the boiler keeps running.
            self._burner = False

        q_burn = self._params["rated_power_kw"] * 1000.0 if self._burner else 0.0
        q_out = 0.0
        if flow > 0.0 and ret is not None and tank > ret:
            q_out = flow * LPM_TO_KG_S * CP_WATER * (tank - ret)
        loss = self._params["standby_loss_kw"] * 1000.0
        m_cp = self._params["tank_l"] * CP_WATER  # 1 L water ~ 1 kg
        tank += (q_burn - q_out - loss) * dt / m_cp
        tank = max(0.0, min(max_t, tank))

        self._sensors["tank_temp"] = tank
        self._sensors["supply_temp"] = tank
        self._sensors["burner_on"] = self._burner
        self._sensors["power_kw"] = q_out / 1000.0
        self._sensors["energy_kwh"] += q_out * dt / 3.6e6
        self._outputs["supply_temp"] = tank
