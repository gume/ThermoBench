"""Unit tests for the individual starter components."""
import pytest

from thermobench.component import (ClimateSpec, Component, ComponentError, FieldSpec,
                                   create_component)


def make(ctype, comp_id="t1", params=None, controls=None):
    return create_component(ctype, comp_id, {"params": params or {}, "controls": controls or {}})


def run(comp, seconds, dt=1.0, inputs=None):
    inputs = inputs or {}
    for _ in range(int(seconds / dt)):
        comp.step(dt, inputs)
    return comp.sensor_values()


# ---- boiler ---------------------------------------------------------------
def test_boiler_heats_toward_setpoint_and_delivers_power():
    b = make("boiler", params={"rated_power_kw": 24.0, "tank_l": 10.0, "initial_tank_temp": 20.0},
             controls={"on": True, "setpoint": 60.0})
    s = run(b, 900, inputs={"return_temp": 30.0, "flow": 10.0})
    assert s["tank_temp"] > 55.0
    assert s["supply_temp"] == s["tank_temp"]
    assert s["power_kw"] > 0.0
    assert s["energy_kwh"] > 0.0


def test_boiler_burner_hysteresis_band():
    b = make("boiler", params={"rated_power_kw": 24.0, "tank_l": 5.0, "hysteresis_c": 2.0,
                               "initial_tank_temp": 20.0},
             controls={"on": True, "setpoint": 60.0})
    seen = set()
    for _ in range(3600):
        b.step(1.0, {"return_temp": 30.0, "flow": 10.0})
        seen.add(b.sensor_values()["burner_on"])
        if seen == {True, False}:
            break
    assert seen == {True, False}  # burner cycles within the hysteresis band


def test_boiler_off_cools_down():
    b = make("boiler", params={"initial_tank_temp": 70.0, "standby_loss_kw": 0.5},
             controls={"on": False})
    s = run(b, 3600, inputs={"return_temp": None, "flow": 0.0})
    assert s["tank_temp"] < 70.0
    assert s["burner_on"] is False
    assert s["power_kw"] == 0.0


def test_boiler_burner_stops_but_boiler_stays_on_without_heat_request():
    """Losing the external demand only drops the burner: the boiler keeps running."""
    b = make("boiler", params={"rated_power_kw": 24.0, "tank_l": 300.0,
                               "initial_tank_temp": 40.0, "standby_loss_kw": 0.0},
             controls={"on": True, "heat_request": True, "setpoint": 60.0})
    assert run(b, 60.0, inputs={"flow": 0.0})["burner_on"] is True
    b.set_control("heat_request", False)
    s = run(b, 60.0, inputs={"flow": 0.0})
    assert s["burner_on"] is False
    assert b.control_values()["on"] is True               # the boiler is still on
    assert s["tank_temp"] > 40.0                          # it kept what it had heated
    # the burner comes back when the demand returns, without touching `on`
    b.set_control("heat_request", True)
    assert run(b, 60.0, inputs={"flow": 0.0})["burner_on"] is True


def test_boiler_off_means_no_burner_whatever_the_heat_request():
    b = make("boiler", params={"rated_power_kw": 24.0, "tank_l": 10.0,
                               "initial_tank_temp": 20.0, "standby_loss_kw": 0.0},
             controls={"on": False, "heat_request": True, "setpoint": 60.0})
    s = run(b, 900, inputs={"flow": 0.0})
    assert s["burner_on"] is False
    assert s["tank_temp"] == pytest.approx(20.0)


def test_boiler_heat_request_defaults_to_on():
    b = make("boiler", controls={"on": True, "setpoint": 60.0})
    assert b.control_values()["heat_request"] is True


def test_boiler_max_temp_safety():
    b = make("boiler", params={"rated_power_kw": 24.0, "tank_l": 5.0, "max_temp_c": 80.0,
                               "initial_tank_temp": 20.0, "standby_loss_kw": 0.0},
             controls={"on": True, "setpoint": 90.0})
    s = run(b, 7200, inputs={"return_temp": None, "flow": 0.0})
    assert s["tank_temp"] <= 80.0
    assert s["burner_on"] is False


# ---- pump -------------------------------------------------------------------
def test_pump_ramps_to_rated_flow_and_stops():
    p = make("pump", params={"rated_flow_lpm": 12.0, "ramp_s": 5.0}, controls={"on": True})
    s = run(p, 1.0)
    assert s["flow"] == pytest.approx(12.0 / 5.0, rel=1e-6)  # 1s of ramp
    s = run(p, 10.0)
    assert s["flow"] == pytest.approx(12.0)
    assert s["running"] is True
    p.set_control("on", False)
    s = run(p, 10.0)
    assert s["flow"] == pytest.approx(0.0)
    assert s["running"] is False


def test_the_pump_carries_a_forward_and_a_return_thermometer():
    p = make("pump")
    s = run(p, 10.0, inputs={"flow_temp": 48.0, "return_temp": 39.5})
    assert s["flow_temp"] == pytest.approx(48.0)
    assert s["return_temp"] == pytest.approx(39.5)
    assert s["delta_t"] == pytest.approx(8.5)      # what the circuit gave up


def test_the_pump_reports_no_drop_when_only_the_forward_pipe_is_measured():
    p = make("pump")
    s = run(p, 10.0, inputs={"flow_temp": 48.0})
    assert s["flow_temp"] == pytest.approx(48.0)
    assert s["return_temp"] == pytest.approx(48.0)
    assert s["delta_t"] == pytest.approx(0.0)


def test_a_pump_with_no_thermometers_keeps_its_last_reading():
    """Nothing is wired: the meters read ambient, not zero."""
    p = make("pump")
    s = run(p, 10.0)
    assert s["flow_temp"] == pytest.approx(20.0)
    assert s["delta_t"] == pytest.approx(0.0)


def test_the_return_thermometer_averages_a_manifold_of_emitters():
    """Three radiators come back through one pipe: the meter reads the mix."""
    from thermobench.engine import _combine
    spec = make("pump").input_ports["return_temp"]
    assert spec.combine == "average"
    assert _combine(spec.combine, [40.0, 35.0, 30.0]) == pytest.approx(35.0)


def test_the_forward_pipe_takes_one_source_not_an_average():
    spec = make("pump").input_ports["flow_temp"]
    assert spec.combine == "last"


# ---- mixer ------------------------------------------------------------------
def test_mixer_pulses_move_position_and_clamp():
    m = make("mixer", params={"pulse_rate": 0.1, "lag_s": 0.0, "initial_position": 0.5})
    m.set_control("pulse_open", True)
    run(m, 10.0, inputs={"hot_temp": 70.0, "cold_temp": 40.0})
    assert m.sensor_values()["position"] == pytest.approx(1.0)  # clamped at full hot
    assert m.sensor_values()["supply_temp"] == pytest.approx(70.0)
    m.set_control("pulse_open", False)
    m.set_control("pulse_close", True)
    run(m, 10.0, inputs={"hot_temp": 70.0, "cold_temp": 40.0})
    assert m.sensor_values()["position"] == pytest.approx(0.0)  # clamped at full cold
    assert m.sensor_values()["supply_temp"] == pytest.approx(40.0)


def test_mixer_mid_position_mixes_temperatures():
    m = make("mixer", params={"pulse_rate": 0.1, "lag_s": 0.0, "initial_position": 0.5})
    s = run(m, 5.0, inputs={"hot_temp": 80.0, "cold_temp": 40.0})
    assert s["supply_temp"] == pytest.approx(60.0)


# ---- radiator ---------------------------------------------------------------
def test_radiator_emits_heat_and_cools_water():
    r = make("radiator", params={"rated_power_kw": 2.0, "nominal_delta_t": 20.0, "exponent": 1.3})
    s = run(r, 5.0, inputs={"supply_temp": 60.0, "flow": 10.0, "room_temp": 20.0})
    assert 0.0 < s["heat_kw"] <= 2.0
    assert s["return_temp"] < 60.0
    assert s["mean_temp"] == pytest.approx((60.0 + s["return_temp"]) / 2)


def test_radiator_no_flow_no_heat():
    r = make("radiator", params={"rated_power_kw": 2.0})
    s = run(r, 5.0, inputs={"supply_temp": 60.0, "flow": 0.0, "room_temp": 20.0})
    assert s["heat_kw"] == 0.0
    assert s["return_temp"] == 60.0


def test_radiator_power_grows_with_supply_temp():
    temps = []
    for supply in (40.0, 60.0):
        r = make("radiator", params={"rated_power_kw": 5.0, "nominal_delta_t": 20.0})
        s = run(r, 5.0, inputs={"supply_temp": supply, "flow": 10.0, "room_temp": 20.0})
        temps.append(s["heat_kw"])
    assert temps[1] > temps[0]


# ---- floor heating ------------------------------------------------------------
def test_floor_slab_heats_slowly_and_emits():
    f = make("floor", params={"slab_capacity_kj_per_k": 300.0, "pipe_ua_w_per_k": 500.0,
                              "floor_ua_w_per_k": 9.0, "initial_slab_temp": 22.0})
    s0 = f.sensor_values()["slab_temp"]
    s = run(f, 600, inputs={"supply_temp": 40.0, "flow": 8.0, "room_temp": 20.0})
    assert s["slab_temp"] > s0
    assert s["heat_kw"] > 0.0
    assert s["return_temp"] < 40.0


def test_floor_no_flow_slab_cools_toward_room():
    f = make("floor", params={"initial_slab_temp": 30.0, "floor_ua_w_per_k": 9.0})
    s = run(f, 3600, inputs={"supply_temp": 30.0, "flow": 0.0, "room_temp": 20.0})
    assert s["slab_temp"] < 30.0
    assert s["heat_kw"] > 0.0  # slab still warmer than room


# ---- AC unit ------------------------------------------------------------------
def test_ac_heats_below_setpoint_with_cop():
    a = make("ac", params={"rated_heat_kw": 3.0, "cop": 3.0, "lag_s": 10.0, "hysteresis_c": 0.5},
             controls={"on": True, "mode": "heat", "setpoint": 22.0})
    s = run(a, 300, inputs={"room_temp": 18.0})
    assert s["running"] is True
    assert s["heat_kw"] == pytest.approx(3.0, rel=0.05)
    assert s["elec_kw"] == pytest.approx(s["heat_kw"] / 3.0, rel=0.05)
    assert s["energy_kwh"] > 0.0


def test_ac_stops_above_setpoint_and_when_off():
    a = make("ac", controls={"on": True, "mode": "heat", "setpoint": 22.0})
    s = run(a, 300, inputs={"room_temp": 25.0})
    assert s["running"] is False
    assert s["heat_kw"] == 0.0
    a.set_control("on", False)
    s = run(a, 300, inputs={"room_temp": 10.0})
    assert s["running"] is False


# ---- room ---------------------------------------------------------------------
def test_room_cools_toward_outdoor_without_heat():
    r = make("room", params={"volume_m3": 60.0, "ua_w_per_k": 30.0,
                             "internal_capacity_kj_per_k": 150.0,
                             "outdoor_temp": 0.0, "initial_temp": 20.0})
    s = run(r, 3600, inputs={"heat_kw": 0.0})
    assert s["temperature"] < 20.0
    assert s["loss_kw"] > 0.0


def test_room_warms_with_heat_input():
    r = make("room", params={"volume_m3": 60.0, "ua_w_per_k": 30.0,
                             "internal_capacity_kj_per_k": 150.0,
                             "outdoor_temp": 0.0, "initial_temp": 15.0})
    s = run(r, 7200, inputs={"heat_kw": 3.0})
    assert s["temperature"] > 15.0
    assert s["heat_in_kw"] == pytest.approx(3.0)


def test_room_reaches_equilibrium():
    # at equilibrium: q_in = UA*(T - Tout) -> T = Tout + q/UA
    r = make("room", params={"volume_m3": 60.0, "ua_w_per_k": 30.0,
                             "internal_capacity_kj_per_k": 0.0,
                             "outdoor_temp": 0.0, "initial_temp": 0.0})
    s = run(r, 3600 * 24, dt=60.0, inputs={"heat_kw": 3.0})
    assert s["temperature"] == pytest.approx(100.0, abs=2.0)


# ---- validation -----------------------------------------------------------------
def test_unknown_type_raises():
    with pytest.raises(ComponentError):
        create_component("flux_capacitor", "x1")


def test_unknown_control_and_range_check():
    b = make("boiler", controls={"setpoint": 60.0})
    with pytest.raises(ComponentError):
        b.set_control("nope", 1)
    with pytest.raises(ComponentError):
        b.set_control("setpoint", 999.0)  # above max 90
    b.set_control("on", "off")
    assert b.get_control("on") is False


# ---- the AC's own thermometer --------------------------------------------------
def test_ac_reports_its_own_temperature_with_a_bias():
    """The thermostat reads the room plus its offset, not the room."""
    a = make("ac", params={"sensor_offset_c": 0.6, "sensor_noise_c": 0.0,
                           "sensor_tau_s": 0.0},
             controls={"on": False, "mode": "off", "setpoint": 22.0})
    s = run(a, 120, inputs={"room_temp": 20.0})
    assert s["temp_measured"] == pytest.approx(20.6, abs=0.05)


def test_ac_thermometer_lags_the_room():
    """A sensing element has mass: a step in the room shows up late, not at once."""
    a = make("ac", params={"sensor_offset_c": 0.0, "sensor_noise_c": 0.0,
                           "sensor_tau_s": 300.0},
             controls={"on": False, "mode": "off", "setpoint": 22.0})
    a.step(1.0, {"room_temp": 20.0})              # first sample: starts at the truth
    first = a.sensor_values()["temp_measured"]
    a.step(1.0, {"room_temp": 24.0})              # the room jumps 4 K
    after_one = a.sensor_values()["temp_measured"]
    assert first == pytest.approx(20.0, abs=1e-6)
    assert after_one < 24.0                        # not there yet
    assert after_one > first                       # but moving
    s = run(a, 3600, inputs={"room_temp": 24.0})
    assert s["temp_measured"] == pytest.approx(24.0, abs=0.2)


def test_ac_thermometer_noise_is_reproducible():
    """Same seed, same run: a demo has to look the same twice."""
    def series(seed):
        a = make("ac", params={"sensor_noise_c": 0.3, "sensor_seed": seed},
                 controls={"on": False, "mode": "off"})
        return [run(a, 1, inputs={"room_temp": 20.0})["temp_measured"]
                for _ in range(30)]

    assert series(7) == series(7)
    assert series(7) != series(8)


def test_ac_thermometer_reads_nothing_without_a_room():
    a = make("ac", controls={"on": False, "mode": "off"})
    a.step(1.0, {})
    assert a.sensor_values()["temp_measured"] == 0.0


# ---- the climate declaration ----------------------------------------------------
def test_the_ac_declares_itself_as_a_climate_entity():
    desc = create_component("ac", "ac1").describe_class()
    climate = desc["climate"]
    assert climate["current_temperature"] == "temp_measured"
    assert climate["temperature_control"] == "setpoint"
    assert climate["mode_control"] == "hvac"
    assert climate["modes"] == ["off", "heat"]
    assert climate["action_sensor"] == "running"
    # the controls it names really exist
    assert climate["temperature_control"] in desc["controls"]
    assert climate["mode_control"] in desc["controls"]
    assert climate["current_temperature"] in desc["sensors"]


def test_hvac_is_the_one_control_home_assistant_drives():
    a = make("ac", controls={"on": True, "mode": "heat", "setpoint": 21.0})
    assert a.get_control("hvac") == "heat"
    a.set_control("hvac", "off")
    assert a.get_control("on") is False
    assert a.get_control("hvac") == "off"
    a.set_control("hvac", "heat")
    assert a.get_control("on") is True
    assert a.get_control("mode") == "heat"
    # and it follows the other two when they change
    a.set_control("mode", "off")
    assert a.get_control("hvac") == "off"
    with pytest.raises(ComponentError):
        a.set_control("hvac", "cool")


def test_components_without_a_climate_say_so():
    assert create_component("room", "r1").describe_class()["climate"] is None


def test_a_broken_climate_declaration_fails_at_load():
    class Broken(Component):
        type_name = "broken_climate"
        sensors = {"temp": FieldSpec("number")}
        climate = ClimateSpec(current_temperature="not_there")

    with pytest.raises(ComponentError) as exc:
        Broken("b1")
    assert "current_temperature" in str(exc.value)
