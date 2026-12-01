"""REST API tests using Flask's test client."""
import pytest


def test_index_dashboard(api_client):
    r = api_client.get("/")
    assert r.status_code == 200
    assert b"ThermoBench" in r.data


def test_status(api_client):
    r = api_client.get("/api/status")
    assert r.status_code == 200
    j = r.get_json()
    assert j["ok"] is True
    assert j["name"] == "demo_house"
    assert j["running"] is False
    assert j["components"] == 12


def test_step_and_sim_time(api_client):
    r = api_client.post("/api/sim/step", json={"steps": 100})
    assert r.status_code == 200
    assert r.get_json()["sim_time"] == 500.0  # dt=5 from scenario
    r = api_client.post("/api/sim/step", json={"steps": 10, "dt": 60})
    assert r.get_json()["sim_time"] == 500.0 + 600.0


def test_sensors_flat(api_client):
    api_client.post("/api/sim/step", json={"steps": 50})
    r = api_client.get("/api/sensors")
    j = r.get_json()
    assert j["ok"] is True
    assert "living.temperature" in j["sensors"]
    assert "boiler1.supply_temp" in j["sensors"]
    assert j["sim_time"] == 250.0


def test_set_control_and_read_back(api_client):
    r = api_client.post("/api/components/boiler1/controls/setpoint", json={"value": 72.0})
    assert r.status_code == 200
    assert r.get_json()["value"] == 72.0
    r = api_client.get("/api/components/boiler1/controls")
    assert r.get_json()["controls"]["setpoint"] == 72.0
    assert r.get_json()["specs"]["setpoint"]["unit"] == "°C"


def test_set_control_bool_string_and_pulse_duration(api_client):
    r = api_client.post("/api/components/pump1/controls/on", json={"value": "off"})
    assert r.get_json()["value"] is False
    r = api_client.post("/api/components/mixer1/controls/pulse_open",
                        json={"value": True, "duration": 2.0})
    assert r.get_json()["value"] is True
    api_client.post("/api/sim/step", json={"steps": 10})  # 50 sim-s > 2s duration
    r = api_client.get("/api/components/mixer1/controls")
    assert r.get_json()["controls"]["pulse_open"] is False


def test_invalid_control_400(api_client):
    r = api_client.post("/api/components/boiler1/controls/nope", json={"value": 1})
    assert r.status_code == 400
    r = api_client.post("/api/components/boiler1/controls/setpoint", json={"value": 999})
    assert r.status_code == 400
    r = api_client.post("/api/components/ghost/controls/on", json={"value": True})
    assert r.status_code == 400
    r = api_client.post("/api/components/boiler1/controls/on", json={})
    assert r.status_code == 400


def test_bulk_controls(api_client):
    r = api_client.post("/api/controls", json={
        "boiler1": {"on": True, "setpoint": 68.0},
        "pump1": {"on": False},
        "ghost": {"on": True},
    })
    assert r.status_code == 400  # ghost fails
    j = r.get_json()
    assert j["set"]["boiler1.setpoint"] == 68.0
    assert "ghost.on" in j["errors"]


def test_params_get_set(api_client):
    r = api_client.get("/api/components/living/params/ua_w_per_k")
    assert r.get_json()["value"] == 28.0
    r = api_client.put("/api/components/living/params/ua_w_per_k", json={"value": 40.0})
    assert r.status_code == 200
    assert r.get_json()["value"] == 40.0
    r = api_client.get("/api/components/living/params")
    assert r.get_json()["params"]["ua_w_per_k"] == 40.0
    r = api_client.post("/api/components/living/params/ua_w_per_k", json={"value": 99999})
    assert r.status_code == 400  # above max


def test_components_and_detail(api_client):
    r = api_client.get("/api/components")
    j = r.get_json()
    assert set(j["components"].keys()) == {
        "outside", "boiler1", "pump1", "mixer1", "pump2", "mixer2",
        "rad_living", "rad_bed", "floor_living", "ac_living", "living", "bedroom"}
    assert j["components"]["mixer1"]["controls"]["pulse_open"]["momentary"] is True
    r = api_client.get("/api/components/boiler1")
    j = r.get_json()
    assert j["state"]["type"] == "boiler"
    assert "supply_temp" in j["state"]["sensors"]
    r = api_client.get("/api/components/ghost")
    assert r.status_code == 404


def test_scenario_and_connections(api_client):
    r = api_client.get("/api/scenario")
    assert r.get_json()["scenario"]["name"] == "demo_house"
    r = api_client.get("/api/connections")
    assert len(r.get_json()["connections"]) == 29


def test_state_snapshot(api_client):
    api_client.post("/api/sim/step", json={"steps": 20})
    r = api_client.get("/api/state")
    j = r.get_json()
    assert j["ok"] is True
    assert j["status"]["sim_time"] == 100.0
    assert "living" in j["components"]
    assert "temperature" in j["components"]["living"]["sensors"]


def test_series(api_client):
    api_client.post("/api/sim/step", json={"steps": 5})
    r = api_client.get("/api/series")
    j = r.get_json()
    assert len(j["t"]) == 6  # initial + 5 steps
    assert "living.temperature" in j["series"]
    assert all(isinstance(v, (int, float)) for v in j["series"]["living.temperature"])


def test_live_start_stop_via_api(api_client):
    r = api_client.post("/api/sim/start")
    assert r.get_json()["running"] is True
    r = api_client.post("/api/sim/step", json={"steps": 1})
    assert r.status_code == 409  # cannot step while live
    r = api_client.post("/api/sim/stop")
    assert r.get_json()["running"] is False
    r = api_client.post("/api/sim/step", json={"steps": 1})
    assert r.status_code == 200


def test_restart_via_api(api_client):
    api_client.post("/api/sim/step", json={"steps": 50})
    r = api_client.post("/api/sim/restart", json={"run": False})
    assert r.status_code == 200
    assert r.get_json()["sim_time"] == 0.0
    assert r.get_json()["running"] is False
    r = api_client.get("/api/sensors")
    assert r.get_json()["sensors"]["living.temperature"] == 18.5


# ---- the guides that ship with the build -------------------------------------
def test_guides_are_listed_with_titles(api_client):
    j = api_client.get("/api/guides").get_json()
    assert j["ok"] is True
    names = [d["name"] for d in j["docs"]]
    # the how-to pages the project ships: index, start, run, scenario, controllers, HA, apps
    for name in ("README.md", "GETTING_STARTED.md", "SIMULATION.md", "SCENARIO.md",
                 "CONTROLLERS.md", "HOME_ASSISTANT.md", "APPS.md", "API.md"):
        assert name in names, name
    assert j["index"] == "/api/guides/README.md"
    first = next(d for d in j["docs"] if d["name"] == "SCENARIO.md")
    assert first["title"].lower().startswith("scenario")
    assert first["bytes"] > 1000


def test_guide_is_served_as_markdown(api_client):
    r = api_client.get("/api/guides/SIMULATION.md")
    assert r.status_code == 200
    assert r.content_type.startswith("text/markdown")
    text = r.get_data(as_text=True)
    assert text.startswith("# Running a simulation")
    assert "/api/sim/start" in text


def test_unknown_guide_and_path_escape_are_refused(api_client):
    assert api_client.get("/api/guides/NOPE.md").status_code == 404
    assert api_client.get("/api/guides/../thermobench/api.py").status_code == 404


# ---- what a client needs to render a thermostat -------------------------------
def test_the_ac_is_described_as_a_climate_entity(api_client):
    j = api_client.get("/api/components/ac_living").get_json()
    climate = j["description"]["climate"]
    assert climate is not None
    assert climate["current_temperature"] == "temp_measured"
    assert climate["temperature_control"] == "setpoint"
    assert climate["mode_control"] == "hvac"
    assert climate["modes"] == ["off", "heat"]
    assert climate["action_sensor"] == "running"


def test_the_thermometer_it_declares_really_exists(api_client):
    j = api_client.get("/api/components/ac_living").get_json()
    climate = j["description"]["climate"]
    for field, table in (("current_temperature", "sensors"), ("action_sensor", "sensors"),
                         ("temperature_control", "controls"), ("mode_control", "controls")):
        assert climate[field] in j["description"][table]


def test_the_measured_temperature_is_a_sensor_like_any_other(api_client):
    api_client.post("/api/sim/step", json={"steps": 200})
    sensors = api_client.get("/api/components/ac_living/sensors").get_json()["sensors"]
    assert "temp_measured" in sensors
    assert isinstance(sensors["temp_measured"], float)


def test_the_measured_temperature_reads_a_little_off_the_room(api_client):
    """Its own thermometer, not the room sensor: bias + lag + noise, so not equal."""
    api_client.post("/api/sim/step", json={"steps": 200})
    room = api_client.get("/api/components/living/sensors").get_json()["sensors"]
    ac = api_client.get("/api/components/ac_living/sensors").get_json()["sensors"]
    assert ac["temp_measured"] != pytest.approx(room["temperature"], abs=1e-6)
    assert abs(ac["temp_measured"] - room["temperature"]) < 5.0  # still believable


def test_only_the_ac_declares_a_climate(api_client):
    types = api_client.get("/api/component-types").get_json()["types"]
    declared = sorted(name for name, t in types.items() if t["climate"])
    assert declared == ["ac"]


def test_the_scenario_schema_carries_the_climate_block(api_client):
    """A client composing a scenario sees the catalogue, climate block included."""
    types = api_client.get("/api/scenario/schema").get_json()["x-component-types"]
    assert types["ac"]["climate"]["mode_control"] == "hvac"
    assert types["room"]["climate"] is None


def test_hvac_mode_drives_the_unit_and_its_target(api_client):
    api_client.post("/api/components/ac_living/controls/hvac", json={"value": "off"})
    j = api_client.get("/api/components/ac_living/controls").get_json()["controls"]
    assert j["on"] is False and j["hvac"] == "off"
    api_client.post("/api/components/ac_living/controls/hvac", json={"value": "heat"})
    j = api_client.get("/api/components/ac_living/controls").get_json()["controls"]
    assert j["on"] is True and j["hvac"] == "heat" and j["mode"] == "heat"


def test_an_unknown_hvac_mode_is_refused(api_client):
    r = api_client.post("/api/components/ac_living/controls/hvac", json={"value": "cool"})
    assert r.status_code == 400
