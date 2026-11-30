"""Scenario loading/validation tests."""
import pytest

from thermobench.scenario import ScenarioError, load_scenario


VALID = {
    "name": "s",
    "components": [
        {"id": "p", "type": "pump"},
        {"id": "r", "type": "room"},
    ],
    "connections": [{"from": "p.flow", "to": "r.heat_kw"}],  # valid: output -> input (sum)
}


def test_valid_dict_scenario():
    sc = load_scenario(VALID)
    assert sc["name"] == "s"
    assert len(sc["components"]) == 2
    assert sc["connections"] == [{"from": "p.flow", "to": "r.heat_kw"}]


def test_yaml_string_and_file(tmp_path, scenario_path):
    yaml_text = """
name: from_text
components:
  - id: p1
    type: pump
"""
    sc = load_scenario(yaml_text)
    assert sc["name"] == "from_text"

    f = tmp_path / "sc.yaml"
    f.write_text(yaml_text)
    assert load_scenario(str(f))["name"] == "from_text"

    sc = load_scenario(scenario_path)
    assert sc["name"] == "demo_house"


def test_missing_file_raises():
    with pytest.raises(ScenarioError):
        load_scenario("/nonexistent/path.yaml")


def test_duplicate_id_raises():
    bad = {"components": [{"id": "x", "type": "pump"}, {"id": "x", "type": "pump"}]}
    with pytest.raises(ScenarioError, match="duplicate"):
        load_scenario(bad)


def test_unknown_type_raises():
    with pytest.raises(ScenarioError, match="unknown type"):
        load_scenario({"components": [{"id": "x", "type": "warp_drive"}]})


def test_component_missing_fields_raises():
    with pytest.raises(ScenarioError):
        load_scenario({"components": [{"id": "x"}]})


def test_bad_connection_ref_raises():
    with pytest.raises(ScenarioError, match="port reference"):
        load_scenario({**VALID, "connections": [{"from": "pflow", "to": "r.heat_kw"}]})


def test_connection_unknown_component_raises():
    with pytest.raises(ScenarioError, match="unknown component"):
        load_scenario({**VALID, "connections": [{"from": "zz.flow", "to": "r.heat_kw"}]})


def test_connection_wrong_port_raises():
    with pytest.raises(ScenarioError, match="no output port"):
        load_scenario({**VALID, "connections": [{"from": "p.on", "to": "r.heat_kw"}]})
    with pytest.raises(ScenarioError, match="no input port"):
        load_scenario({**VALID, "connections": [{"from": "p.flow", "to": "r.temperature"}]})


def test_list_form_connection():
    sc = load_scenario({**VALID, "connections": [["p.flow", "r.heat_kw"]]})
    assert sc["connections"][0]["from"] == "p.flow"


def test_controls_and_params_carried():
    sc = load_scenario({
        "components": [{"id": "b", "type": "boiler",
                        "params": {"rated_power_kw": 30.0},
                        "controls": {"on": False, "setpoint": 70.0}}],
    })
    assert sc["components"][0]["params"]["rated_power_kw"] == 30.0
    assert sc["components"][0]["controls"]["setpoint"] == 70.0
