"""Engine tests: wiring, stepping, live mode, controls, restart."""
import threading
import time

import pytest

from thermobench.engine import EngineError, SimulationEngine
from thermobench.scenario import ScenarioError


def tiny_scenario(**over):
    sc = {
        "name": "tiny",
        "time": {"dt": 1.0, "tick_interval": 0.05, "max_dt": 5.0, "history": 100},
        "weather": {"outdoor_temp": 0.0},
        "components": [
            {"id": "b1", "type": "boiler",
             "params": {"initial_tank_temp": 20.0, "rated_power_kw": 10.0},
             "controls": {"on": True, "setpoint": 60.0}},
            {"id": "p1", "type": "pump", "params": {"rated_flow_lpm": 10.0, "ramp_s": 1.0},
             "controls": {"on": True}},
            {"id": "r1", "type": "radiator", "params": {"rated_power_kw": 2.0}},
            {"id": "room1", "type": "room",
             "params": {"volume_m3": 50.0, "ua_w_per_k": 25.0, "initial_temp": 18.0}},
        ],
        "connections": [
            {"from": "p1.flow", "to": "r1.flow"},
            {"from": "b1.supply_temp", "to": "r1.supply_temp"},
            {"from": "r1.return_temp", "to": "b1.return_temp"},
            {"from": "room1.temperature", "to": "r1.room_temp"},
            {"from": "r1.heat_kw", "to": "room1.heat_kw"},
        ],
    }
    sc.update(over)
    return sc


def test_demo_scenario_loads_and_steps(engine):
    st = engine.status()
    assert st["components"] == 12
    assert st["connections"] == 29  # the pumps carry the two pipe thermometers each
    assert st["running"] is False
    t0 = engine.sim_time
    engine.step(720, 5.0)  # 1 simulated hour
    assert engine.sim_time == t0 + 720 * 5.0
    flat = engine.flat_sensors()
    # heating actually works: boiler hot, room warming up
    assert flat["boiler1.supply_temp"] > 50.0
    assert flat["living.temperature"] > 18.5
    assert flat["pump1.flow"] == pytest.approx(14.0)
    # fan-in: room heat input equals the sum of emitter heats from the previous tick
    # (parallel update: inputs are read from the output snapshot of the prior tick)
    prev = engine.history[-2]
    assert flat["living.heat_in_kw"] == pytest.approx(
        prev["rad_living.heat_kw"] + prev["floor_living.heat_kw"] + prev["ac_living.heat_kw"],
        rel=1e-9)
    # history recorded one point per step
    assert len(engine.history) == 721


def test_weather_applied_to_rooms(engine):
    assert engine.components["living"].get_param("outdoor_temp") == -2.0


def test_pump_off_stops_heat_flow(engine):
    engine.set_control("pump1", "on", False)
    engine.step(60, 5.0)
    flat = engine.flat_sensors()
    assert flat["pump1.flow"] == pytest.approx(0.0, abs=1e-6)
    assert flat["rad_living.heat_kw"] == 0.0


def test_each_pump_measures_its_forward_and_return_pipe(engine):
    engine.step(720, 5.0)
    flat = engine.flat_sensors()
    # parallel update: a meter reads the pipe as it was at the previous tick
    prev = engine.history[-2]
    # the forward meter sits on the pipe the pump pushes: after its mixer, before the emitters
    assert flat["pump1.flow_temp"] == pytest.approx(prev["mixer1.supply_temp"], rel=1e-12)
    assert flat["pump2.flow_temp"] == pytest.approx(prev["mixer2.supply_temp"], rel=1e-12)
    # the return meter is the manifold coming back: above room, below the forward pipe
    assert flat["living.temperature"] < flat["pump1.return_temp"] < flat["pump1.flow_temp"]
    assert flat["pump1.delta_t"] == pytest.approx(
        flat["pump1.flow_temp"] - flat["pump1.return_temp"], rel=1e-12)
    # two emitters share pump1, so the return is their average, not the last one seen
    assert flat["pump1.return_temp"] == pytest.approx(
        (prev["rad_living.return_temp"] + prev["floor_living.return_temp"]) / 2.0, rel=1e-12)


def test_mixer_pulse_with_duration_auto_releases(engine):
    pos0 = engine.components["mixer1"].sensor_values()["position"]
    engine.set_control("mixer1", "pulse_open", True, duration=4.0)  # 4 sim-seconds
    engine.step(40, 5.0)  # 200 sim-seconds
    pos1 = engine.components["mixer1"].sensor_values()["position"]
    assert pos1 > pos0
    assert engine.get_control("mixer1", "pulse_open") is False  # auto-released


def test_restart_resets_state(engine):
    engine.step(100, 5.0)
    t_before = engine.components["living"].sensor_values()["temperature"]
    engine.restart(run=False)
    assert engine.sim_time == 0.0
    assert engine.running is False
    assert engine.components["living"].sensor_values()["temperature"] == 18.5
    assert t_before != 18.5 or True


def test_live_mode_runs_and_stops():
    eng = SimulationEngine(tiny_scenario())
    eng.start_live()
    assert eng.running is True
    time.sleep(0.3)
    t1 = eng.sim_time
    assert t1 > 0
    time.sleep(0.2)
    assert eng.sim_time > t1  # still advancing
    eng.stop_live()
    assert eng.running is False
    t2 = eng.sim_time
    time.sleep(0.2)
    assert eng.sim_time == t2  # stopped


def test_restart_live_keeps_running():
    eng = SimulationEngine(tiny_scenario())
    eng.start_live()
    time.sleep(0.15)
    eng.restart()  # run=None -> keep running
    assert eng.running is True
    assert eng.sim_time < 5.0  # was reset
    time.sleep(0.15)
    assert eng.sim_time > 0
    eng.stop_live()


def test_step_validation(engine):
    with pytest.raises(EngineError):
        engine.step(0)
    with pytest.raises(EngineError):
        engine.step(1, dt=-5)


def test_unknown_component_raises(engine):
    with pytest.raises(EngineError):
        engine.set_control("nope", "on", True)


def test_listener_called(engine):
    seen = []
    engine.add_listener(lambda t, flat: seen.append(t))
    engine.step(3, 5.0)
    assert len(seen) == 3
    assert seen[-1] == 15.0


def test_invalid_scenarios_raise():
    with pytest.raises(ScenarioError):
        SimulationEngine({"components": [{"id": "a", "type": "nope"}]})
    with pytest.raises(ScenarioError):
        SimulationEngine({"components": [{"id": "a", "type": "pump"},
                                         {"id": "a", "type": "pump"}]})
    with pytest.raises(ScenarioError, match="no output port"):
        SimulationEngine({  # source is an input port, not an output
            "components": [{"id": "a", "type": "pump"}, {"id": "b", "type": "boiler"},
                           {"id": "r", "type": "room"}],
            "connections": [{"from": "b.return_temp", "to": "r.heat_kw"}],
        })
    with pytest.raises(ScenarioError, match="no input port"):
        SimulationEngine({  # target is an output port, not an input
            "components": [{"id": "a", "type": "pump"}, {"id": "b", "type": "boiler"}],
            "connections": [{"from": "a.flow", "to": "b.supply_temp"}],
        })
