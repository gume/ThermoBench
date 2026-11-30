"""The outside temperature is one component, not a number per consumer.

Three things are checked here: the curve itself, the engine's automatic wiring of an
unwired ``outdoor_temp`` input to the single ``outside`` component, and the fact that
a consumer really uses it (the AC unit derates its COP, a room loses heat to it).
"""
import pytest

from thermobench.component import ComponentError, create_component
from thermobench.components.ac import ACUnit
from thermobench.components.outside import Outside
from thermobench.engine import SimulationEngine


def outside(**params):
    return create_component("outside", "out", {"params": params})


def test_the_type_is_registered_and_documented():
    from thermobench.component import component_types
    assert "outside" in component_types()
    desc = Outside.describe_class()
    assert "temperature" in desc["output_ports"]
    assert "temperature" in desc["sensors"]
    assert desc["output_ports"]["temperature"]["unit"] == "°C"


def test_the_curve_swings_around_the_daily_mean():
    o = outside(base_temp=0.0, amplitude=5.0, peak_h=12.0, period_h=24.0)
    # simulated time starts at midnight, which is the coldest hour of the day
    assert o.sensor_values()["temperature"] == pytest.approx(-5.0, abs=1e-6)
    for _ in range(12):                     # 12 x 3600 s = peak_h
        o.step(3600.0, {})
    assert o.sensor_values()["temperature"] == pytest.approx(5.0, abs=1e-3)
    for _ in range(12):                     # a full day later: the trough again
        o.step(3600.0, {})
    assert o.sensor_values()["temperature"] == pytest.approx(-5.0, abs=1e-3)
    assert o.snapshot()["outputs"]["temperature"] == o.sensor_values()["temperature"]
    assert o.sensor_values()["mean_temperature"] == pytest.approx(0.0)


def test_the_minimum_and_maximum_clamp_the_curve():
    o = outside(base_temp=0.0, amplitude=20.0, min_temp=-5.0, max_temp=8.0)
    temps = []
    for _ in range(48):
        o.step(1800.0, {})
        temps.append(o.sensor_values()["temperature"])
    assert min(temps) >= -5.0 and max(temps) <= 8.0


def test_the_offset_control_shifts_the_curve():
    o = outside(base_temp=2.0, amplitude=0.0)
    assert o.sensor_values()["temperature"] == pytest.approx(2.0)
    o.set_control("offset", -4.0)
    o.step(1.0, {})
    assert o.sensor_values()["temperature"] == pytest.approx(-2.0)
    assert o.sensor_values()["mean_temperature"] == pytest.approx(-2.0)


def test_the_amplitude_cannot_be_negative():
    with pytest.raises(ComponentError):
        outside(amplitude=-1.0)


# ---- one outside feeds the others ------------------------------------------------
def house(**over):
    """A boiler-less plant: one outside, one room, one AC unit."""
    sc = {
        "name": "one-outside",
        "time": {"dt": 60.0, "tick_interval": 0.05, "max_dt": 60.0, "history": 100},
        "components": [
            {"id": "out", "type": "outside",
             "params": {"base_temp": -6.0, "amplitude": 0.0}},
            {"id": "living", "type": "room",
             "params": {"volume_m3": 50.0, "ua_w_per_k": 60.0, "initial_temp": 20.0}},
            {"id": "ac1", "type": "ac",
             "controls": {"on": True, "mode": "heat", "setpoint": 21.0}},
        ],
        "connections": [],
    }
    sc.update(over)
    return sc


def test_an_unwired_outdoor_input_is_wired_to_the_outside_component():
    engine = SimulationEngine(house())
    wired = engine.events.events(kind="scenario")[-1]["detail"]["auto_wired"]
    assert "out.temperature -> living.outdoor_temp" in wired
    assert "out.temperature -> ac1.outdoor_temp" in wired
    # the room really loses heat to -6 °C rather than to its own default
    engine.step(1, 60.0)
    snap = engine.components["living"].snapshot()
    assert snap["inputs"]["outdoor_temp"] == pytest.approx(-6.0, abs=1e-6)
    # 60 W/K over 26 K = 1.56 kW
    assert snap["sensors"]["loss_kw"] == pytest.approx(1.56, rel=1e-2)


def test_an_explicit_connection_is_not_overwritten():
    sc = house(connections=[{"from": "living.temperature", "to": "ac1.room_temp"}])
    sc["components"].append({"id": "probe", "type": "outside",
                             "params": {"base_temp": 30.0, "amplitude": 0.0}})
    # two outside components: no automatic wiring at all, the scenario decides
    engine = SimulationEngine(sc)
    wired = engine.events.events(kind="scenario")[-1]["detail"]["auto_wired"]
    assert wired == []
    engine.step(1, 60.0)
    assert engine.components["living"].inputs["outdoor_temp"] is None


def test_a_scenario_without_outside_keeps_the_weather_default():
    sc = house()
    sc["components"] = [c for c in sc["components"] if c["type"] != "outside"]
    sc["weather"] = {"outdoor_temp": 3.5}
    engine = SimulationEngine(sc)
    assert engine.components["living"].get_param("outdoor_temp") == 3.5
    engine.step(1, 60.0)
    assert engine.components["living"].sensor_values()["loss_kw"] == pytest.approx(
        60.0 * (20.0 - 3.5) / 1000.0, rel=1e-3)


# ---- the consumer really uses it ------------------------------------------------
def test_the_ac_derates_its_cop_with_the_outdoor_temperature():
    ac = ACUnit("ac1", {"rated_heat_kw": 3.0, "cop": 3.0, "cop_ref_temp": 7.0,
                        "cop_slope": 0.05, "lag_s": 1.0},
                {"on": True, "mode": "heat", "setpoint": 22.0})
    assert ac.effective_cop(None) == pytest.approx(3.0)
    assert ac.effective_cop(7.0) == pytest.approx(3.0)
    assert ac.effective_cop(-3.0) == pytest.approx(2.5)
    # never below 1.0, however cold it gets
    assert ac.effective_cop(-80.0) == pytest.approx(1.0)


def test_the_ac_draws_more_power_for_the_same_heat_when_it_is_colder():
    def run(outdoor):
        ac = ACUnit("ac1", {"rated_heat_kw": 3.0, "cop": 3.0, "cop_ref_temp": 7.0,
                            "cop_slope": 0.05, "lag_s": 1.0},
                    {"on": True, "mode": "heat", "setpoint": 25.0})
        inputs = {"room_temp": 15.0}
        if outdoor is not None:
            inputs["outdoor_temp"] = outdoor
        for _ in range(10):
            ac.step(30.0, inputs)
        return ac.sensor_values()

    warm = run(10.0)
    cold = run(-10.0)
    assert warm["heat_kw"] == pytest.approx(cold["heat_kw"], rel=1e-6)
    # cop 3.0 at 7 °C, slope 0.05/K: 3.15 at +10 °C, 2.15 at -10 °C
    assert cold["elec_kw"] == pytest.approx(warm["elec_kw"] * 3.15 / 2.15, rel=1e-3)
    assert cold["elec_kw"] > warm["elec_kw"] * 1.4


def test_the_demo_scenario_has_one_outside_and_uses_it():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for name in ("demo_house.yaml", "heatpumpsn_house.yaml"):
        engine = SimulationEngine(str(root / "scenarios" / name))
        outsides = [cid for cid, c in engine.components.items() if c.type_name == "outside"]
        assert len(outsides) == 1, f"{name}: expected exactly one outside component"
        rooms = [cid for cid, c in engine.components.items() if c.type_name == "room"]
        assert rooms, name
        engine.step(1, engine.dt)
        for cid in rooms:
            assert engine.components[cid].inputs["outdoor_temp"] is not None, \
                f"{name}: room {cid} is not wired to {outsides[0]}"
