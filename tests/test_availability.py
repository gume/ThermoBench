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


# ---- a component that is a thermostat, not a bag of controls --------------------
AC = {
    "type": "ac",
    "sensors": {"temp_measured": {"kind": "number", "unit": "°C"},
                "running": {"kind": "bool"},
                "heat_kw": {"kind": "number", "unit": "kW"}},
    "controls": {"on": {"kind": "bool"},
                 "mode": {"kind": "string"},
                 "hvac": {"kind": "string"},
                 "setpoint": {"kind": "number", "min": 5, "max": 30, "unit": "°C"}},
    "climate": {"name": "Air conditioner", "current_temperature": "temp_measured",
                "temperature_control": "setpoint", "mode_control": "hvac",
                "modes": ["off", "heat"], "action_sensor": "running"},
}


def climate_configs(bridge, components=None):
    b = bridge.Bridge.__new__(bridge.Bridge)
    return b.entities(components or {"ac1": AC}, "house")


def test_a_thermostat_becomes_one_climate_entity(bridge):
    configs = climate_configs(bridge)
    cfg = configs["homeassistant/climate/thermobench/house_ac1/config"]
    assert cfg["component"] == "climate"
    assert cfg["modes"] == ["off", "heat"]
    assert cfg["unique_id"] == "thermobench_house_ac1_climate"


def test_the_climate_shows_the_units_own_thermometer(bridge):
    """Not the room sensor: the reading the device makes, bias and noise included."""
    cfg = climate_configs(bridge)["homeassistant/climate/thermobench/house_ac1/config"]
    assert cfg["current_temperature_topic"] == \
        "thermobench/house/sensors/ac1/temp_measured"


def test_the_climate_drives_the_mode_and_the_target_over_the_control_topics(bridge):
    cfg = climate_configs(bridge)["homeassistant/climate/thermobench/house_ac1/config"]
    # the simulator publishes control values as JSON, so state has to unwrap them
    assert cfg["mode_state_topic"] == "thermobench/house/controls/ac1/hvac"
    assert cfg["mode_state_template"] == "{{ value_json }}"
    assert cfg["mode_command_topic"] == "thermobench/house/control/ac1/hvac/set"
    assert cfg["temperature_state_topic"] == "thermobench/house/controls/ac1/setpoint"
    assert cfg["temperature_command_topic"] == "thermobench/house/control/ac1/setpoint/set"
    assert (cfg["min_temp"], cfg["max_temp"]) == (5, 30)
    assert cfg["action_topic"] == "thermobench/house/sensors/ac1/running"
    assert "heating" in cfg["action_template"]


def test_the_controls_the_climate_owns_are_not_published_twice(bridge):
    configs = climate_configs(bridge)
    names = {topic.split("/")[-2] for topic in configs}
    assert "house_ac1_hvac" not in names        # the climate already carries it
    assert "house_ac1_setpoint" not in names
    # the master switch and the sensors stay their own entities
    assert "house_ac1_on" in names
    assert "house_ac1_temp_measured" in names


def test_components_without_a_climate_get_no_climate_entity(bridge):
    configs = climate_configs(bridge, {"boiler1": {
        "type": "boiler",
        "sensors": {"supply_temp": {"kind": "number", "unit": "°C"}},
        "controls": {"on": {"kind": "bool"}}}})
    assert not [t for t in configs if t.startswith("homeassistant/climate/")]


def test_the_climate_states_the_bare_temperature_unit_home_assistant_accepts(bridge):
    """`°C` is refused outright by HA ("invalid temperature unit")."""
    cfg = climate_configs(bridge)["homeassistant/climate/thermobench/house_ac1/config"]
    assert cfg["temperature_unit"] == "C"
