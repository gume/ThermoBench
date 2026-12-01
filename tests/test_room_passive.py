"""Rooms are passive: no thermostat, no controls at all.

The only in-room thermostat in the starter kit is the AC unit, which has its own
on/mode/setpoint controls and switches itself. A room merely integrates the heat it
receives and reports its temperature.
"""
from pathlib import Path

import pytest

from thermobench.component import ComponentError, create_component
from thermobench.engine import SimulationEngine

DEMO = str(Path(__file__).resolve().parents[1] / "scenarios" / "demo_house.yaml")


def room():
    return create_component("room", "r1", {"params": {"volume_m3": 40.0, "ua_w_per_k": 40.0,
                                                      "initial_temp": 18.0}})


def step(comp, seconds, dt=1.0, inputs=None):
    for _ in range(int(seconds / dt)):
        comp.step(dt, inputs or {})


def test_room_has_no_controls_and_one_output():
    r = room()
    assert r.controls == {}                       # no thermostat to switch
    assert r.output_ports.keys() == {"temperature"}


def test_room_temperature_follows_heat_only():
    heated = room()
    step(heated, 120, inputs={"heat_kw": 1.0})
    idle = room()
    step(idle, 120, inputs={"heat_kw": 0.0})
    assert heated.sensor_values()["temperature"] > idle.sensor_values()["temperature"]
    # without heat in a cold ambient the room only loses heat
    assert idle.sensor_values()["temperature"] < 18.0


def test_writing_a_room_setpoint_is_rejected_instead_of_ignored():
    engine = SimulationEngine(DEMO)
    with pytest.raises(ComponentError):
        engine.set_control("living", "setpoint", 30.0)


def test_api_rejects_a_room_setpoint(api_client):
    r = api_client.post("/api/components/living/controls/setpoint", json={"value": 30})
    assert r.status_code == 400
    assert "unknown control" in r.get_json()["error"]
    # the room advertises no controls, and its state is still readable
    j = api_client.get("/api/components/living/controls").get_json()
    assert j["controls"] == {} and j["specs"] == {}
    assert "temperature" in api_client.get("/api/components/living/sensors").get_json()["sensors"]


def test_room_type_has_no_controls_in_the_catalogue(api_client):
    types = api_client.get("/api/component-types").get_json()["types"]
    assert types["room"]["controls"] == {}
    assert "temperature" in types["room"]["sensors"]
    # the AC is the component that carries the in-room thermostat
    assert set(types["ac"]["controls"]) == {"on", "mode", "hvac", "setpoint"}


def test_ac_setpoint_is_the_room_thermostat_that_acts():
    def run_ac(setpoint):
        ac = create_component("ac", "ac1", {"params": {"rated_heat_kw": 3.0, "cop": 3.0},
                                            "controls": {"on": True, "mode": "heat",
                                                         "setpoint": setpoint}})
        step(ac, 120, inputs={"room_temp": 18.0})
        return ac.sensor_values()

    # 18 °C room: a 21 °C setpoint asks for heat, a 16 °C setpoint does not
    assert run_ac(21.0)["heat_kw"] > 0.0
    assert run_ac(16.0)["heat_kw"] == 0.0
