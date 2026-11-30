"""Availability per entry, with the per-scenario flag kept.

The simulator publishes two presence flags: `{prefix}/{sim}/status` for the scenario
(covered by the MQTT last-will) and `{prefix}/{sim}/components/{component}/status`
for each component. Home Assistant discovery lists both and combines them with
`availability_mode: all`, so a component that a scenario switch removed goes
unavailable on its own instead of keeping its last value forever.
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_PY = ROOT / "apps" / "homeassistant" / "bridge" / "bridge.py"


def load_bridge():
    spec = importlib.util.spec_from_file_location("tb_ha_bridge", BRIDGE_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bridge():
    return load_bridge()


# ---- the simulator side ----------------------------------------------------------
def test_the_bridge_publishes_one_status_topic_per_component():
    from thermobench.mqtt_bridge import component_status_topic
    assert component_status_topic("thermobench", "house", "boiler1") == \
        "thermobench/house/components/boiler1/status"
    assert component_status_topic("/tb/", "house", "boiler1") == \
        "tb/house/components/boiler1/status"


def test_the_bridge_tracks_the_component_set_it_announced(scenario_path):
    """Reloading a scenario with fewer components must retire the missing ones."""
    from thermobench.mqtt_bridge import MqttBridge
    published = []

    class Client:
        def publish(self, topic, payload=None, retain=False):
            published.append((topic, payload, retain))

        def is_connected(self):
            return True

    bridge = MqttBridge.__new__(MqttBridge)          # no broker needed
    bridge.prefix = "thermobench"
    bridge.client = Client()
    bridge._announced_sim = None
    bridge._announced_components = set()
    from thermobench.engine import SimulationEngine
    bridge.engine = SimulationEngine(scenario_path)

    bridge._announce(bridge.engine.name)
    online = {t for t, p, _ in published if p == "online"}
    sim = bridge.engine.name
    assert f"thermobench/{sim}/status" in online
    assert f"thermobench/{sim}/components/boiler1/status" in online
    assert bridge._announced_components == set(bridge.engine.components)

    # a scenario switch that drops every component retires them individually
    bridge.engine.switch_scenario({"name": sim, "components": [], "connections": []})
    published.clear()
    bridge._announce(sim)
    offline = {t for t, p, _ in published if p == "offline"}
    assert f"thermobench/{sim}/components/boiler1/status" in offline
    assert bridge._announced_components == set()


# ---- the Home Assistant side ------------------------------------------------------
def test_every_entity_declares_both_availability_topics(bridge):
    topics = bridge.availability_for("house", "boiler1")
    assert [t["topic"] for t in topics] == [
        "thermobench/house/status",
        "thermobench/house/components/boiler1/status",
    ]
    assert all(t["payload_available"] == "online" for t in topics)
    assert all(t["payload_not_available"] == "offline" for t in topics)


def test_the_scenario_flag_is_kept_on_its_own(bridge):
    topics = bridge.availability_for("house")
    assert [t["topic"] for t in topics] == ["thermobench/house/status"]


def test_discovery_configs_carry_one_availability_entry_per_component(bridge):
    components = {
        "boiler1": {"type": "boiler",
                    "sensors": {"supply_temp": {"kind": "number", "unit": "°C"},
                                "burner_on": {"kind": "bool"}},
                    "controls": {"on": {"kind": "bool"},
                                 "setpoint": {"kind": "number", "min": 20, "max": 80}}},
    }
    b = bridge.Bridge.__new__(bridge.Bridge)         # no MQTT client needed
    configs = b.entities(components, "house")
    assert len(configs) == 4                          # 2 sensors + 2 controls
    for payload in configs.values():
        assert "availability_topic" not in payload    # the singular form is gone
        topics = [a["topic"] for a in payload["availability"]]
        assert topics == ["thermobench/house/status",
                          "thermobench/house/components/boiler1/status"]
        assert payload["availability_mode"] == "all"


def test_the_simulator_publishes_what_the_bridge_expects():
    """The two halves of the contract are written in different files: check them."""
    from thermobench.mqtt_bridge import component_status_topic
    published = component_status_topic("thermobench", "house", "boiler1")
    expected = load_bridge().availability_for("house", "boiler1")[1]["topic"]
    assert published == expected
