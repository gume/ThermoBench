"""Scenario-driven MQTT mapping (pure logic, no broker)."""
from pathlib import Path

import pytest

from thermobench.engine import SimulationEngine
from thermobench.mqtt_map import (MqttMap, MqttMapError, PublishRule, SubscribeRule,
                                  _topic_matches, parse_bool_payload)

ROOT = Path(__file__).resolve().parents[1]


def cfg():
    return {
        "subscribe": [
            {"topic": "heatpumpsn/controller/state/heater_physical",
             "component": "boiler1", "control": "on", "kind": "bool"},
            {"topic": "heatpumpsn/controller/state/mixer_open",
             "component": "mixer1", "control": "pulse_open"},
            {"topic": "plant/setpoint/#", "component": "boiler1", "control": "setpoint",
             "kind": "number", "scale": 0.5},
        ],
        "publish": [
            {"topic": "heatpumpsn/controller/sim/temp_boiler", "component": "boiler1",
             "sensor": "supply_temp", "decimals": 2},
            {"topic": "heatpumpsn/controller/state/heater_physical", "component": "boiler1",
             "sensor": "burner_on", "retain": True},
            {"topic": "missing/topic", "component": "boiler1", "sensor": "nope"},
        ],
    }


def test_parse_rules():
    m = MqttMap(cfg(), {"boiler1", "mixer1"})
    assert isinstance(m.subscribe[0], SubscribeRule)
    assert isinstance(m.publish[0], PublishRule)
    assert m.topics() == ["heatpumpsn/controller/state/heater_physical",
                          "heatpumpsn/controller/state/mixer_open", "plant/setpoint/#"]
    assert m.publish[0].decimals == 2
    assert m.publish[1].retain is True


def test_topic_matching_and_wildcards():
    assert _topic_matches("a/b/c", "a/b/c")
    assert _topic_matches("a/+/c", "a/b/c")
    assert not _topic_matches("a/+/c", "a/b/d")
    assert _topic_matches("a/#", "a/b/c/d")
    assert not _topic_matches("a/b", "a/b/c")
    m = MqttMap(cfg(), {"boiler1", "mixer1"})
    assert m.match("plant/setpoint/floor") is not None
    assert m.match("nothing/here") is None


def test_bool_payloads():
    assert parse_bool_payload("ON") is True
    assert parse_bool_payload("1") is True
    assert parse_bool_payload("true") is True
    assert parse_bool_payload("Off") is False
    assert parse_bool_payload("0") is False
    assert parse_bool_payload("false") is False
    assert parse_bool_payload("maybe") is None


def test_control_values():
    m = MqttMap(cfg(), {"boiler1", "mixer1"})
    heater = m.match("heatpumpsn/controller/state/heater_physical")
    assert m.control_value(heater, "ON") is True
    assert m.control_value(heater, b"OFF") is False
    with pytest.raises(MqttMapError):
        m.control_value(heater, "banana")
    sp = m.match("plant/setpoint/floor")
    assert m.control_value(sp, "120") == 60.0  # scale 0.5


def test_payloads_formatting():
    m = MqttMap(cfg(), {"boiler1", "mixer1"})
    out = m.payloads({"boiler1.supply_temp": 61.234, "boiler1.burner_on": True})
    assert ("heatpumpsn/controller/sim/temp_boiler", "61.23", False) in out
    assert ("heatpumpsn/controller/state/heater_physical", "ON", True) in out
    assert all(topic != "missing/topic" for topic, _, _ in out)  # absent sensor skipped


def test_unknown_component_rejected():
    with pytest.raises(MqttMapError):
        MqttMap({"subscribe": [{"topic": "x", "component": "nope", "control": "on"}]},
                {"boiler1"})
    with pytest.raises(MqttMapError):
        MqttMap({"publish": [{"topic": "x", "component": "nope", "sensor": "s"}]},
                {"boiler1"})
    with pytest.raises(MqttMapError):
        MqttMap({"subscribe": [{"topic": "x", "component": "boiler1"}]}, {"boiler1"})


def test_heatpumpsn_scenario_wires_the_firmware_contract():
    engine = SimulationEngine(str(ROOT / "scenarios" / "heatpumpsn_house.yaml"))
    assert engine.name == "heatpumpsn_house"
    topics = engine.mqtt_map.topics()
    for topic in ("heatpumpsn/controller/state/heater_physical",
                  "heatpumpsn/controller/state/pump_1_physical",
                  "heatpumpsn/controller/state/pump_2_physical",
                  "heatpumpsn/controller/state/floor_pump_physical",
                  "heatpumpsn/controller/state/mixer_open",
                  "heatpumpsn/controller/state/mixer_close"):
        assert topic in topics
    published = [r.topic for r in engine.mqtt_map.publish]
    assert published == ["heatpumpsn/controller/sim/temp_boiler",
                         "heatpumpsn/controller/sim/temp_mix",
                         "heatpumpsn/controller/sim/temp_return"]

    # a relay message from the controller reaches the plant
    rule = engine.mqtt_map.match("heatpumpsn/controller/state/pump_2_physical")
    engine.set_control(rule.component, rule.control, engine.mqtt_map.control_value(rule, "ON"))
    assert engine.get_control("pump2", "on") is True

    # and the plant republishes its probes for the controller
    payloads = dict((topic, payload) for topic, payload, _ in
                    engine.mqtt_map.payloads(engine.flat_sensors()))
    assert "heatpumpsn/controller/sim/temp_boiler" in payloads
    assert "heatpumpsn/controller/sim/temp_mix" in payloads
    assert "heatpumpsn/controller/sim/temp_return" in payloads


def test_three_circuits_with_mixer_before_pump():
    engine = SimulationEngine(str(ROOT / "scenarios" / "heatpumpsn_house.yaml"))
    circuits = {c["params"].get("circuit") for c in engine.scenario["components"]
                if c["type"] in ("radiator", "floor")}
    assert circuits == {"rad1", "rad2", "floor"}
    assert engine.get_param("mixer1", "before_pump") is True
    # boiler -> mixer -> pump -> floor on the forward line
    conns = {(c["from"], c["to"]) for c in engine.scenario["connections"]}
    assert ("boiler1.supply_temp", "mixer1.hot_temp") in conns
    assert ("mixer1.supply_temp", "floor_bath.supply_temp") in conns
    assert ("pump3.flow", "floor_bath.flow") in conns


def test_radiator_circuits_feed_several_rooms():
    engine = SimulationEngine(str(ROOT / "scenarios" / "heatpumpsn_house.yaml"))
    conns = {(c["from"], c["to"]) for c in engine.scenario["connections"]}
    rooms = {cid for cid, comp in engine.components.items() if comp.type_name == "room"}
    emitters = {cid: comp.get_param("circuit") for cid, comp in engine.components.items()
                if comp.type_name in ("radiator", "floor")}
    # three rooms on rad1, two on rad2, one floor room
    rad1 = [e for e, c in emitters.items() if c == "rad1"]
    rad2 = [e for e, c in emitters.items() if c == "rad2"]
    assert len(rad1) == 3 and len(rad2) == 2
    assert rooms == {"living", "kitchen", "hall", "bedroom", "office", "bathroom"}
    # every radiator is plumbed to its circuit pump, the boiler and its own room
    for emitter in rad1 + rad2:
        pump = "pump1" if emitters[emitter] == "rad1" else "pump2"
        room = {"rad_living": "living", "rad_kitchen": "kitchen", "rad_hall": "hall",
                "rad_bed": "bedroom", "rad_office": "office"}[emitter]
        assert (f"{pump}.flow", f"{emitter}.flow") in conns
        assert ("boiler1.supply_temp", f"{emitter}.supply_temp") in conns
        assert (f"{emitter}.return_temp", "boiler1.return_temp") in conns
        assert (f"{room}.temperature", f"{emitter}.room_temp") in conns
        assert (f"{emitter}.heat_kw", f"{room}.heat_kw") in conns
    # the boiler still sees each pump's flow exactly once
    boiler_flow_sources = sorted(src for src, dst in conns if dst == "boiler1.flow")
    assert boiler_flow_sources == ["pump1.flow", "pump2.flow", "pump3.flow"]
