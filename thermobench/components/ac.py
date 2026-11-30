"""AC unit used for heating (reverse cycle). On/off + mode + setpoint with hysteresis;
delivered heat ramps with a lag; electrical consumption = heat / COP.

The COP is a function of the outdoor temperature, not a constant: wire the shared
``outside.temperature`` into ``outdoor_temp`` and the unit loses efficiency as it gets
colder (the engine does that wiring by itself when the scenario has one ``outside``
component). Left unwired, the unit keeps its rated COP — the old behaviour."""
from __future__ import annotations

from ..component import Component, FieldSpec, PortSpec, register


@register
class ACUnit(Component):
    type_name = "ac"

    controls = {
        "on": FieldSpec("bool", True, description="Master on/off"),
        "mode": FieldSpec("string", "heat", description="'heat' or 'off'"),
        "setpoint": FieldSpec("number", 22.0, 5.0, 30.0, "°C", description="Room setpoint"),
    }
    sensors = {
        "heat_kw": FieldSpec("number", 0.0, unit="kW", description="Heat delivered to the room"),
        "elec_kw": FieldSpec("number", 0.0, unit="kW", description="Electrical consumption"),
        "running": FieldSpec("bool", False),
        "energy_kwh": FieldSpec("number", 0.0, unit="kWh", description="Electrical energy"),
    }
    params = {
        "rated_heat_kw": FieldSpec("number", 3.5, 0.0, 50.0, "kW"),
        "cop": FieldSpec("number", 3.0, 0.5, 8.0, description="Rated COP at cop_ref_temp"),
        "cop_ref_temp": FieldSpec("number", 7.0, -30.0, 30.0, "°C",
                                  description="Outdoor temperature at which cop applies"),
        "cop_slope": FieldSpec("number", 0.025, 0.0, 0.2, "1/K",
                               description="COP loss per K below cop_ref_temp"),
        "hysteresis_c": FieldSpec("number", 0.5, 0.0, 3.0, "K"),
        "lag_s": FieldSpec("number", 30.0, 0.0, 600.0, "s", description="Delivery ramp"),
    }
    input_ports = {
        "room_temp": PortSpec("input", "number", "°C", combine="last"),
        "outdoor_temp": PortSpec("input", "number", "°C", combine="last",
                                 description="Ambient temperature: derates the COP"),
    }

    def effective_cop(self, outdoor_temp=None) -> float:
        """Rated COP, corrected for the outdoor temperature when it is known."""
        cop = self._params["cop"]
        if outdoor_temp is None:
            return cop
        drop = self._params["cop_slope"] * (self._params["cop_ref_temp"] - outdoor_temp)
        return max(1.0, cop - drop)
    output_ports = {
        "heat_kw": PortSpec("output", "number", "kW"),
    }

    def __init__(self, comp_id, params=None, controls=None):
        super().__init__(comp_id, params, controls)
        self._running = False
        self._delivered = 0.0

    def step(self, dt: float, inputs: dict) -> None:
        room = inputs.get("room_temp")
        outdoor = inputs.get("outdoor_temp")
        on = self._controls["on"]
        mode = str(self._controls["mode"]).lower()
        sp = self._controls["setpoint"]
        hyst = self._params["hysteresis_c"]

        if on and mode == "heat" and room is not None:
            if not self._running and room <= sp - hyst:
                self._running = True
            elif self._running and room >= sp + hyst:
                self._running = False
        else:
            self._running = False

        rated = self._params["rated_heat_kw"] * 1000.0
        target = rated if self._running else 0.0
        lag = self._params["lag_s"]
        self._delivered += (target - self._delivered) * dt / (lag + dt)
        heat = self._delivered
        cop = self.effective_cop(outdoor)
        elec = heat / cop if self._running else 0.0

        self._sensors["running"] = self._running
        self._sensors["heat_kw"] = heat / 1000.0
        self._sensors["elec_kw"] = elec / 1000.0
        self._sensors["energy_kwh"] += elec * dt / 3.6e6
        self._outputs["heat_kw"] = heat / 1000.0
