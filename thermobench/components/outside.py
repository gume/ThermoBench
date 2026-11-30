"""Outside temperature: the one place the weather comes from.

Every component that loses heat to the outside (a room through its envelope, an AC
unit through its COP) takes its ambient temperature from this component instead of
carrying a copy of the number. Wire ``outside.temperature`` into those components'
``outdoor_temp`` input and change the weather in one place — or let the engine do it
automatically: if the scenario has exactly one ``outside`` component, every
``outdoor_temp`` input that is not wired explicitly is connected to it.

The curve is a daily sine around ``base_temp``: ``amplitude`` above the mean at
``peak_h`` local sim-hours and ``amplitude`` below it twelve hours later. Simulated
time starts at zero, so ``peak_h`` is "the hour of the first day the scenario would
start at midnight". The ``offset`` control shifts the whole curve while it runs,
which is how you can ask "what if it were 5 K colder?" without touching the scenario.
"""
from __future__ import annotations

import math

from ..component import Component, FieldSpec, PortSpec, register


@register
class Outside(Component):
    type_name = "outside"

    controls = {
        "offset": FieldSpec("number", 0.0, -30.0, 30.0, "K",
                            description="Shift the whole curve, e.g. a cold snap"),
    }
    sensors = {
        "temperature": FieldSpec("number", 4.0, unit="°C",
                                 description="Outdoor air temperature"),
        "mean_temperature": FieldSpec("number", 4.0, unit="°C",
                                      description="Daily mean the curve swings around"),
    }
    params = {
        "base_temp": FieldSpec("number", 4.0, -50.0, 50.0, "°C",
                               description="Daily mean outdoor temperature"),
        "amplitude": FieldSpec("number", 4.0, 0.0, 25.0, "K",
                               description="Half the day/night swing"),
        "period_h": FieldSpec("number", 24.0, 1.0, 168.0, "h",
                              description="Length of one cycle"),
        "peak_h": FieldSpec("number", 15.0, 0.0, 168.0, "h",
                            description="Hour of the cycle at which the curve peaks"),
        "min_temp": FieldSpec("number", -30.0, -60.0, 60.0, "°C",
                              description="Floor, whatever the curve says"),
        "max_temp": FieldSpec("number", 45.0, -60.0, 60.0, "°C",
                              description="Ceiling, whatever the curve says"),
    }
    input_ports = {}
    output_ports = {
        "temperature": PortSpec("output", "number", "°C",
                                description="Outdoor air temperature for every consumer"),
    }

    def __init__(self, comp_id, params=None, controls=None):
        super().__init__(comp_id, params, controls)
        self._elapsed = 0.0
        self._update()

    def step(self, dt: float, inputs: dict) -> None:
        self._elapsed += float(dt)
        self._update()

    def _update(self) -> None:
        period = self._params["period_h"] * 3600.0
        phase = 2.0 * math.pi * ((self._elapsed % period) / period
                                 - self._params["peak_h"] * 3600.0 / period)
        mean = self._params["base_temp"]
        temp = mean + self._params["amplitude"] * math.cos(phase)
        temp += self._controls["offset"]
        temp = min(max(temp, self._params["min_temp"]), self._params["max_temp"])
        self._sensors["temperature"] = temp
        self._sensors["mean_temperature"] = mean + self._controls["offset"]
        self._outputs["temperature"] = temp
