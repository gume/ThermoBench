"""AC unit used for heating (reverse cycle). On/off + mode + setpoint with hysteresis;
delivered heat ramps with a lag; electrical consumption = heat / COP.

The COP is a function of the outdoor temperature, not a constant: wire the shared
``outside.temperature`` into ``outdoor_temp`` and the unit loses efficiency as it gets
colder (the engine does that wiring by itself when the scenario has one ``outside``
component). Left unwired, the unit keeps its rated COP — the old behaviour.

Two temperatures come out of it, and they are not the same number:

``room_temp`` (input)     what the room actually is
``temp_measured`` (sensor) what the unit's own thermometer reports

A real thermostat sits on a wall or in the return-air path, so its reading is the room
temperature plus a fixed bias (``sensor_offset_c``), delayed by the thermal mass of the
sensing element (``sensor_tau_s``) and jittered by the ADC (``sensor_noise_c``, gaussian,
reproducible per ``sensor_seed``). That measured value is what the thermostat regulates
on and what the ``climate`` entity shows, so the controls behave like the real thing
instead of like a perfect simulation.
"""
from __future__ import annotations

import random

from ..component import ClimateSpec, Component, ComponentError, FieldSpec, PortSpec, register


@register
class ACUnit(Component):
    type_name = "ac"

    controls = {
        "on": FieldSpec("bool", True, description="Master on/off"),
        "mode": FieldSpec("string", "heat", description="'heat' or 'off'"),
        "hvac": FieldSpec("string", "heat",
                          description="The mode as Home Assistant sees it: 'off' or "
                                      "'heat'; writes through to on + mode"),
        "setpoint": FieldSpec("number", 22.0, 5.0, 30.0, "°C", description="Room setpoint"),
    }
    sensors = {
        "heat_kw": FieldSpec("number", 0.0, unit="kW", description="Heat delivered to the room"),
        "elec_kw": FieldSpec("number", 0.0, unit="kW", description="Electrical consumption"),
        "running": FieldSpec("bool", False),
        "energy_kwh": FieldSpec("number", 0.0, unit="kWh", description="Electrical energy"),
        "temp_measured": FieldSpec("number", 0.0, unit="°C",
                                   description="What the unit's own thermometer reads: "
                                               "room + bias + lag + noise"),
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
        "sensor_offset_c": FieldSpec("number", 0.6, -5.0, 5.0, "K",
                                     description="Bias of the unit's thermometer"),
        "sensor_tau_s": FieldSpec("number", 120.0, 0.0, 3600.0, "s",
                                  description="Thermal lag of the sensing element"),
        "sensor_noise_c": FieldSpec("number", 0.15, 0.0, 3.0, "K",
                                    description="Standard deviation of the reading"),
        "sensor_seed": FieldSpec("number", 0.0, 0.0, 1e9,
                                 description="Seed of the noise: same seed, same run"),
    }
    input_ports = {
        "room_temp": PortSpec("input", "number", "°C", combine="last"),
        "outdoor_temp": PortSpec("input", "number", "°C", combine="last",
                                 description="Ambient temperature: derates the COP"),
    }
    climate = ClimateSpec(
        current_temperature="temp_measured",
        temperature_control="setpoint",
        mode_control="hvac",
        modes=("off", "heat"),
        action_sensor="running",
        name="Air conditioner",
    )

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
        self._measured = None
        self._noise = random.Random(f"{comp_id}:{self._params['sensor_seed']:g}")
        self._sync_hvac()

    # ---- the mode the climate entity drives ------------------------------------
    def _sync_hvac(self) -> None:
        """Keep `hvac` equal to what on + mode mean, whatever changed them."""
        on = bool(self._controls["on"])
        mode = str(self._controls["mode"]).lower()
        self._controls["hvac"] = "heat" if (on and mode == "heat") else "off"

    def set_control(self, name: str, value) -> None:
        super().set_control(name, value)
        if name == "hvac":
            hvac = str(self._controls["hvac"]).lower()
            if hvac not in ("off", "heat"):
                raise ComponentError(
                    f"{self.id}.control.hvac: '{hvac}' is not one of ['off', 'heat']")
            # Home Assistant sends only this one, so it moves the master switch and
            # the mode with it; `off` leaves mode alone, on is what stops the unit
            self._controls["on"] = hvac == "heat"
            if hvac == "heat":
                self._controls["mode"] = "heat"
        self._sync_hvac()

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
        self._update_thermometer(dt, room)

    def _update_thermometer(self, dt: float, room) -> None:
        """Bias, lag and noise: the reading a real unit would report, not the truth."""
        if room is None:
            # no room wired yet: report nothing rather than a fake 0 °C
            self._sensors["temp_measured"] = 0.0
            return
        seen = float(room) + self._params["sensor_offset_c"]
        if self._measured is None:
            self._measured = seen              # start near the truth, no spin-up
        tau = self._params["sensor_tau_s"]
        self._measured += (seen - self._measured) * dt / (tau + dt)
        noise = self._noise.gauss(0.0, self._params["sensor_noise_c"])
        self._sensors["temp_measured"] = self._measured + noise
