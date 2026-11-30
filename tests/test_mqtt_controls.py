"""Simulator MQTT layer as seen by an external client (Home Assistant, a pod).

Covers what the HA bridge depends on: control values are published every tick, the
presence flag is announced, and the documented control topics really drive the plant.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from thermobench.engine import SimulationEngine
from thermobench.mqtt_bridge import MqttBridge

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"

pytest.importorskip("paho.mqtt.client")


class FakeClient:
    """Records publishes/subscribes; never talks to a broker."""

    def __init__(self):
        self.published = []
        self.subscribed = []
        self.unsubscribed = []
        self.connected = True

    def is_connected(self):
        return self.connected

    def publish(self, topic, payload=None, retain=False, qos=0):
        self.published.append((topic, payload, retain))
        return SimpleNamespace(rc=0)

    def subscribe(self, topic):
        self.subscribed.append(topic)

    def unsubscribe(self, topic):
        self.unsubscribed.append(topic)

    def payloads(self, prefix=""):
        return [(t, p) for t, p, _r in self.published if t.startswith(prefix)]


class FakeMsg:
    def __init__(self, topic, payload):
        self.topic = topic
        self.payload = payload.encode()


@pytest.fixture
def bridge(scenario_path):
    engine = SimulationEngine(scenario_path)
    b = MqttBridge(engine, "127.0.0.1")
    b.client = FakeClient()
    return b


def test_tick_publishes_control_values(bridge):
    bridge._on_tick(0.0, bridge.engine.flat_sensors())
    controls = dict(bridge.client.payloads(f"thermobench/{bridge.engine.name}/controls/"))
    assert controls, "controls must be published for external clients"
    assert "thermobench/demo_house/controls/boiler1/on" in controls
    assert controls["thermobench/demo_house/controls/boiler1/on"] == "true"
    # numeric controls are JSON numbers, so a client can use them directly
    assert json.loads(controls["thermobench/demo_house/controls/boiler1/setpoint"]) > 0


def test_bool_sensors_publish_json_booleans(bridge):
    """Discovery declares payload_on "true"; a str(True) payload leaves it 'unknown'."""
    bridge._on_tick(0.0, bridge.engine.flat_sensors())
    sensors = dict(bridge.client.payloads(f"thermobench/{bridge.engine.name}/sensors/"))
    bools = {f"{cid}.{sname}"
             for cid, comp in bridge.engine.components.items()
             for sname, spec in comp.sensors.items() if spec.kind == "bool"}
    assert bools, "the demo scenario must have on/off sensors to cover this"
    for key in sorted(bools):
        payload = sensors[f"thermobench/demo_house/sensors/{key.replace('.', '/')}"]
        assert payload in ("true", "false"), f"{key} published {payload!r}"
    # numbers stay plain values, not JSON strings
    assert isinstance(sensors["thermobench/demo_house/sensors/boiler1/supply_temp"],
                      (int, float))


def test_tick_announces_presence_once(bridge):
    bridge._on_tick(0.0, {})
    bridge._on_tick(2.0, {})
    status = [p for p in bridge.client.payloads("thermobench/demo_house/status")]
    assert status == [("thermobench/demo_house/status", "online")]


def test_control_set_topic(bridge):
    bridge._on_message(None, None, FakeMsg("thermobench/demo_house/control/boiler1/setpoint",
                                           "55"))
    assert bridge.engine.get_control("boiler1", "setpoint") == 55.0
    bridge._on_message(None, None, FakeMsg("thermobench/demo_house/control/boiler1/on",
                                           "false"))
    assert bridge.engine.get_control("boiler1", "on") is False


def test_param_topic(bridge):
    bridge._on_message(None, None, FakeMsg("thermobench/demo_house/param/boiler1/hysteresis_c",
                                           "2.5"))
    assert bridge.engine.get_param("boiler1", "hysteresis_c") == 2.5


def test_pulse_topic_releases_the_control(bridge):
    engine = bridge.engine
    bridge._on_message(None, None,
                       FakeMsg("thermobench/demo_house/control/mixer1/pulse_open/pulse", "5"))
    assert engine.get_control("mixer1", "pulse_open") is True
    engine.step(3, dt=1.0)          # inside the pulse window
    assert engine.get_control("mixer1", "pulse_open") is True
    engine.step(4, dt=1.0)          # past it: the simulator released it
    assert engine.get_control("mixer1", "pulse_open") is False


def test_subscribes_to_pulse_topics(bridge):
    bridge.client.subscribed.clear()
    bridge._subscribe_all()
    assert "thermobench/demo_house/control/+/+/pulse" in bridge.client.subscribed
    assert "thermobench/demo_house/control/+/+/set" in bridge.client.subscribed


def test_presence_moves_with_a_scenario_switch(bridge):
    bridge._on_tick(0.0, {})
    bridge.engine.switch_scenario(str(SCENARIOS / "heatpumpsn_house.yaml"))
    bridge._on_tick(0.0, {})
    topics = [t for t, _p, _r in bridge.client.published if t.endswith("/status")]
    assert ("thermobench/demo_house/status", "offline") in [(t, p) for t, p, _r in
                                                            bridge.client.published]
    assert f"thermobench/{bridge.engine.name}/status" in topics
