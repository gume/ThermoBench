"""Home Assistant app support for the runtime agent.

The app (``apps/homeassistant``) runs two containers:

  homeassistant   ghcr.io/home-assistant/home-assistant:stable, config in
                  ``volumes/homeassistant`` inside the service folder
  ha-bridge       mirrors the running scenario into HA over MQTT discovery

This file is the *control* layer: it talks to Home Assistant's own HTTP API to
bring a fresh instance to a usable state, and it runs the integration scripts a
client asks for. Everything goes through the public HA API, so nothing outside
the service folder is touched and no host tool is needed:

  onboarding      POST /api/onboarding/users, then the login flow
                  (/auth/login_flow, /auth/token) and
                  /api/auth/long_lived_access_token — the result is a long-lived
                  token the client can use for its own scripts
  integrations    POST /api/config/config_entries/flow (e.g. the MQTT integration)
  blueprints      files written into <config>/blueprints/... (HeatpumpsN)
  bridge          docker exec one-shot discovery publish in the bridge container

State (base URL, user, token) is kept in ``state/homeassistant.json``, which is
git-ignored and lives inside the service folder like everything else.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_USER = "thermobench"
DEFAULT_PASSWORD = "thermobench"
DEFAULT_LANGUAGE = "en"
DEFAULT_TOKEN_NAME = "ThermoBench runtime"

# The MCP server integration (mcp_server) exposes Home Assistant over the Model
# Context Protocol: `POST /api/mcp` speaks streamable HTTP, `/mcp_server/sse` the older
# SSE transport. Both need an admin token, which is why the app mints one.
MCP_TOKEN_NAME = "ThermoBench MCP"
MCP_PATH = "/api/mcp"
MCP_PROTOCOL = "2025-06-18"
MCP_INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": MCP_PROTOCOL, "capabilities": {},
                             "clientInfo": {"name": "thermobench-runtime",
                                            "version": "1.0"}}}
MCP_TOOLS_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}

HEATPUMPSN_REPO = "https://github.com/gume/HeatpumpsN"
HEATPUMPSN_BLUEPRINT_URL = (
    "https://raw.githubusercontent.com/gume/HeatpumpsN/main/"
    "homeassistant/blueprints/automation/heatpumpsn/heating_keepalive.yaml"
)
HEATPUMPSN_BLUEPRINT_REL = "blueprints/automation/heatpumpsn/heating_keepalive.yaml"

LANDING = """
ThermoBench Home Assistant app

  GET  /rapi/ha                    app + Home Assistant status
  POST /rapi/ha/start              deploy + start the app containers, then wire it
  POST /rapi/ha/onboard            create the owner user and a long-lived token
  POST /rapi/ha/token              adopt an existing long-lived token
  GET  /rapi/ha/scripts            the integration scripts
  POST /rapi/ha/scripts/<name>     run one (see GET /rapi/ha/scripts)
  GET  /rapi/ha/mcp                MCP endpoint + token for clients

`start` and `onboard` already run the chain a fresh instance needs (onboarding ->
MQTT integration -> simulator entities -> HeatpumpsN entities and blueprint), so a
client only has to call `/rapi/ha/start`. Re-run it any time with
`POST /rapi/ha/scripts/wire`; the individual steps stay available as scripts, and
`POST /rapi/ha/scripts/mcp` adds Home Assistant's Model Context Protocol server.
"""

# Home Assistant creates long-lived tokens only over its websocket API
# (`auth/long_lived_access_token`); the old REST route is gone. The script below runs
# *inside the Home Assistant container* with its own aiohttp, so the runtime needs no
# websocket library and nothing is installed on the host.
WS_TOKEN_SCRIPT = r'''
import asyncio, json, os, sys
import aiohttp

async def main():
    token = os.environ["HA_TOKEN"]
    url = os.environ.get("HA_WS_URL", "http://127.0.0.1:8123/api/websocket")
    lifespan = int(os.environ.get("HA_LIFESPAN", "3650"))
    client_name = os.environ.get("HA_CLIENT_NAME", "ThermoBench runtime")
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(url, timeout=30) as ws:
            hello = await ws.receive_json()
            if hello.get("type") != "auth_required":
                print(json.dumps({"error": "unexpected greeting: %s" % hello}))
                return 1
            await ws.send_json({"type": "auth", "access_token": token})
            auth = await ws.receive_json()
            if auth.get("type") != "auth_ok":
                print(json.dumps({"error": "auth failed: %s" % auth}))
                return 1
            await ws.send_json({"id": 1, "type": "auth/long_lived_access_token",
                                "client_name": client_name,
                                "lifespan": lifespan})
            result = await ws.receive_json()
            if not result.get("success"):
                print(json.dumps({"error": result.get("error", result)}))
                return 1
            print(json.dumps({"token": result["result"]}))
            return 0

sys.exit(asyncio.run(main()))
'''


class HaError(Exception):
    """Home Assistant is unreachable, or refused what we asked."""


FORM_TYPE = "application/x-www-form-urlencoded"


def _urlopen_json(method: str, url: str, body=None, headers=None, timeout=30):
    """Default transport: (status, parsed-json-or-text).

    `/auth/token` is an OAuth style endpoint and takes form encoding; everything
    else in the HA API takes JSON. The caller picks by setting the content type.
    """
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        if isinstance(body, (bytes, str)):
            data = body.encode() if isinstance(body, str) else body
        elif hdrs.get("Content-Type", "").startswith(FORM_TYPE):
            data = urllib.parse.urlencode(body).encode()
        else:
            data = json.dumps(body).encode()
    hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode(errors="replace")
            status = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        status = e.code
    except Exception as e:
        raise HaError(f"{method} {url} failed: {e}") from e
    try:
        return status, json.loads(raw) if raw.strip() else {}
    except ValueError:
        return status, raw


class HaManager:
    """Drives one Home Assistant instance from inside the service folder."""

    def __init__(self, tb_home, url: str | None = None, port: str | int | None = None,
                 public_url: str | None = None, state_path: Path | None = None,
                 http=None, log=None, fetch=None, exec_in=None, stack_up=None):
        self.tb_home = Path(tb_home).resolve()
        # port is the published one (the edge); url is where the runtime itself
        # talks to Home Assistant, public_url what a client uses
        self.port = str(port or 8090)
        self.url = (url or f"http://localhost:{self.port}").rstrip("/")
        self.public_url = (public_url or f"http://localhost:{self.port}").rstrip("/")
        self.state_path = Path(state_path or self.tb_home / "state" / "homeassistant.json")
        self.config_dir = self.tb_home / "volumes" / "homeassistant"
        self._http = http or _urlopen_json
        self._log = log or (lambda msg: None)
        self._fetch = fetch or self._http_fetch
        # deploy/start the app containers (agent passes its compose driver)
        self._stack_up = stack_up
        # run a command inside an app container: (service, argv) -> (rc, out)
        self._exec_in = exec_in
        self._state = self._load()

    # ---- state ---------------------------------------------------------------
    def _load(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, **updates) -> dict:
        self._state.update(updates)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self._state, indent=2, sort_keys=True))
        return self._state

    def _http_fetch(self, url: str) -> str:
        status, data = self._http("GET", url)
        if status != 200:
            raise HaError(f"GET {url} -> {status}")
        return data if isinstance(data, str) else json.dumps(data)

    @property
    def token(self) -> str:
        return self._state.get("token", "")

    def client_id(self) -> str:
        """What HA calls this client; also the redirect URI of the login flow."""
        return self.public_url + "/"

    # ---- plumbing ------------------------------------------------------------
    def _call(self, method: str, path: str, body=None, auth: bool = True,
              token: str | None = None, form: bool = False) -> tuple[int, dict]:
        # the MCP endpoint insists on an Accept header, the rest ignores it
        headers = {"Accept": "application/json"}
        if form:
            headers["Content-Type"] = FORM_TYPE
        bearer = token if token is not None else self.token
        if auth and bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        return self._http(method, self.url + path, body, headers)

    def reachable(self, timeout: float = 3.0) -> bool:
        """Does Home Assistant answer at all?

        Any status below 500 counts: an onboarded instance answers `/api/` with 404,
        and `/api/onboarding` disappears once the wizard is complete, so neither can be
        used as the liveness probe.
        """
        try:
            status, _ = self._http("GET", self.url + "/api/", None, None, timeout)
            return status < 500
        except HaError:
            return False

    def wait_ready(self, timeout: float = 90.0, interval: float = 2.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.reachable():
                return True
            time.sleep(interval)
        return False

    def onboarding_steps(self) -> list[str]:
        """The onboarding steps that are still pending.

        Home Assistant lists every step with a ``done`` flag once the first one has
        run, so only the pending ones may be executed (it answers 403 otherwise).
        """
        status, data = self._call("GET", "/api/onboarding", auth=False)
        if status == 404:
            # the wizard ran and the endpoint is gone: nothing is pending
            return []
        if status != 200 or not isinstance(data, list):
            raise HaError(f"cannot read the onboarding state ({status})")
        steps = []
        for entry in data:
            if isinstance(entry, dict):
                if not entry.get("done"):
                    steps.append(str(entry.get("step", "")))
            else:
                steps.append(str(entry))
        return [s for s in steps if s]

    # ---- onboarding ----------------------------------------------------------
    def onboard(self, username: str | None = None, password: str | None = None,
                name: str | None = None, language: str = DEFAULT_LANGUAGE,
                lifespan: int = 3650, wait: float = 90.0,
                wire: bool = True) -> dict:
        """Bring HA to a usable state and return a long-lived access token.

        ``wire`` continues into ``wire()`` (MQTT, bridge and controller entities) so a
        client that only ever calls this route also ends up with entities. ``wire()``
        passes False to avoid coming back here.
        """
        username = username or self._state.get("username") or DEFAULT_USER
        password = password or self._state.get("password") or DEFAULT_PASSWORD
        name = name or "ThermoBench"
        if not self.wait_ready(timeout=wait):
            raise HaError(
                f"Home Assistant is not reachable at {self.url}; deploy the app first "
                "(POST /rapi/ha/start) and check the container logs")
        steps = self.onboarding_steps()
        created = False
        auth_code = ""
        if "user" in steps:
            status, data = self._call("POST", "/api/onboarding/users", {
                "client_id": self.client_id(), "name": name,
                "username": username, "password": password, "language": language,
            }, auth=False)
            if status not in (200, 201) or not isinstance(data, dict):
                raise HaError(f"creating the owner user failed ({status}): {data}")
            created = True
            auth_code = data.get("auth_code", "")
        # the remaining wizard steps are authenticated, so they come after the token
        access_token = (self._token_from_code(auth_code) if auth_code
                        else self._login(username, password))
        if not access_token:
            raise HaError("could not obtain an access token from Home Assistant")
        finished = self._finish_wizard(access_token)
        data = self.ensure_token(DEFAULT_TOKEN_NAME, "token", access_token)
        version = self._version(access_token)
        self._save(url=self.url, port=self.port, username=username, password=password,
                   token=data, created_at=time.time(), version=version,
                   owner_created=created)
        self._log(f"onboarded Home Assistant at {self.url} as {username}")
        out = {"url": self.url, "port": self.port, "username": username,
               "token": data, "version": version, "owner_created": created,
               "steps_completed": finished}
        if wire:
            out["wiring"] = self.wire({})
        return out

    def _finish_wizard(self, access_token: str) -> list[str]:
        """Complete the wizard steps that follow the owner user (best effort).

        They are optional for the API, but a pending one makes the web UI open the
        onboarding wizard on the first visit. `integration` marks itself done even
        when its URL check fails, so its error is not fatal.
        """
        done: list[str] = []
        for step in ("core_config", "analytics", "integration"):
            if step not in self.onboarding_steps():
                continue
            body = {}
            if step == "integration":
                body = {"client_id": self.client_id(), "redirect_uri": self.client_id()}
            st, detail = self._call("POST", f"/api/onboarding/{step}", body,
                                    token=access_token)
            if st in (200, 201):
                done.append(step)
            else:
                self._log(f"onboarding step {step} returned {st}: {detail}")
        return done

    def ensure_token(self, client_name: str, state_key: str,
                     access_token: str | None = None, lifespan: int = 3650) -> str:
        """A long-lived token of our own, reused while it keeps working.

        Home Assistant keeps one refresh token per client name and refuses a second
        one, so the token is only minted when there is no working one yet.
        """
        stored = self._state.get(state_key, "")
        if stored and self._version(stored):
            return stored
        bearer = access_token or self.token
        if not bearer:
            raise HaError("no Home Assistant token yet; run POST /rapi/ha/onboard or "
                          "POST /rapi/ha/token first")
        token = self.create_long_lived_token(bearer, int(lifespan), client_name)
        self._save(**{state_key: token})
        self._log(f"created a token for {client_name}")
        return token

    def create_long_lived_token(self, access_token: str, lifespan: int = 3650,
                                client_name: str = DEFAULT_TOKEN_NAME) -> str:
        """Trade a short-lived access token for a long-lived one."""
        if self._exec_in is not None:
            rc, out = self._exec_in(
                "homeassistant", ["python3", "-c", WS_TOKEN_SCRIPT],
                env={"HA_TOKEN": access_token, "HA_LIFESPAN": str(int(lifespan)),
                     "HA_CLIENT_NAME": client_name})
            payload = None
            for line in reversed((out or "").splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        payload = json.loads(line)
                    except ValueError:
                        payload = None
                    if payload is not None:
                        break
            if payload and payload.get("token"):
                return payload["token"]
            detail = str((payload or {}).get("error") or (out or "").strip()[-400:])
            # Home Assistant keeps one refresh token per client name and refuses a
            # second one; the refusal arrives as a bare "unknown_error" (the real
            # reason is only in the HA log). Retry once under a unique name, which
            # also covers the case where the settings of an earlier install are gone.
            if client_name == DEFAULT_TOKEN_NAME:
                stamped = f"{DEFAULT_TOKEN_NAME} {time.strftime('%Y-%m-%d %H:%M:%S')}"
                return self.create_long_lived_token(access_token, lifespan, stamped)
            raise HaError(f"creating a long-lived token failed (returncode {rc}): {detail}")
        # no docker access (venv mode): the old REST route, if this HA still has it
        status, data = self._call("POST", "/api/auth/long_lived_access_token", {
            "client_id": self.client_id(), "lifespan": int(lifespan),
            "name": client_name,
        }, token=access_token)
        if status not in (200, 201) or not isinstance(data, str):
            raise HaError(
                f"creating a long-lived token failed ({status}): {data}. Home Assistant "
                "only issues them over its websocket API, which the runtime drives "
                "inside the container; deploy the app, or create a token "
                "in the HA UI and POST it to /rapi/ha/token")
        return data

    def _token_from_code(self, code: str) -> str | None:
        if not code:
            return None
        status, data = self._call("POST", "/auth/token", {
            "grant_type": "authorization_code", "code": code,
            "client_id": self.client_id(),
        }, auth=False, form=True)
        if status == 200 and isinstance(data, dict):
            return data.get("access_token")
        raise HaError(f"exchanging the authorization code failed ({status}): {data}")

    def _login(self, username: str, password: str) -> str | None:
        status, flow = self._call("POST", "/auth/login_flow", {
            "client_id": self.client_id(),
            "handler": ["homeassistant", None],
            "redirect_uri": self.client_id(),
        }, auth=False)
        if status != 200 or not isinstance(flow, dict) or not flow.get("flow_id"):
            raise HaError(f"starting the login flow failed ({status}): {flow}")
        status, result = self._call("POST",
                                    f"/auth/login_flow/{flow['flow_id']}", {
                                        "client_id": self.client_id(),
                                        "username": username, "password": password,
                                    }, auth=False)
        if status != 200 or not isinstance(result, dict):
            raise HaError(f"login failed ({status}): {result}")
        if result.get("type") != "create_entry":
            raise HaError(f"login rejected: {result.get('errors') or result}")
        return self._token_from_code(result.get("result", ""))

    def adopt_token(self, token: str) -> dict:
        """Use a token the user created in the HA UI instead of onboarding."""
        token = (token or "").strip()
        if not token:
            raise HaError("token is empty")
        status, data = self._call("GET", "/api/config", token=token)
        if status != 200:
            raise HaError(f"Home Assistant rejected the token ({status})")
        self._save(url=self.url, port=self.port, token=token,
                   version=(data or {}).get("version", ""), created_at=time.time(),
                   owner_created=self._state.get("owner_created", False))
        return {"url": self.url, "token": token, "version": self._state.get("version", "")}

    def _version(self, token: str | None = None) -> str:
        status, data = self._call("GET", "/api/config", token=token)
        if status == 200 and isinstance(data, dict):
            return str(data.get("version", ""))
        return ""

    # ---- Model Context Protocol ----------------------------------------------
    def mcp_entry(self) -> dict | None:
        """The `mcp_server` config entry, if the integration is installed."""
        status, data = self._call("GET",
                                  "/api/config/config_entries/entry?domain=mcp_server")
        if status != 200 or not isinstance(data, list):
            return None
        for entry in data:
            if entry.get("domain") == "mcp_server":
                return entry
        return None

    def ensure_mcp(self) -> dict:
        """Add Home Assistant's MCP server integration (idempotent)."""
        entry = self.mcp_entry()
        if entry is not None:
            return {"created": False, "entry_id": entry.get("entry_id"),
                    "state": entry.get("state"), "title": entry.get("title")}
        status, flow = self._call("POST", "/api/config/config_entries/flow",
                                  {"handler": "mcp_server"})
        if status not in (200, 201) or not isinstance(flow, dict):
            raise HaError(f"cannot start the mcp_server config flow ({status}): {flow}")
        if flow.get("type") == "create_entry":
            return {"created": True, "entry_id": (flow.get("result") or {}).get("entry_id")}
        status, result = self._call(
            "POST", f"/api/config/config_entries/flow/{flow.get('flow_id')}", {})
        if status not in (200, 201) or not isinstance(result, dict):
            raise HaError(f"mcp_server config flow failed ({status}): {result}")
        if result.get("type") != "create_entry":
            raise HaError(f"mcp_server config flow did not complete: "
                          f"{result.get('errors') or result}")
        self._log("MCP server integration added")
        return {"created": True,
                "entry_id": (result.get("result") or {}).get("entry_id"),
                "title": result.get("title")}

    def mcp_url(self, public: bool = True) -> str:
        """Where a client reaches the MCP server.

        `public` gives the address a client uses (the tunnel), otherwise the in-stack
        one the runtime itself talks to.
        """
        if public:
            return (self._state.get("mcp_public_url")
                    or f"{self.public_url}{MCP_PATH}")
        return self.url + MCP_PATH

    def mcp_check(self, token: str | None = None) -> dict:
        """Speak MCP to the server: initialize, then list its tools."""
        token = token or self._state.get("mcp_token") or self.token
        if not token:
            raise HaError("no token for the MCP server yet; run the 'mcp' script")
        status, init = self._call("POST", MCP_PATH, MCP_INITIALIZE, token=token)
        if status != 200 or not isinstance(init, dict) or "result" not in init:
            raise HaError(f"MCP initialize failed ({status}): {init}")
        result = init["result"] or {}
        status, listing = self._call("POST", MCP_PATH, MCP_TOOLS_LIST, token=token)
        tools = []
        if status == 200 and isinstance(listing, dict):
            tools = [t.get("name") for t in
                     ((listing.get("result") or {}).get("tools") or []) if t.get("name")]
        return {"ok": status == 200,
                "server": (result.get("serverInfo") or {}).get("name"),
                "protocol": result.get("protocolVersion"),
                "tools": len(tools), "sample_tools": tools[:6]}

    def mcp_status(self, reveal: bool = True) -> dict:
        """Connection info for an MCP client, plus whether the integration is loaded."""
        entry = None
        if self.token and self.reachable():
            try:
                entry = self.mcp_entry()
            except HaError:
                entry = None
        token = self._state.get("mcp_token", "")
        out = {
            "installed": entry is not None,
            "entry": ({k: entry.get(k) for k in ("entry_id", "state", "title")}
                      if entry else None),
            "transport": "streamable-http",
            "protocol": MCP_PROTOCOL,
            "url": self.mcp_url(public=True),
            "stack_url": self.mcp_url(public=False),
            "sse_url": self.mcp_url(public=True).replace(MCP_PATH, "/mcp_server/sse"),
            "token_set": bool(token),
        }
        if reveal and token:
            out["token"] = token
            out["headers"] = {"Authorization": f"Bearer {token}"}
        return out

    # ---- wiring --------------------------------------------------------------
    def mqtt_entry(self) -> dict | None:
        """The MQTT config entry, when Home Assistant has one and it is loaded."""
        status, entries = self._call("GET", "/api/config/config_entries/entry")
        if status != 200 or not isinstance(entries, list):
            return None
        for entry in entries:
            if isinstance(entry, dict) and entry.get("domain") == "mqtt":
                return entry
        return None

    def wire(self, params: dict | None = None) -> dict:
        """Bring a running Home Assistant to the state a client expects.

        Onboarding -> MQTT integration -> simulator entities -> HeatpumpsN. Every
        step is idempotent and reported, never fatal: a client that calls
        ``POST /rapi/ha/start`` gets a usable Home Assistant without knowing this
        list, and one that cares can see exactly what happened.

        Without the MQTT integration Home Assistant accepts the bridge's discovery
        messages and ignores them, which looks like "no entities" from the outside —
        that is why this runs on every start.
        """
        params = params or {}
        out: dict = {"steps": {}}
        if not self.reachable():
            return {**out, "wired": False,
                    "reason": f"Home Assistant not reachable at {self.url}"}
        if not self.token or not self._version():
            # no token, or one Home Assistant no longer accepts (it revokes them on a
            # reset): log in again rather than reporting "wired" with dead entities
            try:
                self.onboard(username=params.get("username"),
                             password=params.get("password"), name=params.get("name"),
                             language=params.get("language") or DEFAULT_LANGUAGE,
                             wait=float(params.get("wait") or 90), wire=False)
                out["steps"]["onboard"] = (
                    "created the owner user and a token" if self._state.get("owner_created")
                    else "logged in and refreshed the token")
            except HaError as e:
                return {**out, "wired": False, "reason": f"onboarding failed: {e}"}
        entry = self.mqtt_entry()
        if entry is not None:
            out["steps"]["mqtt"] = f"already configured ({entry.get('state')})"
        else:
            try:
                result = self.script_mqtt(params.get("mqtt") or {})
                out["steps"]["mqtt"] = f"added broker {result.get('broker')}:{result.get('port')}"
                # discovery only flows once the integration is loaded and connected
                for _ in range(20):
                    entry = self.mqtt_entry()
                    if entry is not None and entry.get("state") == "loaded":
                        break
                    time.sleep(0.5)
            except HaError as e:
                out["steps"]["mqtt"] = f"failed: {e}"
        try:
            out["steps"]["bridge"] = self.script_bridge({})
        except HaError as e:
            out["steps"]["bridge"] = f"failed: {e}"
        try:
            out["steps"]["heatpumpsn"] = self.script_heatpumpsn(
                {"entities": True, "blueprint": params.get("blueprint", True),
                 "lenient": True})
        except HaError as e:
            out["steps"]["heatpumpsn"] = f"failed: {e}"
        out["wired"] = all(not isinstance(v, str) or not v.startswith("failed")
                           for v in out["steps"].values())
        self._log("wired Home Assistant: " + ", ".join(sorted(out["steps"])))
        return out

    # ---- status --------------------------------------------------------------
    def status(self, reveal: bool = False) -> dict:
        steps: list[str] | None = None
        version = ""
        error = ""
        reachable = self.reachable()
        if reachable:
            try:
                steps = self.onboarding_steps()
            except HaError as e:
                error = str(e)
            if self.token:
                version = self._version()
        else:
            error = f"Home Assistant not reachable at {self.url}"
        out = {
            "url": self.url, "port": self.port, "config_dir": str(self.config_dir),
            "config_dir_exists": self.config_dir.is_dir(),
            "reachable": reachable,
            "onboarded": steps is not None and "user" not in steps,
            "onboarding_steps": steps,
            "username": self._state.get("username", ""),
            "token_set": bool(self.token),
            # a stored token that Home Assistant rejects is worse than none: the
            # scripts look configured and nothing works
            "token_valid": (bool(version) if reachable and self.token else None),
            "version": version or self._state.get("version", ""),
            "error": error,
            "mcp": {"url": self.mcp_url(public=True),
                    "token_set": bool(self._state.get("mcp_token"))},
            "scripts": [s["name"] for s in self.scripts()],
        }
        if reveal and self.token:
            out["token"] = self.token
        return out

    # ---- app lifecycle -------------------------------------------------------
    def start(self, params: dict | None = None) -> dict:
        """Deploy/start the app containers and wire what a client expects.

        Starting the app is the moment a stack goes from "containers running" to
        "usable": the owner user and token, the MQTT integration, the simulator
        entities and the HeatpumpsN controller entities. That happens here so a
        client does not have to know the sequence.
        """
        if self._stack_up is None:
            raise HaError("this runtime has no compose driver; deploy the app with "
                          "bin/tbctl app homeassistant deploy on the host")
        out = self._stack_up()
        self.wait_ready(timeout=120)
        wired = self.wire(params or {})
        return {"started": True, "output": out, **wired, **self.status()}

    # ---- scripts -------------------------------------------------------------
    def scripts(self) -> list[dict]:
        return [
            {"name": "wire", "description":
                "Everything a fresh instance needs, idempotent: onboarding + token, "
                "the MQTT integration, the simulator entities and the HeatpumpsN "
                "controller entities + blueprint (params: blueprint=false to skip the "
                "download, mqtt={broker, port} to point at another broker). App start "
                "and onboarding already run this."},
            {"name": "mqtt", "description":
                "Add the MQTT integration pointing at the stack broker, with discovery "
                "enabled (params: broker, port, username, password, discovery_prefix)."},
            {"name": "bridge", "description":
                "Push the simulator entities into Home Assistant right now (the bridge "
                "container also does this every few seconds)."},
            {"name": "heatpumpsn", "description":
                f"Install the HeatpumpsN Home Assistant files from {HEATPUMPSN_REPO} "
                "(blueprint for the heating keep-alive) and publish entities for the "
                "controller topics (params: entities=false to skip, base_topic)."},
            {"name": "mcp", "description":
                "Add the Model Context Protocol server integration, mint a token for "
                "MCP clients and verify the connection (params: url, token_name, "
                "check=false to skip the handshake)."},
            {"name": "onboard", "description":
                "Create the owner user and a long-lived token (same as POST /rapi/ha/"
                "onboard; params: username, password, name, language, lifespan)."},
        ]

    def run_script(self, name: str, params: dict | None = None) -> dict:
        params = params or {}
        handlers = {
            "wire": self.wire,
            "mqtt": self.script_mqtt,
            "bridge": self.script_bridge,
            "heatpumpsn": self.script_heatpumpsn,
            "mcp": self.script_mcp,
            "onboard": self.script_onboard,
        }
        handler = handlers.get(name)
        if handler is None:
            raise HaError(f"unknown script '{name}'; available: {sorted(handlers)}")
        if not self.token and name not in ("onboard", "wire"):
            raise HaError("no Home Assistant token yet; run POST /rapi/ha/onboard or "
                          "POST /rapi/ha/token first")
        return {"script": name, "ok": True, **handler(params)}

    def script_onboard(self, params: dict) -> dict:
        return self.onboard(username=params.get("username"),
                            password=params.get("password"),
                            name=params.get("name"),
                            language=params.get("language") or DEFAULT_LANGUAGE,
                            lifespan=int(params.get("lifespan") or 3650))

    def script_mcp(self, params: dict) -> dict:
        """Add the MCP server, mint a token for clients and verify the handshake."""
        if params.get("url"):
            self._save(mcp_public_url=params["url"])
        entry = self.ensure_mcp()
        token = self.ensure_token(params.get("token_name") or MCP_TOKEN_NAME, "mcp_token")
        out = {"integration": entry, "transport": "streamable-http",
               "url": self.mcp_url(public=True), "stack_url": self.mcp_url(False),
               "token": token, "headers": {"Authorization": f"Bearer {token}"},
               "sse": {"url": self.mcp_url(public=True).replace(MCP_PATH, "/mcp_server/sse"),
                       "note": "older transport; only if your client needs SSE"}}
        if params.get("check", True):
            out["check"] = self.mcp_check(token)
        self._log(f"MCP server ready at {out['url']}")
        return out

    def script_mqtt(self, params: dict) -> dict:
        broker = params.get("broker") or "mosquitto"
        port = int(params.get("port") or 1883)
        status, flow = self._call("POST", "/api/config/config_entries/flow", {
            "handler": "mqtt", "show_advanced_options": False,
        })
        if status not in (200, 201) or not isinstance(flow, dict):
            raise HaError(f"cannot start the MQTT config flow ({status}): {flow}")
        if flow.get("type") == "create_entry":
            return {"created": True, "flow_id": flow.get("flow_id"),
                    "note": "MQTT was already configured"}
        flow_id = flow.get("flow_id")
        # The MQTT config flow takes the broker plus a collapsed "other settings"
        # section. MQTT discovery is always on in current Home Assistant and its
        # prefix is fixed to "homeassistant", which is what the bridge publishes to.
        payload = {
            "broker": broker, "port": port,
            "protocol": params.get("protocol") or "3.1.1",
            "username": params.get("username") or "",
            "password": params.get("password") or "",
            "other_settings": {
                "set_client_cert": False,
                "set_ca_cert": params.get("set_ca_cert") or "off",
                "transport": params.get("transport") or "tcp",
            },
        }
        status, result = self._call("POST", f"/api/config/config_entries/flow/{flow_id}",
                                    payload)
        if status not in (200, 201) or not isinstance(result, dict):
            raise HaError(f"MQTT config flow failed ({status}): {result}")
        if result.get("type") != "create_entry" or result.get("errors"):
            raise HaError(f"MQTT config flow did not complete: "
                          f"{result.get('errors') or result}")
        self._log(f"MQTT integration added (broker {broker}:{port})")
        return {"created": True, "broker": broker, "port": port,
                "title": result.get("title", "MQTT")}

    def script_bridge(self, params: dict) -> dict:
        if self._exec_in is None:
            raise HaError("this runtime cannot exec into the bridge container")
        rc, out = self._exec_in("ha-bridge", ["python3", "/app/bridge.py"],
                                env={"BRIDGE_ONESHOT": "1"})
        return {"returncode": rc, "output": out.strip(), "hint":
                "entities appear under the ThermoBench device in Home Assistant"}

    def script_heatpumpsn(self, params: dict) -> dict:
        """Entities first (local, always possible), the blueprint best effort.

        The blueprint comes from the HeatpumpsN repository, so a runtime without
        outbound network still gives Home Assistant the entities and simply reports
        the download failure instead of failing the whole script.
        """
        detail: dict = {}
        if params.get("entities", True):
            if self._exec_in is None:
                detail["entities"] = "skipped: this runtime cannot exec into the bridge"
            else:
                rc, out = self._exec_in(
                    "ha-bridge", ["python3", "/app/controller_entities.py"],
                    env={"HPN_BASE_TOPIC": params.get("base_topic") or "heatpumpsn/controller",
                         "HPN_ENTITIES_IF_PRESENT":
                             "1" if params.get("if_present", True) else "0"})
                detail["entities"] = {"returncode": rc, "output": out.strip()}
        installed: list[str] = []
        if params.get("blueprint", True):
            url = params.get("url") or HEATPUMPSN_BLUEPRINT_URL
            target = self.config_dir / HEATPUMPSN_BLUEPRINT_REL
            try:
                content = self._fetch(url)
                if "blueprint:" not in content:
                    raise HaError(f"{url} does not look like a blueprint")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
                installed.append(str(target.relative_to(self.config_dir)))
                # make HA re-read blueprints and automations
                status, _ = self._call("POST", "/api/services/automation/reload", {})
                detail["reloaded"] = status in (200, 201)
            except (HaError, OSError) as e:
                if not params.get("lenient"):
                    raise HaError(f"cannot install the blueprint: {e}") from e
                detail["blueprint_error"] = f"{e} (entities are unaffected)"
        return {"blueprint": HEATPUMPSN_BLUEPRINT_REL, "source": HEATPUMPSN_REPO,
                "installed": installed, **detail}
