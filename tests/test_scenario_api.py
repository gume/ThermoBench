"""Uploading, validating and activating scenarios over the REST API."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

MINIMAL = """
name: uploaded_test
time: {dt: 5}
weather: {outdoor_temp: -4}
components:
  - {id: boiler1, type: boiler, controls: {on: true, setpoint: 55}}
  - {id: pump1, type: pump, params: {rated_flow_lpm: 10}}
  - {id: rad1, type: radiator, params: {circuit: main}}
  - {id: room1, type: room, params: {volume_m3: 40}}
connections:
  - {from: boiler1.supply_temp, to: rad1.supply_temp}
  - {from: pump1.flow, to: rad1.flow}
  - {from: rad1.heat_kw, to: room1.heat_kw}
  - {from: room1.temperature, to: rad1.room_temp}
"""


def test_upload_yaml_scenario(api_client):
    r = api_client.post("/api/scenario", data=MINIMAL, content_type="text/yaml",
                        query_string={"run": "0"})
    assert r.status_code == 200, r.get_json()
    j = r.get_json()
    assert j["ok"] is True
    assert j["name"] == "uploaded_test"
    assert j["running"] is False
    assert j["components"] == ["boiler1", "pump1", "rad1", "room1"]
    assert j["controls"]["boiler1"] == ["heat_request", "on", "setpoint"]
    assert "temperature" in j["sensors"]["room1"]
    assert j["next"]["components"] == "/api/components"

    # it is now the active scenario and it actually simulates
    assert api_client.get("/api/scenario").get_json()["scenario"]["name"] == "uploaded_test"
    step = api_client.post("/api/sim/step", json={"steps": 10})
    assert step.status_code == 200
    assert step.get_json()["sim_time"] == 50.0
    sensors = api_client.get("/api/sensors").get_json()["sensors"]
    assert "room1.temperature" in sensors


def test_upload_json_scenario(api_client):
    body = {"name": "json_test", "components": [{"id": "boiler1", "type": "boiler"}],
            "connections": []}
    r = api_client.post("/api/scenario", json=body, query_string={"run": "0"})
    assert r.status_code == 200
    assert r.get_json()["name"] == "json_test"


def test_upload_rejects_invalid_documents(api_client):
    bad_type = MINIMAL.replace("type: boiler", "type: warp_drive")
    r = api_client.post("/api/scenario", data=bad_type, content_type="text/yaml")
    assert r.status_code == 400
    assert "unknown type" in r.get_json()["error"]

    bad_port = MINIMAL.replace("to: rad1.supply_temp", "to: rad1.no_such_port", 1)
    r = api_client.post("/api/scenario", data=bad_port, content_type="text/yaml")
    assert r.status_code == 400
    assert "no input port" in r.get_json()["error"]

    bad_mqtt = MINIMAL + """
mqtt:
  subscribe:
    - {topic: "x/y", component: ghost, control: on}
"""
    r = api_client.post("/api/scenario", data=bad_mqtt, content_type="text/yaml")
    assert r.status_code == 400
    assert "mqtt" in r.get_json()["error"]

    r = api_client.post("/api/scenario", data="", content_type="text/yaml")
    assert r.status_code == 400

    r = api_client.post("/api/scenario", data=":: not a scenario ::",
                        content_type="text/yaml")
    assert r.status_code == 400

    # a rejected upload must not disturb the running scenario
    assert api_client.get("/api/scenario").get_json()["scenario"]["name"] == "demo_house"


def test_upload_with_mqtt_mapping_activates_the_bridge_mapping(api_client):
    text = (ROOT / "scenarios" / "heatpumpsn_house.yaml").read_text()
    r = api_client.post("/api/scenario", data=text, content_type="application/yaml",
                        query_string={"run": "0"})
    assert r.status_code == 200, r.get_json()
    j = r.get_json()
    assert j["name"] == "heatpumpsn_house"
    assert len(j["mqtt_mapped_topics"]) == 6
    assert "heatpumpsn/controller/state/mixer_open" in j["mqtt_mapped_topics"]
    state = api_client.get("/api/state").get_json()
    # 3 radiator circuits' worth of rooms + the air unit of the living room
    assert state["status"]["components"] == 19   # the plant plus one outside
    diagram = api_client.get("/api/diagram").get_json()
    columns = {c["circuit"]: c for c in diagram["columns"]}
    assert set(columns) == {"rad1", "rad2", "floor"}
    assert columns["floor"]["mixer"] == "mixer1"


def test_upload_can_save_the_file(api_client):
    saved = ROOT / "scenarios" / "uploaded_test.yaml"
    try:
        r = api_client.post("/api/scenario", data=MINIMAL, content_type="text/yaml",
                            query_string={"run": "0", "save": "1"})
        assert r.status_code == 200
        assert saved.exists()
        assert "uploaded_test" in saved.read_text()
        # restart reloads from the saved file
        api_client.post("/api/scenario", data=(ROOT / "scenarios" / "demo_house.yaml").read_text(),
                        content_type="text/yaml", query_string={"run": "0"})
    finally:
        saved.unlink(missing_ok=True)


def test_scenario_switch_keeps_the_run_state(api_client):
    api_client.post("/api/sim/start")
    assert api_client.get("/api/status").get_json()["running"] is True
    r = api_client.post("/api/scenario", data=MINIMAL, content_type="text/yaml")
    assert r.get_json()["running"] is True          # run=absent -> keep running
    api_client.post("/api/sim/stop")
    assert api_client.get("/api/status").get_json()["running"] is False
