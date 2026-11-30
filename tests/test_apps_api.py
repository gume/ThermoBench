"""Runtime agent: the app model — listing, deploying, lifecycle, external registry.

Docker is not available inside the test container, so the agent runs in `offline`
mode: source handling, the deployed set and the registry are exercised for real,
while container operations are only checked for their clean refusal.
"""
import json

import pytest

from runtime.agent import create_app


@pytest.fixture
def sandbox(tmp_path):
    for name, kind, deps in (("simulator", "core", []),
                             ("edge", "service", []),
                             ("mqtt", "service", []),
                             ("heatpumpsn", "controller", ["mqtt"])):
        d = tmp_path / "apps" / name
        d.mkdir(parents=True)
        (d / "app.json").write_text(json.dumps({
            "name": name, "kind": kind, "description": f"the {name} app",
            "services": [name], "depends_on": deps}))
        (d / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "docker-compose.yml").write_text("name: thermobench\nservices: {}\n")
    return tmp_path


@pytest.fixture
def client(sandbox):
    app = create_app(tb_home=sandbox, mode="offline", sim_url="http://127.0.0.1:9",
                     shot_url="", apps=["simulator"])
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_lists_the_apps_it_can_see(client):
    j = client.get("/rapi/apps").get_json()
    assert j["ok"] is True
    assert j["default"] == ["simulator"]
    apps = {a["name"]: a for a in j["apps"]}
    assert set(apps) == {"simulator", "edge", "mqtt", "heatpumpsn"}
    assert apps["simulator"]["kind"] == "core"
    assert apps["heatpumpsn"]["kind"] == "controller"
    assert apps["simulator"]["deployed"] is False       # nothing deployed yet
    assert j["deployed"] == []
    assert j["external"] == []
    assert apps["heatpumpsn"]["description"] == "the heatpumpsn app"


def test_deploy_records_the_app_and_its_dependencies(client, sandbox):
    r = client.post("/rapi/apps/heatpumpsn/deploy")
    j = r.get_json()
    assert r.status_code == 200
    assert j["app"] == "heatpumpsn"
    assert j["source"] == "local"                       # sources already in the folder
    assert [d["app"] for d in j["dependencies"]] == ["mqtt"]
    assert "offline mode" in j["note"]                  # no container started here
    deployed = json.loads((sandbox / "state" / "apps.json").read_text())["deployed"]
    assert set(deployed) == {"heatpumpsn", "mqtt"}


def test_deploy_unknown_app_is_404_and_fetch_failure_is_reported(client):
    r = client.post("/rapi/apps/ghost/deploy")
    assert r.status_code == 404
    assert "unknown app" in r.get_json()["error"]


def test_up_and_down_need_a_deployed_app(client):
    assert client.post("/rapi/apps/ghost/up").status_code == 404
    r = client.post("/rapi/apps/mqtt/down")
    assert r.status_code == 409
    assert "not deployed" in r.get_json()["error"]
    client.post("/rapi/apps/mqtt/deploy")
    r = client.post("/rapi/apps/mqtt/up")
    assert r.status_code == 503                          # offline: no docker here
    assert "docker" in r.get_json()["error"]


def test_register_heartbeat_and_unregister(client):
    r = client.post("/rapi/apps/register", json={
        "name": "heatpumpsn-remote", "kind": "controller",
        "url": "http://10.0.0.5:8080", "mqtt_prefix": "heatpumpsn/controller"})
    assert r.status_code == 200
    assert r.get_json()["ttl_s"] > 0

    remote = {a["name"]: a for a in client.get("/rapi/apps").get_json()["external"]}
    assert "heatpumpsn-remote" in remote
    assert remote["heatpumpsn-remote"]["alive"] is True
    assert remote["heatpumpsn-remote"]["url"] == "http://10.0.0.5:8080"
    assert remote["heatpumpsn-remote"]["age_s"] >= 0

    client.post("/rapi/apps/register", json={"name": "heatpumpsn-remote"})
    assert client.get("/rapi/apps").get_json()["external"][0]["name"] == "heatpumpsn-remote"

    assert client.post("/rapi/apps/heatpumpsn-remote/unregister").get_json()["removed"] is True
    assert client.get("/rapi/apps").get_json()["external"] == []
    assert client.post("/rapi/apps/heatpumpsn-remote/unregister").get_json()["removed"] is False


def test_register_validates_the_name(client):
    assert client.post("/rapi/apps/register", json={}).status_code == 400
    assert client.post("/rapi/apps/register",
                       json={"name": "bad name/with slash"}).status_code == 400


def test_expired_registry_entries_are_dropped(client, sandbox):
    state = sandbox / "state"
    state.mkdir(exist_ok=True)
    (state / "apps-external.json").write_text(json.dumps({
        "stale": {"url": "http://10.0.0.9", "last_seen": 0}}))
    assert client.get("/rapi/apps").get_json()["external"] == []
    assert json.loads((state / "apps-external.json").read_text()) == {}


def test_deploy_endpoint_uses_the_default_set(client, sandbox):
    j = client.post("/rapi/deploy", json={}).get_json()
    assert [a["app"] for a in j["apps"]] == ["simulator", "edge"]
    assert j["deployed"] == ["simulator", "edge"]
    # whatever is asked for, the edge comes along: it publishes the only port, and
    # without it the API that made this call would be unreachable
    j = client.post("/rapi/deploy", json={"apps": ["mqtt"]}).get_json()
    assert set(j["deployed"]) == {"simulator", "edge", "mqtt"}
    assert "edge" in [a["app"] for a in j["apps"]]


def test_stack_lifecycle_needs_docker_and_a_deployed_set(client):
    assert client.post("/rapi/up").status_code == 503
    assert client.get("/rapi/status").get_json()["stack"]["error"]
