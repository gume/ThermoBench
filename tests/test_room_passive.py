"""Rooms are passive: no thermostat, no heating logic.

The only in-room thermostat in the starter kit is the AC unit, which has its own
setpoint and switches itself. A room merely integrates the heat it receives.
"""
import pytest

from pathlib import Path

from thermobench.component import create_component
from thermobench.engine import SimulationEngine

DEMO = str(Path(__file__).resolve().parents[1] / "scenarios" / "demo_house.yaml")


def room(setpoint=None):
    controls = {} if setpoint is None else {"setpoint": setpoint}
    return create_component("room", "r1", {"params": {"volume_m3": 40.0, "ua_w_per_k": 40.0,
                                                      "initial_temp": 18.0},
                                           "controls": controls})


def test_room_temperature_ignores_its_setpoint():
    cold = room(10.0)
    warm = room(30.0)
    for _ in range(120):
        cold.step(1.0, {"heat_kw": 1.0})
        warm.step(1.0, {"heat_kw": 1.0})
    assert cold.sensor_values()["temperature"] == warm.sensor_values()["temperature"]


def test_room_has_no_heating_output_and_no_heating_control():
    r = room()
    assert r.output_ports.keys() == {"temperature"}
    assert set(r.controls) == {"setpoint"}             # a reference, nothing else
    assert "on" not in r.controls


def test_writing_the_room_setpoint_changes_nothing_in_the_engine():
    engine = SimulationEngine(DEMO)
    engine.step(60, dt=5)
    before = engine.flat_sensors()
    engine.set_control("living", "setpoint", 30.0)
    engine.step(60, dt=5)
    after = engine.flat_sensors()
    # only the temperature response of the plant moved; no actuator reacted
    assert after["boiler1.burner_on"] == before["boiler1.burner_on"]
    assert after["pump1.flow"] == pytest.approx(before["pump1.flow"])
    baseline = SimulationEngine(DEMO)
    baseline.step(120, dt=5)
    assert after["living.temperature"] == pytest.approx(
        baseline.flat_sensors()["living.temperature"])


def test_ac_setpoint_is_the_one_thermostat_that_matters():
    def run_ac(setpoint):
        ac = create_component("ac", "ac1", {"params": {"rated_heat_kw": 3.0, "cop": 3.0},
                                            "controls": {"on": True, "mode": "heat",
                                                         "setpoint": setpoint}})
        for _ in range(120):
            ac.step(1.0, {"room_temp": 18.0})
        return ac.sensor_values()

    # 18 °C room: a 21 °C setpoint asks for heat, a 16 °C setpoint does not
    assert run_ac(21.0)["heat_kw"] > 0.0
    assert run_ac(16.0)["heat_kw"] == 0.0
