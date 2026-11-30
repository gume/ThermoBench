"""Runtime agent: controller registry, lifecycle and the agent's own docs."""
import json

import pytest

from runtime.agent import create_app


@pytest.fixture
def sandbox(tmp_path):
    ctrl_dir = tmp_path / "controllers" / "heatpumpsn"
    ctrl_dir.mkdir(parents=True)
    (ctrl_dir / "controller.json").write_text(json.dumps({
        "name": "heatpumpsn", "service": "heatpumpsn", "kind": "mqtt",
        "description": "firmware emulation",
        "mqtt_prefix": "heatpumpsn/controller"}))
    other = tmp_path / "controllers" / "plain"
    other.mkdir()
    (other / "controller.json").write_text(json.dumps({
        "name": "plain", "kind": "rest", "description": "no service field"}))
    return tmp_path


@pytest.fixture
def client(sandbox):
    app = create_app(tb_home=sandbox, mode="venv", sim_url="http://127.0.0.1:9", shot_url="")
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_lists_local_controllers(client):
    j = client.get("/rapi/controllers").get_json()
    assert j["ok"] is True
    names = {c["name"]: c for c in j["local"]}
    assert set(names) == {"heatpumpsn", "plain"}
    hpn = names["heatpumpsn"]
    assert hpn["kind"] == "mqtt"
    assert hpn["service"] == "heatpumpsn"
    assert hpn["profile"] == "controllers"          # default profile
    assert hpn["source"] == "local"
    assert hpn["running"] is False
    assert hpn["status"] == "unknown"               # no docker in venv mode
    assert names["plain"]["service"] == "plain"     # defaulted from the folder name
    assert j["remote"] == []


def test_register_heartbeat_and_unregister(client):
    r = client.post("/rapi/controllers/register", json={
        "name": "remote_ctrl", "kind": "mqtt", "url": "http://10.0.0.5:8080",
        "mqtt_prefix": "heatpumpsn/controller"})
    assert r.status_code == 200
    assert r.get_json()["ttl_s"] > 0

    j = client.get("/rapi/controllers").get_json()
    remote = {c["name"]: c for c in j["remote"]}
    assert "remote_ctrl" in remote
    assert remote["remote_ctrl"]["alive"] is True
    assert remote["remote_ctrl"]["url"] == "http://10.0.0.5:8080"
    assert remote["remote_ctrl"]["age_s"] >= 0

    # a second heartbeat refreshes it
    client.post("/rapi/controllers/register", json={"name": "remote_ctrl"})
    assert client.get("/rapi/controllers").get_json()["remote"][0]["name"] == "remote_ctrl"

    r = client.post("/rapi/controllers/remote_ctrl/unregister")
    assert r.get_json()["removed"] is True
    assert client.get("/rapi/controllers").get_json()["remote"] == []
    assert client.post("/rapi/controllers/remote_ctrl/unregister").get_json()["removed"] is False


def test_register_validates_the_name(client):
    assert client.post("/rapi/controllers/register", json={}).status_code == 400
    assert client.post("/rapi/controllers/register",
                       json={"name": "bad name/with slash"}).status_code == 400


def test_start_and_stop_need_docker(client):
    r = client.post("/rapi/controllers/heatpumpsn/up")
    assert r.status_code == 501
    r = client.post("/rapi/controllers/heatpumpsn/down")
    assert r.status_code == 501
    r = client.post("/rapi/controllers/ghost/up")
    assert r.status_code == 404
    assert "no local controller" in r.get_json()["error"]


def test_expired_registry_entries_are_dropped(client, sandbox):
    state = sandbox / "state"
    state.mkdir()
    (state / "controllers.json").write_text(json.dumps({
        "stale": {"url": "http://10.0.0.9", "last_seen": 0}}))
    j = client.get("/rapi/controllers").get_json()
    assert j["remote"] == []
    assert json.loads((state / "controllers.json").read_text()) == {}


def test_agent_openapi_and_docs(client):
    spec = client.get("/rapi/openapi.json").get_json()
    assert spec["openapi"].startswith("3.0")
    for path in ("/rapi/status", "/rapi/test", "/rapi/upload-tar",
                 "/rapi/controllers", "/rapi/controllers/register",
                 "/rapi/controllers/{name}/up"):
        assert path in spec["paths"]
    assert "code" in {t["name"] for t in spec["tags"]}
    html = client.get("/rapi/docs")
    assert html.status_code == 200
    assert b"SwaggerUIBundle" in html.data
