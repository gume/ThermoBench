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
    assert len(r.get_json()["connections"]) == 24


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
