"""The single door: `apps/edge` (Caddy) and the agent's `/rapi/edge`.

Routing itself is Caddy's job; what can break quietly is the agreement between
three files — `apps/edge/app.json` (what the agent reports), the Caddyfile (what
actually routes) and the compose fragment (ports, upstreams) — plus the broker's
WebSocket listener that MQTT-over-HTTP needs. Those agreements are the tests.
"""
import json
import re
from pathlib import Path

import pytest

from runtime.agent import DEFAULT_APPS, create_app

ROOT = Path(__file__).resolve().parents[1]
EDGE = ROOT / "apps" / "edge"


@pytest.fixture(scope="module")
def manifest():
    return json.loads((EDGE / "app.json").read_text())


@pytest.fixture(scope="module")
def caddyfile():
    return (EDGE / "Caddyfile").read_text()


@pytest.fixture(scope="module")
def compose():
    return (EDGE / "docker-compose.yml").read_text()


@pytest.fixture
def sandbox(tmp_path):
    """A service folder with just the edge app, copied from the repo."""
    dest = tmp_path / "apps" / "edge"
    dest.mkdir(parents=True)
    for name in ("app.json", "Caddyfile", "docker-compose.yml"):
        (dest / name).write_text((EDGE / name).read_text())
    (tmp_path / "docker-compose.yml").write_text(
        "name: thermobench\nservices:\n  simulator:\n    image: x\n")
    return tmp_path


@pytest.fixture
def client(sandbox, monkeypatch):
    monkeypatch.delenv("TB_APPS", raising=False)
    app = create_app(tb_home=sandbox, mode="offline", sim_url="http://127.0.0.1:9",
                     shot_url="")
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


# ---- one port, many names -------------------------------------------------------
def test_edge_app_is_part_of_the_default_deployment(manifest):
    assert "edge" in DEFAULT_APPS
    assert "edge" in DEFAULT_APPS            # the door comes with the core app
    assert manifest["default"] is True
    assert manifest["kind"] == "service"
    assert manifest["compose"] == "apps/edge/docker-compose.yml"
    assert manifest["services"] == ["edge"]


def test_every_reported_host_is_routed_by_caddy(manifest, caddyfile):
    """Drift guard: the agent's list and the Caddyfile must name the same hosts.

    `@` is not a subdomain: it is the plain `localhost` site, the one that answers
    without a hosts file.
    """
    plain = re.search(r"^http://localhost, http://127\.0\.0\.1 \{", caddyfile,
                      re.MULTILINE)
    assert plain, "no site block for plain localhost"
    for sub in manifest["hosts"]:
        if sub == "@":
            continue
        assert re.search(rf"^http://{re.escape(sub)}\.\{{\$TB_EDGE_DOMAIN", caddyfile,
                         re.MULTILINE), f"no site block for {sub}"


def test_unknown_host_gets_the_map_not_a_bare_404(caddyfile):
    assert re.search(r"^http:// \{", caddyfile, re.MULTILINE)   # catch-all site
    assert "respond" in caddyfile


def test_edge_forces_plain_http(caddyfile):
    # these names are reached through a tunnel; automatic HTTPS would redirect
    assert "auto_https off" in caddyfile
    assert "https://" not in caddyfile


def test_admin_api_stays_inside_the_container(caddyfile):
    """`bin/tbctl edge reload` needs it, a published admin port would be a door."""
    assert re.search(r"^\tadmin 127\.0\.0\.1:2019$", caddyfile, re.MULTILINE)
    assert "admin off" not in caddyfile
    assert "admin 0.0.0.0" not in caddyfile


def test_home_assistant_route_drops_proxy_headers(caddyfile):
    """HA answers 400 to X-Forwarded-For unless it trusts the proxy."""
    site = re.search(r"^http://ha\.\{\$TB_EDGE_DOMAIN:localhost\} \{(.*?)^\}",
                     caddyfile, re.MULTILINE | re.DOTALL)
    assert site, "no site block for ha"
    assert "header_up -X-Forwarded-For" in site.group(1)
    assert "header_up -X-Forwarded-Proto" in site.group(1)


def test_one_published_port_and_configurable_upstreams(manifest, compose):
    assert '"${TB_PORT:-8090}:80"' in compose
    assert compose.count("ports:") == 1
    assert "apps/edge/Caddyfile:/etc/caddy/Caddyfile:ro" in compose
    for var in ("TB_EDGE_API_UP", "TB_EDGE_SIM_UP", "TB_EDGE_HA_UP", "TB_EDGE_MQTT_UP"):
        assert var in compose
    # the reporter knows the port it publishes
    assert manifest["ports"]["http"] == 8090


def test_the_edge_is_the_only_container_publishing_a_port():
    """One published port is a property of the whole repo, not of this app."""
    candidates = [ROOT / "docker-compose.yml", ROOT / "docker-compose.runtime.yml"]
    candidates += sorted((ROOT / "apps").glob("*/docker-compose.yml"))
    # the compose project itself lives in the service folder, not in the image
    files = [f for f in candidates if f.is_file()]
    assert (ROOT / "apps" / "edge" / "docker-compose.yml") in files
    publishing = [f.relative_to(ROOT).as_posix() for f in files
                  if re.search(r"^\s+ports:", f.read_text(), re.MULTILINE)]
    assert publishing == ["apps/edge/docker-compose.yml"]


def test_plain_localhost_is_the_whole_stack(caddyfile):
    """The everyday door: dashboard + REST API, with /rapi and /mqtt on the paths."""
    site = re.search(r"^http://localhost, http://127\.0\.0\.1 \{(.*?)^\}",
                     caddyfile, re.MULTILINE | re.DOTALL)
    assert site, "no site block for plain localhost"
    body = site.group(1)
    assert "handle /rapi/*" in body
    assert "{$TB_EDGE_API_UP:thermobench-runtime:8090}" in body
    assert "handle /mqtt*" in body
    assert "{$TB_EDGE_MQTT_UP:mosquitto:9001}" in body
    assert "{$TB_EDGE_SIM_UP:simulator:8080}" in body


def test_upstream_defaults_match_the_rest_of_the_stack(manifest, caddyfile):
    """Container names/ports, so nothing routes into the void."""
    assert "{$TB_EDGE_SIM_UP:simulator:8080}" in caddyfile
    assert "{$TB_EDGE_HA_UP:homeassistant:8123}" in caddyfile
    assert "{$TB_EDGE_MQTT_UP:mosquitto:9001}" in caddyfile
    assert "{$TB_EDGE_API_UP:thermobench-runtime:8090}" in caddyfile


def test_mqtt_is_reachable_over_websocket():
    """The edge can only proxy what the broker offers: a ws listener."""
    conf = (ROOT / "apps" / "mqtt" / "mosquitto.conf").read_text()
    assert re.search(r"^listener 1883\b", conf, re.MULTILINE)      # containers
    assert re.search(r"^listener 9001\b", conf, re.MULTILINE)      # the edge
    assert re.search(r"^protocol websockets$", conf, re.MULTILINE)


# ---- what the API reports ------------------------------------------------------
def test_edge_routes_are_reported(client):
    j = client.get("/rapi/edge").get_json()
    assert j["ok"] is True
    assert j["deployed"] is False                 # nothing deployed in the sandbox
    assert j["domain"] == "localhost"
    assert j["port"] == "8090"
    hosts = {r["name"]: r for r in j["hosts"]}
    assert set(hosts) == {"@", "api", "sim", "ha", "mqtt"}
    assert hosts["@"]["url"] == "http://localhost:8090"
    assert hosts["api"]["url"] == "http://api.localhost:8090"
    assert hosts["api"]["host"] == "api.localhost"
    assert hosts["api"]["probe"] == "/rapi/health"
    assert "MQTT over WebSocket" in hosts["mqtt"]["what"]


def test_edge_routes_follow_the_domain_and_port(sandbox, monkeypatch):
    monkeypatch.setenv("TB_EDGE_DOMAIN", "home.arpa")
    monkeypatch.setenv("TB_PORT", "9000")
    app = create_app(tb_home=sandbox, mode="offline", sim_url="http://127.0.0.1:9",
                     shot_url="")
    with app.test_client() as c:
        j = c.get("/rapi/edge").get_json()
    hosts = {r["name"]: r for r in j["hosts"]}
    assert hosts["ha"]["url"] == "http://ha.home.arpa:9000"
    assert j["url"] == "http://home.arpa:9000"     # the catch-all site


def test_probe_is_harmless_without_containers(client):
    """offline mode has no edge to ask, so the routes come back unprobed."""
    j = client.get("/rapi/edge?probe=1").get_json()
    assert all("status" not in r for r in j["hosts"])


def test_apps_api_exposes_ports_and_hosts(client):
    apps = {a["name"]: a for a in client.get("/rapi/apps").get_json()["apps"]}
    assert apps["edge"]["ports"] == {"http": 8090}
    assert set(apps["edge"]["hosts"]) == {"@", "api", "sim", "ha", "mqtt"}
    assert apps["edge"]["services"] == ["edge"]


def test_edge_route_is_documented(client):
    spec = client.get("/rapi/openapi.json").get_json()
    assert "/rapi/edge" in spec["paths"]
    assert "edge" in {t["name"] for t in spec["tags"]}
