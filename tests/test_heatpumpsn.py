"""HeatpumpsN controller emulation: firmware control logic, no MQTT."""
import importlib.util
import sys
from pathlib import Path

import pytest

CONTROLLER = (Path(__file__).resolve().parents[1] / "controllers" / "heatpumpsn"
              / "controller.py")


@pytest.fixture(scope="module")
def hpn():
    spec = importlib.util.spec_from_file_location("heatpumpsn_controller", CONTROLLER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make(hpn, boiler=60.0, mix=20.0, ret=25.0):
    ctrl = hpn.HeatpumpsN(hpn.Config())
    ctrl.set_temperature("boiler", boiler)
    ctrl.set_temperature("mix", mix)
    ctrl.set_temperature("return", ret)
    return ctrl


def run(ctrl, seconds, dt=2.0):
    for _ in range(int(round(seconds / dt))):
        ctrl.tick(dt)


def test_demand_drives_heater_and_pump(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/heating_loop_1", "ON")
    run(ctrl, 200)
    assert ctrl.demand["rad1"] is True
    assert ctrl.heater_phys is True
    assert ctrl.pump_phys["rad1"] is True
    assert ctrl.pump_phys["rad2"] is False
    assert ctrl.pump_phys["floor"] is False
    # no floor demand -> the mixer stays shut
    assert ctrl.mix_target_pos == 0.0
    assert ctrl.pos_est_dr == 0.0


def test_anti_short_cycle_at_cold_boot(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/heating_loop_1", "ON")
    run(ctrl, 100)
    assert ctrl.heater_phys is False           # boiler_min_off_ms holds it off
    run(ctrl, 100)
    assert ctrl.heater_phys is True


def test_keepalive_timeout_drops_demand_but_keeps_intent(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/heating_loop_1", "ON")
    run(ctrl, 700)                              # no refresh inside 600 s
    assert ctrl.demand["rad1"] is False
    assert ctrl.intended["rad1"] is True        # raw intent survives
    assert ctrl.error_code == 1101              # ERR_HA_KEEPALIVE_TIMEOUT
    ctrl.handle_command("cmd/heating_loop_1", "ON")   # re-arm
    ctrl.tick(2)
    assert ctrl.demand["rad1"] is True
    assert ctrl.error_code == 0


def test_pump_after_run_does_not_keep_the_heater(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/heating_loop_1", "ON")
    run(ctrl, 200)
    assert ctrl.pump_phys["rad1"] is True
    ctrl.handle_command("cmd/heating_loop_1", "OFF")
    run(ctrl, 100)
    assert ctrl.heater_phys is False             # heater follows the demand only
    assert ctrl.pump_phys["rad1"] is True        # after-run still running
    run(ctrl, 300)                               # > pump_stop_after_heating_s
    assert ctrl.pump_phys["rad1"] is False


def test_floor_warm_up_flush_caps_the_opening(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/floor_heating", "ON")
    run(ctrl, 10)
    assert ctrl.flush_active is True
    assert ctrl.flush_state == "active"
    assert ctrl.mix_target_pos <= 0.2 + 1e-9
    assert ctrl.mix_motion is True and ctrl.mix_dir > 0
    run(ctrl, 30)
    assert ctrl.flush_active is False
    assert ctrl.mix_target_pos > 0.2             # normal control resumes


def test_mixer_opens_while_forward_is_cold_and_stops_at_ceiling(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/floor_heating", "ON")
    run(ctrl, 60)
    assert ctrl.pos_est_dr > 0.0
    run(ctrl, 400)
    assert ctrl.pos_est_dr == pytest.approx(0.85, abs=1e-6)   # mix_max_open_pct
    assert ctrl.mix_motion is False                            # stopped at the ceiling


def test_mixer_closes_when_the_demand_ends(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/floor_heating", "ON")
    run(ctrl, 120)
    assert ctrl.pos_est_dr > 0.3
    ctrl.handle_command("cmd/floor_heating", "OFF")
    run(ctrl, 200)
    assert ctrl.mix_target_pos == 0.0
    assert ctrl.pos_est_dr == pytest.approx(0.0, abs=1e-6)


def test_overshoot_latches_and_recovers(hpn):
    ctrl = make(hpn, mix=40.0)                   # 5 K above the 35 C setpoint
    ctrl.handle_command("cmd/floor_heating", "ON")
    run(ctrl, 4)
    assert ctrl.overshoot is True
    assert ctrl.error_code == 1310               # WARN_MIX_OVERSHOOT
    assert ctrl.mix_target_pos == pytest.approx(0.4)
    run(ctrl, 200)
    assert ctrl.pos_est_dr == pytest.approx(0.4, abs=2e-2)
    ctrl.set_temperature("mix", 33.0)            # setpoint - 1 K recovery
    run(ctrl, 4)
    assert ctrl.overshoot is False
    assert ctrl.error_code == 0


def test_deadband_holds_the_valve_position(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/floor_heating", "ON")
    run(ctrl, 120)
    pos = ctrl.pos_est_dr
    assert 0.4 < pos < 0.85
    ctrl.set_temperature("mix", 35.5)            # inside the 2 K deadband
    ctrl.gradient_mix = 0.0                      # the plant settled, no ramp
    run(ctrl, 10)
    assert ctrl.mix_motion is False
    assert ctrl.mix_target_pos == pytest.approx(pos, abs=0.02)
    assert 0.4 <= ctrl.mix_target_pos <= 0.85    # normal minimum applies on hold


def test_delta_t_collapse_pauses_the_floor(hpn):
    ctrl = make(hpn, mix=35.5, ret=34.5)         # at setpoint, delta-T < 2 K
    ctrl.handle_command("cmd/floor_heating", "ON")
    run(ctrl, 400)
    assert ctrl.pause_active is True
    assert ctrl.demand["floor"] is True          # HA still asks
    assert ctrl.floor_req_prev is False          # but the board does not run it
    assert ctrl.flush_state == "paused_delta_t"


def test_commands_and_setpoint_grid(hpn):
    ctrl = make(hpn)
    assert ctrl.handle_command("cmd/heating_loop_2", "1") is True
    assert ctrl.intended["rad2"] is True
    assert ctrl.handle_command("cmd/heating_loop_2", "off") is True
    assert ctrl.intended["rad2"] is False
    assert ctrl.handle_command("cmd/floor_setpoint", "35.3") is True
    assert ctrl.floor_setpoint == 35.5           # snapped to the 0.5 K grid
    assert ctrl.handle_command("cmd/floor_setpoint", "60") is False   # out of range
    assert ctrl.handle_command("cmd/floor_setpoint", "abc") is False
    assert ctrl.handle_command("cmd/heating_loop_1", "banana") is False
    assert ctrl.floor_setpoint == 35.5


def test_snapshot_publishes_the_firmware_topics(hpn):
    ctrl = make(hpn)
    ctrl.handle_command("cmd/floor_heating", "ON")
    run(ctrl, 30)
    snap = ctrl.snapshot()
    for key in ("state/heating_loop_1", "state/heating_loop_2", "state/floor_heating",
                "state/pump_1_physical", "state/pump_2_physical",
                "state/floor_pump_physical", "state/heater_physical",
                "state/mixer_open", "state/mixer_close", "state/mixer_position",
                "state/temp_boiler", "state/temp_mix", "state/temp_return",
                "state/floor_setpoint", "state/system_error_code"):
        assert key in snap
    assert isinstance(snap["state/mixer_position"], str)
    assert snap["state/floor_heating"] is True
    assert snap["state/temp_boiler"] == 60.0


def test_mqtt_node_route_messages(hpn):
    """The transport layer maps topics onto the logic (no broker needed)."""
    cfg = hpn.Config()

    class FakeClient:
        def __init__(self):
            self.published = []

        def publish(self, topic, payload, retain=False):
            self.published.append((topic, payload, retain))
            return True

    node = hpn.MqttNode(cfg, client=FakeClient())

    class Msg:
        def __init__(self, topic, payload):
            self.topic, self.payload = topic, payload.encode()

    node._on_message(None, None, Msg("heatpumpsn/controller/sim/temp_boiler", "61.5"))
    node._on_message(None, None, Msg("heatpumpsn/controller/sim/temp_mix", "31.2"))
    node._on_message(None, None, Msg("heatpumpsn/controller/sim/temp_return", "29.0"))
    node._on_message(None, None, Msg("heatpumpsn/controller/cmd/floor_heating", "ON"))
    assert node.ctrl.t_boiler == 61.5
    assert node.ctrl.t_mix == 31.2
    assert node.ctrl.t_return == 29.0
    assert node.ctrl.intended["floor"] is True

    node.ctrl.tick(2.0)
    node.publish()
    topics = [t for t, _, _ in node.client.published]
    assert "heatpumpsn/controller/state/floor_heating" in topics
    assert "heatpumpsn/controller/state/temp_boiler" in topics
