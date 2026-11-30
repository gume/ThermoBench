"""ThermoBench runtime agent (L0).

A small HTTP API that runs on the target host and lets the dev machine manage
and inspect the running environment through a tunnel (localhost:xxxx):

  GET  /rapi/health                     agent info
  GET  /rapi/status                     stack containers + simulator /api/status
  GET  /rapi/logs?service=&tail=        container/process logs
  POST /rapi/up | /rapi/down | /rapi/restart     manage the docker stack
  POST /rapi/exec   {"service","cmd"}   run a debug command in a container
  POST /rapi/test?args=-q               run the pytest suite (inside the
                                        simulator container in docker mode)
  POST /rapi/refresh                    git pull (optional) + restart
  GET  /rapi/files?path=                list a folder inside the service folder
  GET  /rapi/file?path=&download=1      read / download a file
  POST /rapi/upload?path=               write one file (raw body)
  POST /rapi/upload-tar                 extract a tar/tar.gz of the code into the
                                        service folder (code push over plain HTTP)
  POST /rapi/screenshot?url=&full=1     dashboard screenshot via the screenshot
                                        module (profile "screenshot")
  GET  /rapi/controllers                local controller pods + remote registry
  POST /rapi/controllers/<name>/up|down start/stop a local controller container
  POST /rapi/controllers/register       register an external controller (heartbeat)
  POST /rapi/controllers/<n>/unregister drop one from the registry
  GET  /rapi/ha                         Home Assistant module status
  POST /rapi/ha/start                   start the module containers
  POST /rapi/ha/onboard                 create the owner user + long-lived token
  POST /rapi/ha/token                   adopt an existing long-lived token
  GET  /rapi/ha/scripts                 the integration scripts
  POST /rapi/ha/scripts/<name>          run one (mqtt, bridge, heatpumpsn, mcp, onboard)
  GET  /rapi/ha/mcp                     MCP endpoint + token for clients
  GET  /rapi/openapi.json | /rapi/docs  this API, machine-readable / Swagger UI

Safety: every file path is resolved and confined to TB_HOME (the service
folder). Nothing outside it is read or written. Docker is driven through the
mounted socket / CLI.
"""
from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file

try:                                    # imported as a package (tests, tooling)
    from .ha import HaManager
except ImportError:                     # run as a script: python3 runtime/agent.py
    from ha import HaManager

DEFAULT_TB_HOME = Path(__file__).resolve().parents[1]


def _detect_mode() -> str:
    env = os.environ.get("TB_AGENT_MODE", "").strip()
    if env in ("docker", "venv"):
        return env
    if shutil.which("docker"):
        try:
            r = subprocess.run(["docker", "info"], capture_output=True, timeout=10)
            if r.returncode == 0:
                return "docker"
        except Exception:
            pass
    return "venv"


def swagger_page(spec_url: str, title: str) -> str:
    """Swagger UI page for the runtime API (assets from CDN, spec served locally)."""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css">
<style>body{{margin:0;background:#14181d}}</style></head>
<body><div id="swagger-ui"></div>
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
<script>
if (window.SwaggerUIBundle) {{
  SwaggerUIBundle({{url: '{spec_url}', dom_id: '#swagger-ui', deepLinking: true}});
}} else {{
  document.body.innerHTML = '<p style="color:#d7dee6;font:14px system-ui;padding:24px">'
    + 'Swagger UI is unavailable offline. Raw spec: '
    + '<a style="color:#7fb2e5" href="{spec_url}">{spec_url}</a></p>';
}}
</script></body></html>
"""


AGENT_DESCRIPTION = """
# ThermoBench runtime agent (L0)

Management and debug API for the headless host that runs the simulator. The dev machine
reaches it through a tunnel (`ssh -L 8091:localhost:8091 <host>`), so `localhost:8091`
is enough.

What it does:

* **stack** — up/down/restart the docker compose project, tail logs, run a command in a
  container, run the test suite inside the simulator container.
* **code** — push files and tarballs into the service folder (plain HTTP, no git
  required), list and read files, download logs or artifacts.
* **controllers** — list, start and stop controller pods, and keep a registry of
  external controllers that heartbeat in from anywhere.
* **self-description** — this OpenAPI document and `/rapi/docs`.

Every path is confined to the service folder; nothing outside it is read or written.
""".strip()


def _truthy(value) -> bool:
    return str(value).lower() in ("1", "true", "yes", "on")


def agent_spec(tb_home, mode: str) -> dict:
    """OpenAPI 3.0 description of the runtime agent API."""

    def o(desc, schema=None):
        return {"description": desc,
                "content": {"application/json": {"schema": schema or {"type": "object"}}}}

    def e(desc="error"):
        return {"description": desc,
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}

    def q(name, desc, required=False, type_="string"):
        return {"name": name, "in": "query", "required": required, "description": desc,
                "schema": {"type": type_}}

    def p(name, desc="path parameter"):
        return {"name": name, "in": "path", "required": True, "description": desc,
                "schema": {"type": "string"}}

    return {
        "openapi": "3.0.3",
        "info": {"title": "ThermoBench runtime agent API", "version": "1.0.0",
                 "description": AGENT_DESCRIPTION},
        "servers": [{"url": "/", "description": f"this agent (mode: {mode})"}],
        "tags": [{"name": "stack", "description": "Containers: status, logs, lifecycle"},
                 {"name": "code", "description": "Code transfer and file access"},
                 {"name": "controllers", "description": "Controller pods and the remote registry"},
                 {"name": "homeassistant",
                  "description": "The Home Assistant module: module lifecycle, onboarding, "
                                 "integration scripts (MQTT, bridge, HeatpumpsN)"},
                 {"name": "debug", "description": "Tests, commands, screenshots"}],
        "paths": {
            "/rapi/health": {"get": {"tags": ["stack"], "summary": "Agent info",
                                    "responses": {"200": o("mode, service folder, modules")}}},
            "/rapi/status": {"get": {"tags": ["stack"], "summary": "Stack containers + simulator status",
                                     "responses": {"200": o("containers and simulator snapshot")}}},
            "/rapi/logs": {"get": {"tags": ["stack"], "summary": "Container or process logs",
                                   "parameters": [q("service", "compose service name; empty = all"),
                                                  q("tail", "lines (1..5000, default 200)")],
                                   "responses": {"200": o("log text")}}},
            "/rapi/install": {"post": {"tags": ["stack"],
                                       "summary": "Build what TB_MODULES needs (docker build / venv)",
                                       "description": "The API form of `bin/tbctl install`: "
                                                      "`docker compose build` for the core images "
                                                      "and the enabled modules, or create/refresh "
                                                      "`.venv` in venv mode. Nothing is installed "
                                                      "on the host.",
                                       "responses": {"200": o("build output"),
                                                     "500": e("build failed")}}},
            "/rapi/up": {"post": {"tags": ["stack"], "summary": "Bring the stack up",
                                  "responses": {"200": o("compose output")}}},
            "/rapi/down": {"post": {"tags": ["stack"], "summary": "Stop the stack (keeps this agent)",
                                    "parameters": [q("all", "1 = tear down everything including the agent")],
                                    "responses": {"200": o("stopped services")}}},
            "/rapi/restart": {"post": {"tags": ["stack"], "summary": "Recreate stack services (excludes the agent)",
                                       "responses": {"200": o("recreated services")}}},
            "/rapi/refresh": {"post": {"tags": ["stack", "code"],
                                       "summary": "git pull (optional) + restart",
                                       "responses": {"200": o("git output and restart result"),
                                                     "409": e("no git clone in the service folder")}}},
            "/rapi/exec": {"post": {"tags": ["debug"], "summary": "Run a shell command in a container",
                                    "requestBody": {"required": True, "content": {"application/json": {
                                        "schema": {"type": "object",
                                                   "properties": {"service": {"type": "string",
                                                                              "default": "simulator"},
                                                                  "cmd": {"type": "string"}},
                                                   "required": ["cmd"]}}}},
                                    "responses": {"200": o("returncode, stdout, stderr")}}},
            "/rapi/test": {"post": {"tags": ["debug"],
                                    "summary": "Run the pytest suite on this host (inside the simulator container)",
                                    "parameters": [q("args", "extra pytest arguments, default '-q'")],
                                    "responses": {"200": o("test output")}}},
            "/rapi/screenshot": {"get": {"tags": ["debug"], "summary": "Dashboard screenshot (screenshot module)",
                                         "parameters": [q("url", "page to capture"),
                                                        q("full", "1 = full page")],
                                         "responses": {"200": {"description": "PNG",
                                                               "content": {"image/png": {
                                                                   "schema": {"type": "string",
                                                                              "format": "binary"}}}}}}},
            "/rapi/files": {"get": {"tags": ["code"], "summary": "List a folder in the service folder",
                                    "parameters": [q("path", "relative folder path")],
                                    "responses": {"200": o("entries"), "404": e("not found")}}},
            "/rapi/file": {"get": {"tags": ["code"], "summary": "Read or download one file",
                                   "parameters": [q("path", "relative file path"),
                                                  q("download", "1 = attachment")],
                                   "responses": {"200": {"description": "file content"}}},
                           "delete": {"tags": ["code"], "summary": "Delete one file",
                                      "description": "Cleanup counterpart of /rapi/upload "
                                                     "(the smoke script uses it). Files "
                                                     "only; confined to the service folder.",
                                      "parameters": [q("path", "relative file path", True)],
                                      "responses": {"200": o("removed"),
                                                    "403": e("path outside the service folder"),
                                                    "404": e("not a file")}}},
            "/rapi/upload": {"post": {"tags": ["code"], "summary": "Write one file (raw body)",
                                      "parameters": [q("path", "relative target path", True)],
                                      "requestBody": {"required": True, "content": {
                                          "application/octet-stream": {"schema": {"type": "string",
                                                                                  "format": "binary"}}}},
                                      "responses": {"200": o("bytes written")}}},
            "/rapi/upload-tar": {"post": {"tags": ["code"],
                                          "summary": "Extract a tar/tar.gz of the code into the service folder",
                                          "requestBody": {"required": True, "content": {
                                              "application/octet-stream": {"schema": {"type": "string",
                                                                                      "format": "binary"}}}},
                                          "responses": {"200": o("extracted files")}}},
            "/rapi/controllers": {"get": {"tags": ["controllers"],
                                          "summary": "Local controller pods and the remote registry",
                                          "description": "Local entries come from "
                                                         "`controllers/<name>/controller.json` plus the "
                                                         "container state; remote entries are registered "
                                                         "at runtime and kept while their heartbeat is fresh "
                                                         "(ttl_s).",
                                          "responses": {"200": o("controllers")}}},
            "/rapi/controllers/register": {"post": {
                "tags": ["controllers"],
                "summary": "Register an external controller / send a heartbeat",
                "description": "Call again within `ttl_s` (default 120 s) to stay listed. Replaces the "
                               "fields sent.",
                "requestBody": {"required": True, "content": {"application/json": {
                    "schema": {"type": "object", "required": ["name"],
                               "properties": {"name": {"type": "string"},
                                              "url": {"type": "string"},
                                              "kind": {"type": "string", "enum": ["mqtt", "rest"]},
                                              "description": {"type": "string"},
                                              "scenario": {"type": "string"},
                                              "mqtt_prefix": {"type": "string"}}},
                    "example": {"name": "heatpumpsn-remote", "kind": "mqtt",
                                "url": "http://192.168.1.20:8080",
                                "mqtt_prefix": "heatpumpsn/controller"}}}},
                "responses": {"200": o("registered"), "400": e("invalid name")}}},
            "/rapi/controllers/{name}/unregister": {"post": {
                "tags": ["controllers"], "summary": "Remove a controller from the registry",
                "parameters": [p("name")],
                "responses": {"200": o("removed or not present")}}},
            "/rapi/controllers/{name}/up": {"post": {
                "tags": ["controllers"], "summary": "Start a local controller container",
                "parameters": [p("name")],
                "responses": {"200": o("compose output"), "404": e("unknown controller"),
                              "501": e("agent has no docker access")}}},
            "/rapi/controllers/{name}/down": {"post": {
                "tags": ["controllers"], "summary": "Stop a local controller container",
                "parameters": [p("name")],
                "responses": {"200": o("compose output"), "404": e("unknown controller"),
                              "501": e("agent has no docker access")}}},
            "/rapi/ha": {"get": {
                "tags": ["homeassistant"],
                "summary": "Home Assistant module status",
                "description": "Reachability, onboarding state, stored user, token present, "
                               "Home Assistant version and the available scripts. "
                               "`?reveal=1` also returns the token.",
                "parameters": [q("reveal", "1 = include the long-lived token")],
                "responses": {"200": o("module status")}}},
            "/rapi/ha/start": {"post": {
                "tags": ["homeassistant"],
                "summary": "Start the module containers",
                "description": "`docker compose up -d` for the homeassistant profile "
                               "(Home Assistant, the simulator bridge and the MQTT broker "
                               "when the mqtt module is enabled), then wait until HA answers. "
                               "The module must be listed in TB_MODULES.",
                "responses": {"200": o("compose output + status"),
                              "400": e("module not enabled or compose unavailable")}}},
            "/rapi/ha/onboard": {"post": {
                "tags": ["homeassistant"],
                "summary": "Create the owner user and a long-lived token",
                "description": "Runs Home Assistant's own onboarding (`POST /api/onboarding/"
                               "users`), then the login flow and "
                               "`/api/auth/long_lived_access_token`. On an instance that is "
                               "already onboarded it logs in with the given (or previously "
                               "stored) credentials instead. The token is stored in "
                               "`state/homeassistant.json` and returned once.",
                "requestBody": {"content": {"application/json": {"schema": {
                    "type": "object", "properties": {
                        "username": {"type": "string", "default": "thermobench"},
                        "password": {"type": "string", "default": "thermobench"},
                        "name": {"type": "string", "description": "display name of the owner"},
                        "language": {"type": "string", "default": "en"},
                        "lifespan": {"type": "integer", "default": 3650,
                                     "description": "token validity in days"},
                        "wait": {"type": "number", "default": 90,
                                 "description": "seconds to wait for HA to answer"}}},
                    "example": {"username": "thermobench", "password": "thermobench"}}}},
                "responses": {"200": o("url, username, token, version"),
                              "400": e("HA unreachable or onboarding refused")}}},
            "/rapi/ha/token": {"post": {
                "tags": ["homeassistant"],
                "summary": "Adopt an existing long-lived token",
                "description": "When you onboarded Home Assistant by hand in the browser, "
                               "create a token under Profile -> Security and post it here. "
                               "It is verified against `/api/config` before it is stored.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["token"],
                    "properties": {"token": {"type": "string"}}}}}},
                "responses": {"200": o("stored"), "400": e("rejected")}}},
            "/rapi/ha/scripts": {"get": {
                "tags": ["homeassistant"],
                "summary": "Integration scripts",
                "responses": {"200": o("name + description per script")}}},
            "/rapi/ha/mcp": {"get": {
                "tags": ["homeassistant"],
                "summary": "MCP connection info for clients",
                "description": "Home Assistant's Model Context Protocol server: whether "
                               "the integration is installed, the streamable-HTTP endpoint "
                               "(`/api/mcp`), the SSE fallback, the protocol version and "
                               "the token to send as `Authorization: Bearer`. `?reveal=0` "
                               "omits the token. Install it with POST /rapi/ha/scripts/mcp.",
                "parameters": [q("reveal", "0 = hide the token (default 1)")],
                "responses": {"200": o("endpoint, transport, token, entry state")}}},
            "/rapi/ha/scripts/{name}": {"post": {
                "tags": ["homeassistant"],
                "summary": "Run an integration script",
                "description": "`mqtt` adds the MQTT integration (broker, discovery), "
                               "`bridge` republishes the simulator entities, `heatpumpsn` "
                               "installs the HeatpumpsN blueprint and controller entities, "
                               "`onboard` is the same as POST /rapi/ha/onboard. The body is "
                               "passed to the script as parameters.",
                "parameters": [p("name", "mqtt | bridge | heatpumpsn | onboard")],
                "requestBody": {"content": {"application/json": {"schema": {
                    "type": "object", "additionalProperties": True},
                    "example": {"broker": "mosquitto", "port": 1883}}}},
                "responses": {"200": o("script result"), "400": e("failed or unknown script")}}},
            "/rapi/openapi.json": {"get": {"tags": ["debug"], "summary": "This document",
                                           "responses": {"200": o("OpenAPI 3.0")}}},
            "/rapi/docs": {"get": {"tags": ["debug"], "summary": "Swagger UI",
                                   "responses": {"200": {"description": "HTML"}}}},
        },
        "components": {"schemas": {
            "Error": {"type": "object",
                      "properties": {"ok": {"type": "boolean"}, "error": {"type": "string"}}},
        }},
        "x-service-folder": str(tb_home),
    }


def create_app(tb_home=None, mode=None, sim_url=None, shot_url=None) -> Flask:
    app = Flask("thermobench-runtime")
    app.config["TB_HOME"] = Path(tb_home or os.environ.get("TB_HOME") or DEFAULT_TB_HOME).resolve()
    app.config["MODE"] = mode or _detect_mode()
    app.config["SIM_URL"] = (sim_url or os.environ.get("SIM_URL")
                             or f"http://localhost:{os.environ.get('TB_PORT', '8081')}")
    app.config["SHOT_URL"] = shot_url if shot_url is not None else os.environ.get("SHOT_URL", "")
    app.config["TB_MODULES"] = [m for m in os.environ.get("TB_MODULES", "").split() if m]
    app.config["TB_SCENARIO"] = os.environ.get("TB_SCENARIO", "scenarios/demo_house.yaml")
    app.config["TB_PORT"] = os.environ.get("TB_PORT", "8081")
    app.config["HA_PORT"] = os.environ.get("TB_HA_PORT", "8124")
    # inside the stack the module is reached by service name; stand-alone hosts use
    # the published port instead
    app.config["HA_URL"] = (os.environ.get("HA_URL")
                            or (f"http://homeassistant:8123"
                                if app.config["MODE"] == "docker"
                                else f"http://localhost:{app.config['HA_PORT']}"))
    app.config["MAX_TEXT_BYTES"] = 2 * 1024 * 1024

    TB_HOME: Path = app.config["TB_HOME"]

    # ---- helpers -------------------------------------------------------------
    def err(exc, code=400):
        return jsonify({"ok": False, "error": str(exc)}), code

    def safe_path(rel: str) -> Path:
        rel = (rel or "").strip().lstrip("/")
        p = (TB_HOME / rel).resolve()
        if p != TB_HOME and TB_HOME not in p.parents:
            raise ValueError(f"path escapes the service folder: {rel!r}")
        return p

    def compose_args(project_dir: str) -> list:
        files = ["-f", str(TB_HOME / "docker-compose.yml")]
        profiles = []
        for m in app.config["TB_MODULES"]:
            profiles += ["--profile", m]
            for cand in (TB_HOME / "modules" / m / "docker-compose.yml",
                         TB_HOME / "modules.d" / m / "docker-compose.yml"):
                if cand.exists():
                    files += ["-f", str(cand)]
        return [*files, "--project-directory", project_dir, *profiles]

    def project_name() -> str:
        try:
            text = (TB_HOME / "docker-compose.yml").read_text()
        except OSError:
            return ""
        m = re.search(r"^name:\s*([A-Za-z0-9_.-]+)\s*$", text, re.MULTILINE)
        return m.group(1) if m else ""

    def host_project_dir():
        """The service folder as the docker daemon sees it (host path), or None.

        The agent runs inside a container where TB_HOME is a bind mount (e.g.
        /srv/thermobench), but the daemon resolves relative bind sources on the
        host. Using the container path would make `docker compose` create empty
        /srv/... folders on the host instead of mounting the service folder — and a
        file bind mount (mosquitto.conf) then fails outright.
        """
        if app.config["MODE"] != "docker":
            return str(TB_HOME)
        cached = app.config.get("HOST_PROJECT_DIR", "unset")
        if cached != "unset":
            return cached
        container_home = str(TB_HOME).rstrip("/")

        def is_container_path(path: str) -> bool:
            p = str(path).rstrip("/")
            return p == container_home or p.startswith(container_home + "/")

        # 1) authoritative: the host source of the mount that *is* TB_HOME. The daemon
        #    reports host paths, so this cannot be the container view.
        result = None
        try:
            r = run(["docker", "inspect", os.uname().nodename, "--format",
                     "{{range .Mounts}}{{.Source}}|{{.Destination}}{{println}}{{end}}"],
                    timeout=30)
            for line in (r.stdout or "").splitlines():
                src, _, dst = line.partition("|")
                if dst.strip().rstrip("/") == container_home and src.strip():
                    result = src.strip()
                    break
        except Exception:
            pass

        # 2) the compose plugin knows the host path of the project's config file. Only
        #    usable when the project was last touched on the host: when the agent created
        #    it, the recorded path is its own container path.
        if result is None:
            try:
                name = project_name()
                r = run(["docker", "compose", "ls", "--format", "json"], timeout=30)
                for entry in json.loads(r.stdout or "[]"):
                    if name and entry.get("Name") == name:
                        cfg = (entry.get("ConfigFiles") or "").split(",")[0].strip()
                        if cfg and not is_container_path(cfg):
                            result = str(Path(cfg).parent)
                        break
            except Exception:
                pass

        if result is None:
            print("[runtime-agent] WARN: cannot determine the host path of the "
                  "service folder; compose operations are disabled", flush=True)
        app.config["HOST_PROJECT_DIR"] = result
        return result

    def run(cmd, timeout=300, cwd=None):
        return subprocess.run(cmd, cwd=cwd or TB_HOME, capture_output=True,
                              text=True, timeout=timeout)

    class _Result:
        def __init__(self, returncode: int, stdout: str = "", stderr: str = ""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def dc(*args, timeout=300):
        project_dir = host_project_dir()
        if project_dir is None:
            return _Result(1, "", "cannot determine the host path of the service "
                                  "folder; run docker compose on the host instead")
        return run(["docker", "compose", *compose_args(project_dir), *args],
                   timeout=timeout)

    def stack_services() -> list:
        """Compose services except the agent's own ("runtime") container."""
        r = dc("config", "--services", timeout=60)
        return [s for s in (r.stdout or "").split() if s and s != "runtime"]

    def fix_tree_perms() -> None:
        """Make the service folder readable/manageable by the host user.

        Uploaded files are written by the container user; without this the folder
        can end up 0600 and the ssh fallback (bin/tbctl sync/deploy) cannot read it.
        """
        for root, dirs, files in os.walk(TB_HOME):
            try:
                os.chmod(root, 0o755)
            except OSError:
                pass
            for d in dirs:
                try:
                    os.chmod(os.path.join(root, d), 0o755)
                except OSError:
                    pass
            for f in files:
                mode = 0o755 if (f.endswith(".sh") or os.path.basename(root) == "bin") else 0o644
                try:
                    os.chmod(os.path.join(root, f), mode)
                except OSError:
                    pass

    def sim_probe(path="/api/status", timeout=3):
        try:
            with urllib.request.urlopen(app.config["SIM_URL"] + path, timeout=timeout) as r:
                return json.load(r)
        except Exception as e:
            return {"error": str(e)}

    def reachable_url(url: str) -> str:
        """Rewrite a tunnel URL into one the containers can reach.

        Clients hand in `http://localhost:<TB_PORT>/...` (the tunnel), but the screenshot
        container reaches the simulator as `http://simulator:8080/...`. Path and query are
        preserved; anything else is passed through untouched.
        """
        if app.config["MODE"] != "docker":
            return url
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return url
        if parts.hostname not in ("localhost", "127.0.0.1"):
            return url
        if str(parts.port or "") not in ("", str(app.config["TB_PORT"])):
            return url
        sim = urllib.parse.urlsplit(app.config["SIM_URL"])
        return urllib.parse.urlunsplit((sim.scheme, sim.netloc, parts.path or "/",
                                        parts.query, ""))

    def venv_pids():
        out = {}
        run_dir = TB_HOME / ".run"
        for name in ("simulator", "agent"):
            pid_file = run_dir / f"{name}.pid"
            if pid_file.exists():
                try:
                    pid = int(pid_file.read_text().strip())
                    os.kill(pid, 0)
                    out[name] = {"pid": pid, "running": True}
                except (ValueError, ProcessLookupError, PermissionError):
                    out[name] = {"running": False}
            else:
                out[name] = {"running": False}
        return out

    def venv_up():
        run_dir = TB_HOME / ".run"
        run_dir.mkdir(exist_ok=True)
        py = TB_HOME / ".venv" / "bin" / "python"
        if not py.exists():
            return {"error": "no .venv; run bin/tbctl install first"}, 500
        log = open(run_dir / "simulator.log", "ab")
        env = dict(os.environ, TB_PID_FILE=str(run_dir / "simulator.pid"))
        p = subprocess.Popen([str(py), "-m", "thermobench.server",
                              "--scenario", app.config["TB_SCENARIO"],
                              "--host", "0.0.0.0", "--port", app.config["TB_PORT"]],
                             cwd=TB_HOME, stdout=log, stderr=subprocess.STDOUT, env=env)
        (run_dir / "simulator.pid").write_text(str(p.pid))
        return {"pid": p.pid}

    def venv_down():
        run_dir = TB_HOME / ".run"
        stopped = []
        for name in ("simulator",):
            pid_file = run_dir / f"{name}.pid"
            if pid_file.exists():
                try:
                    os.kill(int(pid_file.read_text().strip()), 15)
                    stopped.append(name)
                except (ValueError, ProcessLookupError):
                    pass
                pid_file.unlink(missing_ok=True)
        return {"stopped": stopped}

    # ---- agent info ------------------------------------------------------------
    @app.get("/rapi/health")
    def health():
        return jsonify({"ok": True, "agent": "thermobench-runtime", "mode": app.config["MODE"],
                        "tb_home": str(TB_HOME), "host_dir": host_project_dir(),
                        "modules": app.config["TB_MODULES"], "time": time.time()})
    # ---- stack management --------------------------------------------------------
    @app.get("/rapi/status")
    def status():
        if app.config["MODE"] == "docker":
            r = dc("ps", "--format", "json", timeout=60)
            containers = []
            for line in (r.stdout or "").splitlines():
                line = line.strip()
                if line:
                    try:
                        containers.append(json.loads(line))
                    except ValueError:
                        containers.append({"raw": line})
            stack = {"ok": r.returncode == 0, "containers": containers,
                     "stderr": r.stderr[-2000:] if r.returncode else ""}
        else:
            stack = {"ok": True, "processes": venv_pids()}
        return jsonify({"ok": True, "mode": app.config["MODE"], "stack": stack,
                        "simulator": sim_probe()})

    @app.get("/rapi/logs")
    def logs():
        service = request.args.get("service", "")
        tail = request.args.get("tail", "200")
        try:
            tail_n = max(1, min(int(tail), 5000))
        except ValueError:
            return err("tail must be an integer")
        if app.config["MODE"] == "docker":
            args = ["logs", "--tail", str(tail_n)]
            if service:
                args.append(service)
            r = dc(*args, timeout=60)
            return jsonify({"ok": r.returncode == 0, "service": service or "all",
                            "logs": (r.stdout or "") + (r.stderr or "")})
        log_file = TB_HOME / ".run" / f"{service or 'simulator'}.log"
        if not log_file.exists():
            return err(f"no log file {log_file.name}", 404)
        lines = log_file.read_text(errors="replace").splitlines()[-tail_n:]
        return jsonify({"ok": True, "service": service or "simulator", "logs": "\n".join(lines)})

    @app.post("/rapi/install")
    def install():
        """Build what the current `TB_MODULES` need (the API form of `tbctl install`).

        Docker mode: `docker compose build` for the core images and the enabled modules.
        Venv mode: create/refresh `.venv` inside the service folder. Nothing is installed
        on the host either way.
        """
        if app.config["MODE"] == "docker":
            # Builds are client-side: the build contexts must be paths *this* container
            # can see, so the project directory is TB_HOME here. The host path is only
            # needed for `up`/`restart`, where the daemon resolves bind mounts.
            r = run(["docker", "compose", *compose_args(str(TB_HOME)), "build"],
                    timeout=1800)
            return jsonify({"ok": r.returncode == 0, "mode": "docker",
                            "output": (r.stdout + r.stderr)[-8000:]})
        venv = TB_HOME / ".venv"
        py = venv / "bin" / "python"
        requirements = TB_HOME / "requirements.txt"
        if not requirements.exists():
            return err(f"no requirements.txt in {TB_HOME}; this does not look like the "
                       "service folder", 500)
        steps = []
        if not py.exists():
            r = run(["python3", "-m", "venv", str(venv)], timeout=300)
            steps.append({"cmd": "venv create", "returncode": r.returncode,
                          "output": (r.stdout + r.stderr)[-2000:]})
            if r.returncode != 0:
                return jsonify({"ok": False, "mode": "venv", "steps": steps}), 500
        for args in (["pip", "install", "--quiet", "--upgrade", "pip"],
                     ["pip", "install", "--quiet", "-r", str(TB_HOME / "requirements.txt")]):
            r = run([str(venv / "bin" / "pip"), *args[1:]], timeout=1800)
            steps.append({"cmd": " ".join(args), "returncode": r.returncode,
                          "output": (r.stdout + r.stderr)[-2000:]})
            if r.returncode != 0:
                return jsonify({"ok": False, "mode": "venv", "steps": steps}), 500
        return jsonify({"ok": True, "mode": "venv", "steps": steps})

    @app.post("/rapi/up")
    def up():
        """Bring the stack up. The agent's own container is excluded: recreating it
        from inside would kill the process that is answering this request."""
        if app.config["MODE"] == "docker":
            names = stack_services()
            r = dc("up", "-d", *names) if names else dc("up", "-d")
            return jsonify({"ok": r.returncode == 0, "services": names or "all",
                            "output": (r.stdout + r.stderr)[-4000:]})
        return jsonify({"ok": True, "result": venv_up()})

    @app.post("/rapi/down")
    def down():
        """Stop the services. The agent itself keeps running so the API stays usable;
        use ?all=1 to tear down the whole stack (which also stops this agent)."""
        if app.config["MODE"] == "docker":
            if request.args.get("all") == "1":
                threading.Thread(target=lambda: dc("down"), daemon=True).start()
                return jsonify({"ok": True,
                                "note": "stopping the whole stack, including this agent"})
            names = stack_services()
            r = dc("stop", *names) if names else dc("stop")
            return jsonify({"ok": r.returncode == 0, "services": names or "all",
                            "output": (r.stdout + r.stderr)[-4000:]})
        return jsonify({"ok": True, "result": venv_down()})

    @app.post("/rapi/restart")
    def restart():
        """Recreate the stack services with the current code/config.

        The agent's own container ("runtime") is deliberately excluded: recreating
        it from inside would kill the running compose command mid-way.
        """
        if app.config["MODE"] == "docker":
            names = stack_services()
            if not names:
                return err("no services found in the compose project", 500)
            r = dc("up", "-d", "--force-recreate", "--no-deps", *names)
            return jsonify({"ok": r.returncode == 0, "services": names,
                            "output": (r.stdout + r.stderr)[-4000:]})
        venv_down()
        return jsonify({"ok": True, "result": venv_up()})

    @app.post("/rapi/refresh")
    def refresh():
        """Optional git path: pull from GitHub, then restart."""
        if not (TB_HOME / ".git").exists():
            return err("no git clone in the service folder (use /rapi/upload-tar to push code)", 409)
        r = run(["git", "-C", str(TB_HOME), "pull", "--ff-only"], timeout=120)
        if r.returncode != 0:
            return err(f"git pull failed: {r.stderr[-1000:]}", 500)
        return jsonify({"ok": True, "git": (r.stdout + r.stderr)[-2000:],
                        "restart": restart().get_json()})

    # ---- controllers (pods) ------------------------------------------------------
    # A controller is an external brain that drives the plant through the
    # simulator's controls and sensors. Two kinds are tracked:
    #   local  - a folder under controllers/<name>/ with controller.json metadata,
    #            optionally a compose service in the "controllers" profile
    #   remote - registered at runtime (POST /rapi/controllers/register) and kept
    #            alive by a heartbeat; they run anywhere and reach the simulator
    #            over MQTT or REST.
    CONTROLLERS_DIR = TB_HOME / "controllers"
    REGISTRY_PATH = TB_HOME / "state" / "controllers.json"
    HEARTBEAT_TTL_S = 120.0

    def load_registry() -> dict:
        try:
            data = json.loads(REGISTRY_PATH.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_registry(data: dict) -> None:
        REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        REGISTRY_PATH.write_text(json.dumps(data, indent=2, sort_keys=True))

    def local_controllers() -> list:
        out = []
        if not CONTROLLERS_DIR.is_dir():
            return out
        for meta_file in sorted(CONTROLLERS_DIR.glob("*/controller.json")):
            try:
                meta = json.loads(meta_file.read_text())
            except (OSError, ValueError):
                meta = {}
            meta.setdefault("name", meta_file.parent.name)
            meta.setdefault("kind", "rest")
            meta.setdefault("service", meta["name"])
            meta.setdefault("profile", "controllers")
            meta["directory"] = meta_file.parent.name
            meta["source"] = "local"
            out.append(meta)
        return out

    def container_states() -> dict:
        """service name -> {"state": ..., "status": ...} from docker compose ps."""
        if app.config["MODE"] != "docker":
            return {}
        r = dc("ps", "--format", "json", timeout=60)
        out = {}
        for line in (r.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            service = entry.get("Service") or entry.get("Name")
            if not service:
                continue
            out[service] = {"state": entry.get("State", ""), "status": entry.get("Status", ""),
                            "name": entry.get("Name", ""), "image": entry.get("Image", "")}
        return out

    def controller_list() -> dict:
        states = container_states()
        local = []
        for meta in local_controllers():
            entry = dict(meta)
            info = states.get(meta["service"])
            entry["running"] = bool(info and info["state"].lower() == "running")
            entry["status"] = info["status"] if info else ("unknown" if app.config["MODE"] != "docker"
                                                           else "stopped")
            local.append(entry)
        now = time.time()
        remote = []
        fresh = {}
        registry = load_registry()
        for name, entry in registry.items():
            last = float(entry.get("last_seen", 0) or 0)
            age = now - last
            if age > HEARTBEAT_TTL_S:
                continue  # heartbeat stopped: the controller is gone
            item = dict(entry)
            item["name"] = name
            item["age_s"] = round(age, 1)
            item["alive"] = True
            item["source"] = "remote"
            remote.append(item)
            fresh[name] = entry
        if len(fresh) != len(registry):
            save_registry(fresh)  # drop entries whose heartbeat stopped
        return {"ok": True, "mode": app.config["MODE"],
                "ttl_s": HEARTBEAT_TTL_S, "local": local,
                "remote": sorted(remote, key=lambda e: e["name"])}

    @app.get("/rapi/controllers")
    def controllers_list():
        return jsonify(controller_list())

    @app.post("/rapi/controllers/register")
    def controllers_register():
        """Register an external controller (heartbeat)."""
        body = request.get_json(silent=True) or {}
        name = str(body.get("name", "")).strip()
        if not name:
            return err("body must contain 'name'")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name):
            return err("name may only contain letters, digits, '_', '.' and '-'")
        registry = load_registry()
        entry = registry.get(name, {})
        entry.update({k: v for k, v in body.items() if k != "name"})
        entry["last_seen"] = time.time()
        entry.setdefault("url", "")
        entry.setdefault("kind", "rest")
        registry[name] = entry
        save_registry(registry)
        return jsonify({"ok": True, "name": name, "ttl_s": HEARTBEAT_TTL_S})

    @app.post("/rapi/controllers/<name>/unregister")
    def controllers_unregister(name):
        registry = load_registry()
        removed = registry.pop(name, None) is not None
        save_registry(registry)
        return jsonify({"ok": True, "removed": removed, "name": name})

    def controller_action(name: str, action: str):
        meta = next((m for m in local_controllers() if m["name"] == name), None)
        if meta is None:
            return err(f"no local controller named '{name}' "
                       f"(known: {[m['name'] for m in local_controllers()]})", 404)
        if app.config["MODE"] != "docker":
            return err("controller containers are managed by docker; this agent runs "
                       "without docker access", 501)
        profile = str(meta.get("profile") or "controllers")
        service = str(meta.get("service") or name)
        if action == "up":
            r = dc("--profile", profile, "up", "-d", "--no-deps", service, timeout=300)
        else:
            r = dc("stop", service, timeout=120)
        return jsonify({"ok": r.returncode == 0, "controller": name, "action": action,
                        "service": service,
                        "output": (r.stdout + r.stderr)[-4000:]})

    @app.post("/rapi/controllers/<name>/up")
    def controllers_up(name):
        return controller_action(name, "up")

    @app.post("/rapi/controllers/<name>/down")
    def controllers_down(name):
        return controller_action(name, "down")

    # ---- Home Assistant module -----------------------------------------------------
    def ha_stack_up() -> dict:
        services = [s for s in ("mosquitto", "homeassistant", "ha-bridge")
                    if s in stack_services()]
        if "homeassistant" not in services:
            raise RuntimeError("the homeassistant module is not enabled: add it to "
                               "TB_MODULES (config/tb.env) and restart the stack")
        r = dc("up", "-d", *services, timeout=900)
        if r.returncode != 0:
            raise RuntimeError(f"compose up failed: {(r.stderr or r.stdout)[-2000:]}")
        return {"services": services, "output": (r.stdout or "")[-4000:]}

    def ha_exec(service: str, argv: list, env: dict | None = None) -> tuple:
        opts = [f"--env={k}={v}" for k, v in (env or {}).items()]
        r = dc("exec", "-T", *opts, service, *argv, timeout=180)
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    HA = HaManager(TB_HOME, url=app.config["HA_URL"], port=app.config["HA_PORT"],
                   log=lambda m: print(f"[runtime-agent] {m}", flush=True),
                   exec_in=ha_exec, stack_up=ha_stack_up)

    @app.get("/rapi/ha")
    def ha_status():
        reveal = _truthy(request.args.get("reveal", ""))
        try:
            return jsonify({"ok": True, **HA.status(reveal=reveal)})
        except Exception as e:
            return err(e, 500)

    @app.post("/rapi/ha/start")
    def ha_start():
        try:
            return jsonify({"ok": True, **HA.start()})
        except Exception as e:
            return err(e, 400)

    @app.post("/rapi/ha/onboard")
    def ha_onboard():
        body = request.get_json(silent=True) or {}
        try:
            return jsonify({"ok": True, **HA.onboard(
                username=body.get("username"), password=body.get("password"),
                name=body.get("name"), language=body.get("language") or "en",
                lifespan=int(body.get("lifespan") or 3650),
                wait=float(body.get("wait") or 90))})
        except Exception as e:
            return err(e, 400)

    @app.post("/rapi/ha/token")
    def ha_token():
        body = request.get_json(silent=True) or {}
        try:
            return jsonify({"ok": True, **HA.adopt_token(body.get("token", ""))})
        except Exception as e:
            return err(e, 400)

    @app.get("/rapi/ha/scripts")
    def ha_scripts():
        return jsonify({"ok": True, "scripts": HA.scripts()})

    @app.get("/rapi/ha/mcp")
    def ha_mcp():
        """Everything an MCP client needs: endpoint, transport, token."""
        reveal = _truthy(request.args.get("reveal", "1"))
        try:
            return jsonify({"ok": True, **HA.mcp_status(reveal=reveal)})
        except Exception as e:
            return err(e, 500)

    @app.post("/rapi/ha/scripts/<name>")
    def ha_script(name):
        body = request.get_json(silent=True) or {}
        try:
            return jsonify({"ok": True, **HA.run_script(name, body)})
        except Exception as e:
            return err(e, 400)

    # ---- agent self-description ---------------------------------------------------
    @app.get("/rapi/openapi.json")
    def openapi_json():
        return jsonify(agent_spec(TB_HOME, app.config["MODE"]))

    @app.get("/rapi/docs")
    def docs():
        return Response(swagger_page("/rapi/openapi.json", "ThermoBench runtime API"),
                        mimetype="text/html")

    @app.post("/rapi/exec")
    def exec_cmd():
        body = request.get_json(silent=True) or {}
        cmd = body.get("cmd", "")
        service = body.get("service", "simulator")
        if not cmd:
            return err("body must contain 'cmd'")
        if app.config["MODE"] == "docker":
            r = dc("exec", "-T", service, "sh", "-c", cmd, timeout=120)
        else:
            r = run(["sh", "-c", cmd], timeout=120)
        return jsonify({"ok": r.returncode == 0, "returncode": r.returncode,
                        "stdout": r.stdout[-8000:], "stderr": r.stderr[-4000:]})

    @app.post("/rapi/test")
    def run_tests():
        """Run the test suite on this host (in the simulator container when docker mode)."""
        extra = shlex.split(request.args.get("args", "-q"))
        try:
            if app.config["MODE"] == "docker":
                r = dc("exec", "-T", "simulator", "python3", "-m", "pytest",
                       "tests/", *extra, timeout=900)
            else:
                py = TB_HOME / ".venv" / "bin" / "python"
                if not py.exists():
                    py = Path(shutil.which("python3") or "python3")
                r = run([str(py), "-m", "pytest", "tests/", *extra], timeout=900)
        except Exception as e:
            return err(f"failed to run tests: {e}", 500)
        return jsonify({"ok": r.returncode == 0, "returncode": r.returncode,
                        "output": (r.stdout + r.stderr)[-20000:]})

    # ---- files inside the service folder ------------------------------------------
    @app.get("/rapi/files")
    def files():
        try:
            p = safe_path(request.args.get("path", ""))
        except ValueError as e:
            return err(e, 403)
        if not p.exists():
            return err(f"not found: {p.relative_to(TB_HOME)}", 404)
        if p.is_file():
            st = p.stat()
            return jsonify({"ok": True, "path": str(p.relative_to(TB_HOME)), "type": "file",
                            "size": st.st_size, "mtime": st.st_mtime})
        entries = []
        for e in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:2000]:
            st = e.stat()
            entries.append({"name": e.name, "type": "dir" if e.is_dir() else "file",
                            "size": st.st_size, "mtime": st.st_mtime})
        return jsonify({"ok": True, "path": str(p.relative_to(TB_HOME)),
                        "type": "dir", "entries": entries})

    @app.get("/rapi/file")
    def file_get():
        try:
            p = safe_path(request.args.get("path", ""))
        except ValueError as e:
            return err(e, 403)
        if not p.is_file():
            return err("not a file", 404)
        if request.args.get("download") == "1":
            return send_file(p, as_attachment=True, download_name=p.name)
        data = p.read_bytes()
        if len(data) > app.config["MAX_TEXT_BYTES"]:
            return err(f"file too large ({len(data)} bytes); use download=1", 413)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return err("binary file; use download=1", 415)
        return jsonify({"ok": True, "path": str(p.relative_to(TB_HOME)),
                        "size": len(data), "content": text})

    @app.delete("/rapi/file")
    def file_delete():
        try:
            p = safe_path(request.args.get("path", ""))
        except ValueError as e:
            return err(e, 403)
        if not p.is_file():
            return err("not a file", 404)
        rel = str(p.relative_to(TB_HOME))
        p.unlink()
        return jsonify({"ok": True, "removed": rel})

    @app.post("/rapi/upload")
    def upload():
        try:
            p = safe_path(request.args.get("path", ""))
        except ValueError as e:
            return err(e, 403)
        if p.is_dir():
            return err("path is a directory", 400)
        data = request.get_data()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        fix_tree_perms()
        return jsonify({"ok": True, "path": str(p.relative_to(TB_HOME)), "size": len(data)})

    @app.post("/rapi/upload-tar")
    def upload_tar():
        """Receive a tar/tar.gz archive of the code and extract it into TB_HOME.

        This is the git-free code push: the dev side pipes `tar cz` into this
        endpoint through the tunnel. Member names are sanitized (no absolute
        paths, no '..', no symlinks/devices).
        """
        raw = request.get_data()
        if not raw:
            return err("empty body (expected tar/tar.gz)")
        try:
            tf = tarfile.open(fileobj=io.BytesIO(raw), mode="r:*")
        except tarfile.TarError as e:
            return err(f"not a tar archive: {e}")
        count = 0
        with tf:
            safe_members = []
            for m in tf.getmembers():
                parts = [p for p in Path(m.name).parts if p not in ("", "/", "..")]
                if not parts or Path(m.name).is_absolute() or ".." in Path(m.name).parts:
                    continue
                if m.issym() or m.islnk() or m.isdev():
                    continue
                m.name = str(Path(*parts))
                safe_members.append(m)
            tf.extractall(TB_HOME, members=safe_members)
            count = sum(1 for m in safe_members if m.isfile())
        fix_tree_perms()
        return jsonify({"ok": True, "files_written": count, "tb_home": str(TB_HOME)})

    # ---- screenshot ---------------------------------------------------------------
    @app.get("/rapi/screenshot")
    def screenshot():
        shot_url = app.config["SHOT_URL"]
        if not shot_url:
            return err("screenshot module not enabled; add 'screenshot' to TB_MODULES", 503)
        url = request.args.get("url", f"http://localhost:{app.config['TB_PORT']}/")
        url = reachable_url(url)
        full = "1" if request.args.get("full") == "1" else "0"
        query = f"{shot_url}?url={urllib.request.quote(url, safe='')}&full={full}"
        for extra in ("width", "height"):
            if request.args.get(extra):
                query += f"&{extra}={int(request.args[extra])}"
        try:
            with urllib.request.urlopen(query, timeout=120) as r:
                png = r.read()
                ctype = r.headers.get("Content-Type", "image/png")
        except Exception as e:
            return err(f"screenshot failed: {e}", 502)
        shots_dir = TB_HOME / "volumes" / "shots"
        shots_dir.mkdir(parents=True, exist_ok=True)
        fname = f"shot-{time.strftime('%Y%m%d-%H%M%S')}.png"
        (shots_dir / fname).write_bytes(png)
        return Response(png, mimetype=ctype,
                        headers={"Content-Disposition": f'inline; filename="{fname}"',
                                 "X-Saved-As": f"volumes/shots/{fname}"})

    return app


def main() -> int:
    port = int(os.environ.get("RUNTIME_PORT", "8091"))
    pid_file = os.environ.get("TB_PID_FILE")
    if pid_file:
        Path(pid_file).write_text(str(os.getpid()))
    app = create_app()
    print(f"[runtime-agent] mode={app.config['MODE']} tb_home={app.config['TB_HOME']} "
          f"listening on 0.0.0.0:{port}", flush=True)
    app.run(host="0.0.0.0", port=port, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
