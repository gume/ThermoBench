"""The HeatpumpsN controller's Home Assistant entities.

The controller app publishes the firmware's MQTT contract under one base topic and
nothing else knows about it, so these discovery payloads are the only thing that
makes its sensors and switches appear. Two things must hold: every contract value a
client cares about is exposed, and the entities are only published when a controller
actually answers, so a stack without the app shows no dead device.
"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "apps" / "homeassistant" / "bridge" / "controller_entities.py"


@pytest.fixture(scope="module")
def controller():
    pytest.importorskip("paho.mqtt.client")
    spec = importlib.util.spec_from_file_location("tb_hpn_entities", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def payloads(controller):
    import json
    return {topic: json.loads(body) for topic, body in controller.entities().items()}


def test_every_entity_has_a_unique_id_and_one_device(controller):
    found = payloads(controller)
    assert len(found) >= 19
    assert len({cfg["unique_id"] for cfg in found.values()}) == len(found)
    assert {tuple(cfg["device"]["identifiers"]) for cfg in found.values()} == {
        ("heatpumpsn_controller",)}


def test_the_contract_topics_are_the_controller_topics(controller):
    base = controller.BASE
    found = payloads(controller)
    # circuits are switches on cmd/state pairs
    for circuit in ("heating_loop_1", "heating_loop_2", "floor_heating"):
        cfg = found[f"homeassistant/switch/heatpumpsn/{circuit}/config"]
        assert cfg["state_topic"] == f"{base}/state/{circuit}"
        assert cfg["command_topic"] == f"{base}/cmd/{circuit}"
        assert cfg["payload_on"] == "ON" and cfg["payload_off"] == "OFF"
    # the floor setpoint is also writable, as in the firmware
    number = found["homeassistant/number/heatpumpsn/floor_setpoint_cmd/config"]
    assert number["command_topic"] == f"{base}/cmd/floor_setpoint"
    assert number["state_topic"] == f"{base}/state/floor_setpoint"
    assert (number["min"], number["max"], number["step"]) == (15, 55, 0.5)


def test_the_three_probes_are_temperature_sensors(controller):
    found = payloads(controller)
    for probe in ("temp_boiler", "temp_mix", "temp_return"):
        cfg = found[f"homeassistant/sensor/heatpumpsn/{probe}/config"]
        assert cfg["device_class"] == "temperature"
        assert cfg["unit_of_measurement"] == "°C"
        assert cfg["state_class"] == "measurement"


def test_the_diagnostics_do_not_claim_a_state_class(controller):
    """The firmware mixes numbers and words in its telemetry; HA rejects a number."""
    found = payloads(controller)
    for name in ("integrator", "divergence", "flush_state", "system_error_code"):
        cfg = found[f"homeassistant/sensor/heatpumpsn/{name}/config"]
        assert "state_class" not in cfg
        assert cfg["state_topic"].endswith(f"/state/{name}")


def test_the_running_flags_are_binary_sensors(controller):
    found = payloads(controller)
    for name, device_class in (("pump_1_physical", "running"),
                               ("pump_2_physical", "running"),
                               ("floor_pump_physical", "running"),
                               ("heater_physical", "heat")):
        cfg = found[f"homeassistant/binary_sensor/heatpumpsn/{name}/config"]
        assert cfg["device_class"] == device_class
        assert cfg["payload_on"] == "ON" and cfg["payload_off"] == "OFF"


class StubClient:
    """Just enough client for the presence probe: a retained message on subscribe."""

    def __init__(self, retained=None):
        self.retained = retained
        self.on_message = None
        self.subscribed = []

    def subscribe(self, topic):
        self.subscribed.append(topic)
        if self.retained is not None and self.on_message is not None:
            self.on_message(self, None, SimpleNamespace(payload=self.retained))

    def unsubscribe(self, topic):
        pass


def test_presence_comes_from_the_controller_status_topic(controller):
    client = StubClient(retained=b"online")
    assert controller.controller_online(client, timeout=0.5) is True
    assert client.subscribed == [f"{controller.BASE}/status"]
    assert client.on_message is None            # the probe leaves the callback clean


def test_an_offline_controller_is_not_online(controller):
    assert controller.controller_online(StubClient(retained=b"offline"),
                                        timeout=0.2) is False
    assert controller.controller_online(StubClient(), timeout=0.2) is False
