"""Home Assistant manager: onboarding, token handling and the integration scripts.

The Home Assistant HTTP API is replaced by a fake transport, so these tests describe
the exact requests the runtime makes (onboarding, login flow, config flow) without a
Home Assistant instance.
"""
import importlib.util
import json
from pathlib import Path

import pytest

from runtime.ha import HEATPUMPSN_BLUEPRINT_REL, HaError, HaManager

BRIDGE_PY = (Path(__file__).resolve().parents[1]
             / "apps" / "homeassistant" / "bridge" / "bridge.py")

BLUEPRINT = "blueprint:\n  name: HeatpumpsN heating keep-alive\n  domain: automation\n"


class FakeHa:
    """Minimal HA: onboarding, login flow, long-lived tokens, config flow."""

    def __init__(self, steps=("user", "core_config", "analytics")):
        self.steps = list(steps)
        self.calls = []
        self.tokens = {"access-token", "llat"}
        self.mcp_entry = None
        self.mqtt_entry = None
        self.version = "2025.1.0"
        # a real onboarded instance answers /api/ with 404 and drops /api/onboarding
        self.onboarding_gone = False

    def __call__(self, method, url, body=None, headers=None, timeout=30):
        path = url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path
        if method == "GET" and path == "/api/":
            return 404, {"message": "not found"}
        if self.onboarding_gone and method == "GET" and path == "/api/onboarding":
            return 404, {"message": "not found"}
        self.calls.append((method, path, body))
        auth = (headers or {}).get("Authorization", "")
        token = auth.replace("Bearer ", "")

        if method == "GET" and path == "/api/onboarding":
            return 200, [{"step": s, "done": False} for s in self.steps]
        if method == "POST" and path == "/api/onboarding/users":
            assert body["username"]
            assert body["client_id"].startswith("http://localhost:")
            self.steps.remove("user")
            return 200, {"auth_code": "code-123"}
        if method == "POST" and path.startswith("/api/onboarding/"):
            # the wizard steps after the owner user require the access token
            if token not in self.tokens:
                return 401, {"message": "Unauthorized"}
            if path.endswith("/integration") and not body.get("client_id"):
                return 400, {"message": "invalid client id or redirect uri"}
            self.steps = [s for s in self.steps if s not in path]
            return 200, {}
        if method == "POST" and path == "/auth/token":
            if body["grant_type"] != "authorization_code":
                return 400, {"error": "unsupported"}
            if body["code"] != "code-123":
                return 400, {"error": "invalid_grant"}
            return 200, {"access_token": "access-token", "refresh_token": "r"}
        if method == "POST" and path == "/auth/login_flow":
            return 200, {"flow_id": "flow-1", "type": "form", "step_id": "init"}
        if method == "POST" and path == "/auth/login_flow/flow-1":
            if body["password"] != "thermobench":
                return 200, {"type": "form", "errors": {"base": "invalid_auth"}}
            return 200, {"type": "create_entry", "result": "code-123"}
        if method == "POST" and path == "/api/auth/long_lived_access_token":
            if token not in self.tokens:
                return 401, {"message": "unauthorized"}
            name = (body or {}).get("name", "")
            new = "llat" if name.startswith("ThermoBench runtime") else f"token-for-{name}"
            self.tokens.add(new)
            return 200, new
        if method == "GET" and path == "/api/config":
            if token not in self.tokens:
                return 401, {"message": "unauthorized"}
            return 200, {"version": self.version, "location_name": "Home"}
        if method == "POST" and path == "/api/config/config_entries/flow":
            handler = (body or {}).get("handler")
            flow_id = "mcp-1" if handler == "mcp_server" else "mqtt-1"
            step = "user" if handler == "mcp_server" else "broker"
            return 200, {"flow_id": flow_id, "type": "form", "step_id": step}
        if method == "POST" and path == "/api/config/config_entries/flow/mqtt-1":
            self.mqtt_entry = {"domain": "mqtt", "entry_id": "mqtt-entry",
                               "state": "loaded", "title": "MQTT"}
            return 200, {"type": "create_entry", "title": "MQTT",
                         "result": {"entry_id": "mqtt-entry"}}
        if method == "POST" and path == "/api/config/config_entries/flow/mcp-1":
            self.mcp_entry = {"domain": "mcp_server", "entry_id": "mcp-entry",
                              "state": "loaded", "title": "All LLM APIs"}
            return 200, {"type": "create_entry", "title": "All LLM APIs",
                         "result": {"entry_id": "mcp-entry"}}
        if method == "GET" and path.startswith("/api/config/config_entries/entry"):
            entries = [e for e in (self.mcp_entry, self.mqtt_entry) if e]
            if "domain=mcp_server" in path:
                entries = [e for e in entries if e["domain"] == "mcp_server"]
            return 200, entries
        if method == "POST" and path == "/api/mcp":
            if token not in self.tokens:
                return 401, {"message": "unauthorized"}
            if body.get("method") == "initialize":
                return 200, {"jsonrpc": "2.0", "id": body.get("id"),
                             "result": {"capabilities": {}, "protocolVersion": "2025-06-18",
                                        "serverInfo": {"name": "home-assistant",
                                                       "version": ""}}}
            if body.get("method") == "tools/list":
                return 200, {"jsonrpc": "2.0", "id": body.get("id"),
                             "result": {"tools": [{"name": "GetLiveContext"},
                                                  {"name": "HassTurnOn"},
                                                  {"name": "HassTurnOff"}]}}
            return 400, {"message": "unknown method"}
        if method == "POST" and path == "/api/services/automation/reload":
            return 200, []
        return 404, {"message": f"no route {path}"}
        return 404, {"message": f"no route {path}"}


@pytest.fixture
def fake():
    return FakeHa()


@pytest.fixture
def manager(tmp_path, fake):
    return HaManager(tmp_path, url="http://ha.test:8123", port=8124, http=fake,
                     fetch=lambda url: BLUEPRINT)


def test_status_before_onboarding(manager):
    st = manager.status()
    assert st["reachable"] is True
    assert st["onboarded"] is False
    assert st["onboarding_steps"] == ["user", "core_config", "analytics"]
    assert st["token_set"] is False
    assert "mqtt" in st["scripts"] and "heatpumpsn" in st["scripts"]


def test_onboard_creates_user_and_token(manager, fake, tmp_path):
    out = manager.onboard()
    assert out["token"] == "llat"
    assert out["username"] == "thermobench"
    assert out["version"] == "2025.1.0"
    assert out["owner_created"] is True
    # the wizard steps were finished with the access token
    paths = [c[1] for c in fake.calls]
    assert "/api/onboarding/users" in paths
    assert "/api/onboarding/core_config" in paths
    assert out["steps_completed"] == ["core_config", "analytics"]
    # the token is persisted inside the service folder
    state = json.loads((tmp_path / "state" / "homeassistant.json").read_text())
    assert state["token"] == "llat"
    assert state["port"] == "8124"


def test_onboard_on_an_existing_instance_logs_in(manager, fake):
    fake.steps = []
    out = manager.onboard(password="thermobench")
    assert out["token"] == "llat"
    assert out["owner_created"] is False
    assert any(c[1] == "/auth/login_flow" for c in fake.calls)


def test_onboard_reports_bad_credentials(manager, fake):
    fake.steps = []
    with pytest.raises(HaError) as exc:
        manager.onboard(password="wrong")
    assert "login" in str(exc.value)


def test_adopt_token(manager, fake):
    assert manager.adopt_token("llat")["version"] == "2025.1.0"
    assert manager.token == "llat"
    with pytest.raises(HaError):
        manager.adopt_token("nope")


def test_status_hides_the_token_unless_asked(manager):
    manager.adopt_token("llat")
    assert manager.status()["token_set"] is True
    assert "token" not in manager.status()
    assert manager.status(reveal=True)["token"] == "llat"


def test_scripts_need_a_token(manager):
    with pytest.raises(HaError):
        manager.run_script("mqtt", {})


def test_mqtt_script_drives_the_config_flow(manager, fake):
    manager.adopt_token("llat")
    out = manager.run_script("mqtt", {"broker": "mosquitto", "port": 1883})
    assert out["created"] is True
    start = [c for c in fake.calls if c[1] == "/api/config/config_entries/flow"][-1]
    assert start[2]["handler"] == "mqtt"
    submit = [c for c in fake.calls
              if c[1] == "/api/config/config_entries/flow/mqtt-1"][-1]
    assert submit[2]["broker"] == "mosquitto"
    # discovery is always on in current HA; the payload carries the collapsed
    # "other settings" section the flow expects
    assert submit[2]["other_settings"]["transport"] == "tcp"
    assert submit[2]["other_settings"]["set_ca_cert"] == "off"


def test_heatpumpsn_script_installs_the_blueprint(manager, tmp_path):
    manager.adopt_token("llat")
    ran = []

    def exec_in(service, argv, env=None):
        ran.append((service, argv))
        return 0, "published 17 entities"

    manager._exec_in = exec_in
    out = manager.run_script("heatpumpsn", {})
    target = tmp_path / "volumes" / "homeassistant" / HEATPUMPSN_BLUEPRINT_REL
    assert target.is_file()
    assert "blueprint:" in target.read_text()
    assert out["blueprint"] == HEATPUMPSN_BLUEPRINT_REL
    assert out["reloaded"] is True
    assert ran and ran[0][0] == "ha-bridge"
    assert "/app/controller_entities.py" in ran[0][1]


def test_bridge_script_runs_the_container_once(manager):
    manager.adopt_token("llat")
    calls = []
    manager._exec_in = lambda service, argv, env=None: (calls.append((service, argv, env)) or (0, "3 entities"))
    out = manager.run_script("bridge", {})
    assert out["returncode"] == 0
    assert calls[0][0] == "ha-bridge"
    assert calls[0][2]["BRIDGE_ONESHOT"] == "1"


def test_unknown_script(manager):
    manager.adopt_token("llat")
    with pytest.raises(HaError):
        manager.run_script("nonsense", {})


def test_blueprint_is_validated(manager, tmp_path):
    manager.adopt_token("llat")
    manager._fetch = lambda url: "<html>404</html>"
    with pytest.raises(HaError):
        manager.run_script("heatpumpsn", {})
    assert not (tmp_path / "volumes" / "homeassistant" / HEATPUMPSN_BLUEPRINT_REL).exists()


def test_unreachable_instance_is_reported(tmp_path):
    def boom(*a, **k):
        raise HaError("connection refused")
    st = HaManager(tmp_path, url="http://nope:8123", http=boom).status()
    assert st["reachable"] is False
    assert "not reachable" in st["error"]


def test_onboard_takes_the_long_lived_token_over_the_websocket(tmp_path, fake):
    """Modern Home Assistant only issues long-lived tokens over its websocket API."""
    calls = []

    def exec_in(service, argv, env=None):
        calls.append((service, argv, env))
        return 0, 'noise line\n{"token": "llat-ws"}'

    m = HaManager(tmp_path, url="http://ha.test:8123", http=fake, exec_in=exec_in)
    out = m.onboard()
    assert out["token"] == "llat-ws"
    assert m.token == "llat-ws"
    assert calls[0][0] == "homeassistant"
    assert "auth/long_lived_access_token" in calls[0][1][2]
    assert calls[0][2]["HA_TOKEN"] == "access-token"


def test_onboard_reports_a_failed_websocket_token(tmp_path, fake):
    def exec_in(service, argv, env=None):
        return 1, '{"error": "auth failed"}'

    m = HaManager(tmp_path, url="http://ha.test:8123", http=fake, exec_in=exec_in)
    with pytest.raises(HaError) as exc:
        m.onboard()
    assert "long-lived token" in str(exc.value)


def test_mcp_script_installs_integration_and_mints_a_token(manager, fake):
    manager.adopt_token("llat")
    out = manager.run_script("mcp", {})
    assert out["integration"]["created"] is True
    assert out["integration"]["entry_id"] == "mcp-entry"
    # a dedicated token, not the runtime's own
    assert out["token"] == "token-for-ThermoBench MCP"
    assert out["headers"]["Authorization"] == "Bearer token-for-ThermoBench MCP"
    assert out["url"] == "http://localhost:8124/api/mcp"
    assert out["sse"]["url"] == "http://localhost:8124/mcp_server/sse"
    # the handshake really ran
    assert out["check"]["ok"] is True
    assert out["check"]["tools"] == 3
    assert out["check"]["server"] == "home-assistant"
    assert out["check"]["protocol"] == "2025-06-18"


def test_mcp_script_is_idempotent(manager, fake):
    manager.adopt_token("llat")
    manager.run_script("mcp", {})
    flows_before = [c for c in fake.calls if c[1] == "/api/config/config_entries/flow"]
    tokens_before = [c for c in fake.calls
                     if c[1] == "/api/auth/long_lived_access_token"]
    out = manager.run_script("mcp", {})
    assert out["integration"]["created"] is False
    assert len([c for c in fake.calls
                if c[1] == "/api/config/config_entries/flow"]) == len(flows_before)
    assert len([c for c in fake.calls
                if c[1] == "/api/auth/long_lived_access_token"]) == len(tokens_before)
    # the stored token was reused
    assert out["token"] == "token-for-ThermoBench MCP"


def test_mcp_script_accepts_a_public_url(manager):
    manager.adopt_token("llat")
    out = manager.run_script("mcp", {"url": "http://192.168.1.9:8124/api/mcp"})
    assert out["url"] == "http://192.168.1.9:8124/api/mcp"
    assert manager.status()["mcp"]["url"] == "http://192.168.1.9:8124/api/mcp"


def test_mcp_status_hides_the_token_on_request(manager):
    manager.adopt_token("llat")
    manager.run_script("mcp", {"check": False})
    shown = manager.mcp_status()
    assert shown["installed"] is True
    assert shown["token_set"] is True
    assert shown["token"] == "token-for-ThermoBench MCP"
    hidden = manager.mcp_status(reveal=False)
    assert "token" not in hidden and "headers" not in hidden


def test_mcp_check_rejects_a_bad_token(manager, fake):
    manager.adopt_token("llat")
    with pytest.raises(HaError) as exc:
        manager.mcp_check("not-a-token")
    assert "initialize" in str(exc.value)


# ---- the bridge's discovery contract -------------------------------------------------
@pytest.fixture(scope="module")
def bridge():
    """The discovery half of the HA bridge, imported straight from the module file."""
    pytest.importorskip("paho.mqtt.client")
    spec = importlib.util.spec_from_file_location("tb_ha_bridge", BRIDGE_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Bridge()


@pytest.fixture
def discovered(bridge, engine):
    return bridge.entities(engine.describe_components(), engine.name)


def test_bool_sensors_become_binary_sensors_with_json_payloads(bridge, engine, discovered):
    """The simulator publishes bools as JSON, so the config must say true/false.

    With str(True) ("True") every binary sensor stays "unknown" in Home Assistant.
    """
    comps = engine.describe_components()
    bools = {(cid, s) for cid, c in comps.items()
             for s, spec in c["sensors"].items() if spec["kind"] == "bool"}
    assert bools, "the demo scenario must expose on/off sensors"
    for cid, sname in sorted(bools):
        cfg = discovered[f"homeassistant/binary_sensor/thermobench/"
                         f"{engine.name}_{cid}_{sname}/config"]
        assert cfg["payload_on"] == "true" and cfg["payload_off"] == "false"
        assert cfg["state_topic"] == f"thermobench/{engine.name}/sensors/{cid}/{sname}"


def test_momentary_controls_become_buttons(discovered, engine):
    cfg = discovered[f"homeassistant/button/thermobench/{engine.name}_mixer1_pulse_open/config"]
    assert cfg["command_topic"] == "thermobench/demo_house/control/mixer1/pulse_open/pulse"
    assert cfg["payload_press"] == "1"


def test_numeric_controls_become_numbers_with_the_spec_range(discovered):
    cfg = discovered["homeassistant/number/thermobench/demo_house_boiler1_setpoint/config"]
    assert cfg["command_topic"] == "thermobench/demo_house/control/boiler1/setpoint/set"
    assert cfg["min"] < cfg["max"]
    assert cfg["unit_of_measurement"] == "°C"


def test_every_entity_hangs_off_one_device(discovered):
    assert {cfg["device"]["name"] for cfg in discovered.values()} == \
        {"ThermoBench demo_house"}


def test_reachable_and_onboarded_when_the_wizard_endpoint_is_gone(manager, fake):
    """A finished instance 404s /api/ and /api/onboarding: neither is a liveness probe."""
    fake.steps = []
    fake.onboarding_gone = True
    st = manager.status()
    assert st["reachable"] is True
    assert st["onboarded"] is True            # no pending "user" step
    assert st["onboarding_steps"] == []
    assert st["error"] == ""


def test_onboard_logs_in_when_the_wizard_endpoint_is_gone(manager, fake):
    fake.steps = []
    fake.onboarding_gone = True
    out = manager.onboard("thermobench", "thermobench")
    assert out["owner_created"] is False      # nothing to create: it logged in
    assert out["token"]


def test_unreachable_when_nothing_answers(tmp_path):
    def dead(method, url, body=None, headers=None, timeout=30):
        raise HaError("connection refused")
    st = HaManager(tmp_path, url="http://ha.test:8123", http=dead).status()
    assert st["reachable"] is False
    assert "not reachable" in st["error"]


# ---- wiring: what a client gets without asking for the steps ---------------------
def wireable(manager):
    """A manager that can exec into the containers, and a log of what it ran."""
    ran = []

    def exec_in(service, argv, env=None):
        ran.append((service, argv, env or {}))
        # the long-lived token is minted over the websocket, inside the HA container
        if any("long_lived_access_token" in str(a) for a in argv):
            return 0, '{"token": "llat"}'
        return 0, "published 19 entities"

    manager._exec_in = exec_in
    return ran


def mqtt_flows(fake):
    return [c for c in fake.calls if c[1] == "/api/config/config_entries/flow"]


def test_wire_onboards_adds_mqtt_and_publishes_both_entity_sets(manager, fake, tmp_path):
    """A fresh instance must end up with entities without anyone running scripts."""
    ran = wireable(manager)
    assert manager.token == ""                     # nothing onboarded yet
    out = manager.wire({})
    assert out["wired"] is True
    assert "created the owner user" in out["steps"]["onboard"]
    assert "added broker mosquitto:1883" == out["steps"]["mqtt"]
    assert out["steps"]["bridge"]["returncode"] == 0
    assert out["steps"]["heatpumpsn"]["entities"]["returncode"] == 0
    # the MQTT integration is what makes discovery work at all
    assert fake.mqtt_entry is not None
    services = [(c[0], c[1][-1]) for c in ran if c[0] == "ha-bridge"]
    assert services == [("ha-bridge", "/app/bridge.py"),
                        ("ha-bridge", "/app/controller_entities.py")]
    assert ran[-1][2]["HPN_ENTITIES_IF_PRESENT"] == "1"


def test_wire_is_idempotent(manager, fake):
    wireable(manager)
    manager.adopt_token("llat")
    manager.wire({})
    flows = mqtt_flows(fake)
    out = manager.wire({})
    assert out["steps"]["mqtt"].startswith("already configured")
    assert mqtt_flows(fake) == flows               # no second config flow


def test_wire_reports_an_unreachable_instance(tmp_path):
    def dead(method, url, body=None, headers=None, timeout=30):
        raise HaError("connection refused")
    out = HaManager(tmp_path, url="http://ha.test:8123", http=dead).wire({})
    assert out["wired"] is False
    assert "not reachable" in out["reason"]


def test_wire_keeps_the_entities_when_the_blueprint_cannot_be_fetched(manager, fake):
    """The blueprint lives on GitHub; entities are local and must not depend on it."""
    ran = wireable(manager)
    manager.adopt_token("llat")

    def offline(url):
        raise HaError("network unreachable")

    manager._fetch = offline
    out = manager.wire({})
    assert out["steps"]["heatpumpsn"]["entities"]["returncode"] == 0
    assert "network unreachable" in out["steps"]["heatpumpsn"]["blueprint_error"]
    assert "/app/controller_entities.py" in ran[-1][1]


def test_start_wires_the_app(tmp_path, fake):
    """POST /rapi/ha/start is the only call a client needs to make."""
    started = []
    manager = HaManager(tmp_path, url="http://ha.test:8123", port=8124, http=fake,
                        fetch=lambda url: BLUEPRINT,
                        stack_up=lambda: started.append("up") or "compose up")
    wireable(manager)
    out = manager.start({})
    assert started == ["up"]
    assert out["started"] is True
    assert out["wired"] is True
    assert out["steps"]["mqtt"] == "added broker mosquitto:1883"
    assert out["token_set"] is True                # status is still reported
    assert "token" not in out                      # ...without leaking the token


def test_onboard_wires_unless_told_not_to(manager, fake):
    wireable(manager)
    out = manager.onboard()
    assert out["wiring"]["wired"] is True
    assert fake.mqtt_entry is not None


def test_wire_is_a_script(manager, fake):
    wireable(manager)
    manager.adopt_token("llat")
    out = manager.run_script("wire", {})
    assert out["script"] == "wire"
    assert out["wired"] is True
