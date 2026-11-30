"""ThermoBench runtime agent (L0).

The only thing `install.sh` puts on the target host: one container with this API.
It manages *apps* — the simulator, an MQTT broker, Home Assistant, controller
pods, a screenshot service — over the host's docker daemon:

  GET  /rapi/health                     agent info, deployed + available apps
  GET  /rapi/status                     stack containers + simulator /api/status
  GET  /rapi/logs?service=&tail=        container logs
  GET  /rapi/apps                       available apps, deployed apps, their state,
                                        plus the registry of apps running elsewhere
  POST /rapi/apps/<name>/deploy         fetch its source, build it, start it
  POST /rapi/apps/<name>/up | /down     start / stop a deployed app
  POST /rapi/apps/register              register an external app (heartbeat)
  POST /rapi/apps/<name>/unregister     drop it from the registry
  POST /rapi/deploy                     deploy a set of apps (default: TB_APPS)
  POST /rapi/up | /rapi/down            start / stop the deployed apps
  POST /rapi/restart                    recreate the deployed apps
  POST /rapi/install                    build the images of the deployed apps
  POST /rapi/refresh                    re-fetch app sources, rebuild, restart
  POST /rapi/exec   {"service","cmd"}   run a debug command in a container
  POST /rapi/test?args=-q               run the pytest suite (simulator container)
  GET  /rapi/files?path=                list a folder inside the service folder
  GET  /rapi/file?path=&download=1      read / download a file
  DELETE /rapi/file?path=               delete a file
  POST /rapi/upload?path=               write one file (raw body)
  POST /rapi/upload-tar                 extract a tar/tar.gz into the service folder
  GET  /rapi/screenshot?url=&full=1     dashboard screenshot (screenshot app)
  GET  /rapi/ha ...                     Home Assistant: status, onboarding, scripts, MCP
  GET  /rapi/openapi.json | /rapi/docs  this API, machine-readable / Swagger UI

Docker is the only mode: the agent needs the daemon to do anything useful, and
`install.sh` refuses to install where docker is missing or not reachable. Without
docker the agent still starts in `offline` mode so the file/code endpoints and this
documentation keep working (that is also how the test suite runs it).

Safety: every file path is resolved and confined to TB_HOME (the service folder).
Nothing outside it is read or written.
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
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file

try:                                    # imported as a package (tests, tooling)
    from .ha import HaManager
except ImportError:                     # run as a script: python3 runtime/agent.py
    from ha import HaManager

DEFAULT_TB_HOME = Path(__file__).resolve().parents[1]


def _read_admin_page() -> str | None:
    """The admin dashboard is a static file next to this one (no build step)."""
    try:
        return (Path(__file__).resolve().parent / "admin.html").read_text(encoding="utf-8")
    except OSError:
        return None


ADMIN_HTML = _read_admin_page()
# `edge` is the single door (apps/edge): one port, routed by Host header
DEFAULT_APPS = ("simulator", "edge")
# the app that publishes the only host port: it is deployed and kept running
# unconditionally, so that a client can always reach this API
EDGE_APP = "edge"
# the runtime's own version: what the admin page and /rapi/versions report, and what
# an app's recorded version is compared against
AGENT_VERSION = "1.2.0"
HEARTBEAT_TTL_S = 120.0


def _detect_mode() -> str:
    """`docker` when the daemon is reachable through the CLI, else `offline`."""
    if os.environ.get("TB_AGENT_MODE", "").strip() == "offline":
        return "offline"
    if shutil.which("docker"):
        try:
            r = subprocess.run(["docker", "info"], capture_output=True, timeout=10)
            if r.returncode == 0:
                return "docker"
        except Exception:
            pass
    return "offline"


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

One of the two containers `install.sh` puts on the target host (this one and the
edge). It publishes no port itself: the dev machine reaches it through the single
forwarded port, e.g. `ssh -L 8090:localhost:8090 <host>` then
`curl localhost:8090/rapi/health`. The API is unauthenticated, keep it on localhost.

What it does:

* **apps** — the deployable units. `simulator` is the core app and is deployed by
  default; `mqtt`, `homeassistant`, `heatpumpsn`, `screenshot` and `control` are
  add-ons you deploy when you need them. Deploying fetches the app's source (from
  `TB_REPO`, or it is already in the service folder), builds its images and starts
  its compose profile. Apps may also run elsewhere: they register with a heartbeat
  and show up in the same list.
* **stack** — start/stop/restart the deployed apps, tail logs, run a command in a
  container, run the test suite inside the simulator container.
* **code** — push files and tarballs into the service folder (plain HTTP, no git
  required), list, read and delete files, pull logs or artifacts.
* **edge** — `apps/edge` puts Caddy in front of everything on one published port and
  picks the app by Host header (`api.<domain>`, `sim.<domain>`, `ha.<domain>`,
  `mqtt.<domain>` for MQTT over WebSocket). `GET /rapi/edge` lists the routes, with
  `?probe=1` it asks Caddy for each of them. Inside the compose network nothing
  changes: containers keep using service names and the plain MQTT port.
* **self-description** — this OpenAPI document and `/rapi/docs`.

Every path is confined to the service folder; nothing outside it is read or written.
"""


def _truthy(value) -> bool:
    return str(value).lower() in ("1", "true", "yes", "on")


def app_needs_code(tb_home, manifest: dict | None) -> bool:
    """Is this app a catalogue entry without its code on the host?

    `install.sh` drops every app's `app.json` into the service folder so the list of
    installable apps is complete, which means a folder existing is not proof that the
    code is here: the manifest says which compose file it needs, so look for that.
    """
    compose = str((manifest or {}).get("compose") or "")
    if not compose:
        return False
    return not (Path(tb_home) / compose).exists()


def agent_spec(tb_home, mode: str) -> dict:
    """OpenAPI 3.0 description of the runtime agent API."""

    def o(desc):
        return {"description": desc,
                "content": {"application/json": {"schema": {"type": "object"}}}}

    def e(desc="error"):
        return {"description": desc,
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}

    def q(name, desc, required=False):
        return {"name": name, "in": "query", "required": required, "description": desc,
                "schema": {"type": "string"}}

    def p(name, desc="app name"):
        return {"name": name, "in": "path", "required": True, "description": desc,
                "schema": {"type": "string"}}

    def body(schema, example=None, required=True):
        media = {"schema": schema}
        if example is not None:
            media["example"] = example
        return {"required": required,
                "content": {"application/json": media}}

    def obj(props, required=None, example=None):
        schema = {"type": "object", "properties": props}
        if required:
            schema["required"] = required
        if example is not None:
            schema["example"] = example
        return schema

    deploy_body = obj({"apps": {"type": "array", "items": {"type": "string"}},
                       "build": {"type": "boolean"}},
                      example={"apps": ["simulator", "mqtt", "heatpumpsn"]})
    register_body = obj({"name": {"type": "string"},
                         "kind": {"type": "string",
                                  "enum": ["controller", "service", "core"]},
                         "url": {"type": "string"},
                         "description": {"type": "string"},
                         "scenario": {"type": "string"},
                         "mqtt_prefix": {"type": "string"}},
                        required=["name"],
                        example={"name": "heatpumpsn-remote", "kind": "controller",
                                 "url": "http://192.168.1.20:8080",
                                 "mqtt_prefix": "heatpumpsn/controller"})
    onboard_body = obj({"username": {"type": "string", "description": "default thermobench"},
                        "password": {"type": "string", "description": "default thermobench"},
                        "name": {"type": "string", "description": "display name of the owner"},
                        "language": {"type": "string", "description": "default en"},
                        "lifespan": {"type": "integer", "description": "token days, default 3650"},
                        "wait": {"type": "number", "description": "seconds to wait, default 90"}},
                       example={"username": "thermobench", "password": "thermobench"})
    script_body = obj({"broker": {"type": "string"}, "port": {"type": "integer"},
                       "blueprint": {"type": "boolean",
                                     "description": "false skips the HeatpumpsN download"},
                       "entities": {"type": "boolean",
                                    "description": "false skips the controller entities"},
                       "base_topic": {"type": "string",
                                      "description": "controller topic prefix"}})

    return {
        "openapi": "3.0.3",
        "info": {"title": "ThermoBench runtime agent API", "version": "2.0.0",
                 "description": AGENT_DESCRIPTION},
        "servers": [{"url": "/", "description": f"this agent (mode: {mode})"}],
        "tags": [
            {"name": "apps", "description": "Deployable units: deploy, start/stop, and the "
                                            "registry of apps that run elsewhere"},
            {"name": "stack", "description": "The deployed apps as one stack: status, logs, "
                                             "lifecycle"},
            {"name": "code", "description": "Code transfer and file access"},
            {"name": "homeassistant", "description": "The Home Assistant app: lifecycle, "
                                                     "onboarding, integration scripts, MCP"},
            {"name": "debug", "description": "Tests, commands, screenshots"},
            {"name": "edge", "description": "The single door: one port, one name per app"},
        ],
        "paths": {
            "/rapi/health": {"get": {"tags": ["stack"], "summary": "Agent info",
                                     "responses": {"200": o("mode, service folder, deployed and "
                                                            "available apps")}}},
            "/rapi/versions": {"get": {
                "tags": ["apps"],
                "summary": "App versions: available, installed, what is stale",
                "description": "Every app's `version` from its `app.json`, the version "
                               "the running container was built from (recorded at deploy "
                               "time in `state/apps.json`), whether the two agree, and the "
                               "`stale` list that `POST /rapi/upgrade` works on. The "
                               "runtime's own version is under `runtime`.",
                "responses": {"200": o("runtime version, one entry per app, stale list")}}},
            "/rapi/upgrade": {"post": {"tags": ["apps"],
                                       "summary": "Deploy the apps whose version changed",
                                       "description": "Rebuilds and restarts each app whose "
                                                      "`app.json` version differs from the "
                                                      "installed one (or only the apps "
                                                      "named in the body). Offline mode "
                                                      "refreshes the source and says that "
                                                      "no container was started.",
                                       "requestBody": {"required": False, "content": {
                                           "application/json": {"schema": {
                                               "type": "object",
                                               "properties": {"apps": {
                                                   "type": "array",
                                                   "items": {"type": "string"}}}}}}},
                                       "responses": {"200": o("upgraded, skipped, versions")}}},
            "/rapi/admin": {"get": {
                "tags": ["stack"],
                "summary": "The admin dashboard (HTML)",
                "description": "One self-contained page: runtime and app versions, deployed "
                               "apps with their state, container list, the simulation's "
                               "parameters, and the event and command logs. It polls the "
                               "endpoints it shows, so it never shows a stale version.",
                "responses": {"200": {"description": "HTML page",
                                      "content": {"text/html": {"schema": {"type": "string"}}}}}}},
            "/rapi/edge": {"get": {
                "tags": ["edge"],
                "summary": "The single door: host-based routes",
                "description": "One published port (`TB_PORT`) for the whole stack. On "
                               "plain `localhost` the path decides: `/rapi/*` is this "
                               "runtime API, `/mqtt` the broker's WebSocket, everything "
                               "else the simulator. The named routes (`@` for plain "
                               "names, plus `api.`, `sim.`, `ha.` and `mqtt.` + "
                               "`TB_EDGE_DOMAIN`) select one service each. The list comes "
                               "from `apps/edge/app.json`; the routing itself is the "
                               "Caddyfile next to it. Container-to-container traffic never "
                               "comes through here.",
                "parameters": [q("probe", "1 = ask the edge for every route (Host header) "
                                          "and report the status code")],
                "responses": {"200": o("domain, port, url and one entry per host")}}},
            "/rapi/status": {"get": {"tags": ["stack"],
                                     "summary": "Containers of the deployed apps + simulator "
                                                "status",
                                     "responses": {"200": o("containers and simulator")}}},
            "/rapi/logs": {"get": {"tags": ["stack"], "summary": "Container logs",
                                   "parameters": [q("service", "compose service; empty = all"),
                                                  q("tail", "lines (1..5000, default 200)")],
                                   "responses": {"200": o("log text")}}},
            "/rapi/install": {"post": {"tags": ["stack"],
                                       "summary": "Build the images of the deployed apps",
                                       "description": "`docker compose build` over the deployed "
                                                      "set. Deploying an app builds it already; "
                                                      "this is for rebuilding after a code push.",
                                       "responses": {"200": o("build output"),
                                                     "409": e("nothing deployed")}}},
            "/rapi/up": {"post": {"tags": ["stack"], "summary": "Start the deployed apps",
                                  "responses": {"200": o("compose output")}}},
            "/rapi/down": {"post": {"tags": ["stack"], "summary": "Stop the deployed apps",
                                    "description": "The agent runs in its own compose project, "
                                                   "so it is not affected.",
                                    "responses": {"200": o("stopped services")}}},
            "/rapi/restart": {"post": {"tags": ["stack"],
                                       "summary": "Recreate the deployed apps with current "
                                                  "code/config",
                                       "responses": {"200": o("compose output"),
                                                     "409": e("nothing deployed")}}},
            "/rapi/restart-agent": {"post": {
                "tags": ["dev"],
                "summary": "Restart the agent container itself",
                "description": "Bounces the runtime container so pushed agent code takes "
                               "effect. Answers 202 before the restart; poll "
                               "`/rapi/health` until it responds again. The deployed apps are "
                               "not touched.",
                "responses": {"202": o("restart scheduled"),
                              "503": e("no container to restart")}}},
            "/rapi/refresh": {"post": {"tags": ["apps"],
                                       "summary": "Re-fetch app sources, rebuild, restart",
                                       "description": "Downloads TB_REPO again, overwrites the "
                                                      "sources declared in each deployed app's "
                                                      "`app.json`, rebuilds and restarts. This is "
                                                      "how a host that is not a git clone gets "
                                                      "updates.",
                                       "responses": {"200": o("per-app result")}}},
            "/rapi/apps": {"get": {"tags": ["apps"],
                                   "summary": "Available apps, deployed apps and the registry",
                                   "description": "One entry per `apps/<name>/app.json` in the "
                                                  "service folder, with `deployed`, container "
                                                  "state and description. `external` lists apps "
                                                  "that registered themselves and are still "
                                                  "heartbeating.",
                                   "responses": {"200": o("apps")}}},
            "/rapi/apps/{name}/deploy": {"post": {
                "tags": ["apps"],
                "summary": "Fetch, build and start one app",
                "description": "Copies the app folder and its declared source files from "
                               "TB_REPO when they are missing, builds the images of the "
                               "deployed set and starts the app's compose profile. "
                               "`depends_on` apps are deployed first.",
                "parameters": [p("name"),
                               q("build", "0 = skip the image build"),
                               q("refresh", "1 = overwrite sources that already exist")],
                "responses": {"200": o("per-app result"), "404": e("unknown app")}}},
            "/rapi/apps/{name}/up": {"post": {
                "tags": ["apps"], "summary": "Start a deployed app",
                "parameters": [p("name")],
                "responses": {"200": o("compose output"), "409": e("not deployed")}}},
            "/rapi/apps/{name}/down": {"post": {
                "tags": ["apps"], "summary": "Stop a deployed app (it stays deployed)",
                "parameters": [p("name")],
                "responses": {"200": o("compose output"), "409": e("not deployed")}}},
            "/rapi/apps/register": {"post": {
                "tags": ["apps"],
                "summary": "Register an app that runs elsewhere / send a heartbeat",
                "description": "Call again within `ttl_s` to stay listed. A controller pod on "
                               "another machine uses this so the stack can show it.",
                "requestBody": body(register_body,
                                    {"name": "heatpumpsn-remote", "kind": "controller",
                                     "url": "http://192.168.1.20:8080"}),
                "responses": {"200": o("registered"), "400": e("invalid name")}}},
            "/rapi/apps/{name}/unregister": {"post": {
                "tags": ["apps"], "summary": "Remove an externally registered app",
                "parameters": [p("name")],
                "responses": {"200": o("removed or not present")}}},
            "/rapi/deploy": {"post": {
                "tags": ["apps"],
                "summary": "Deploy a set of apps",
                "description": "Deploys each app (dependencies first). Without a body the "
                               "agent's `TB_APPS` is used - `simulator` after a fresh install.",
                "requestBody": body(deploy_body,
                                    {"apps": ["simulator", "mqtt", "heatpumpsn"]}, required=False),
                "responses": {"200": o("per-app result"), "404": e("unknown app")}}},
            "/rapi/exec": {"post": {
                "tags": ["debug"], "summary": "Run a shell command in a container",
                "requestBody": body(obj({"service": {"type": "string",
                                                     "description": "default simulator"},
                                         "cmd": {"type": "string"}}, required=["cmd"])),
                "responses": {"200": o("returncode, stdout, stderr")}}},
            "/rapi/test": {"post": {
                "tags": ["debug"],
                "summary": "Run the pytest suite (inside the simulator app)",
                "parameters": [q("args", "extra pytest arguments, default '-q'")],
                "responses": {"200": o("test output"),
                              "503": e("the simulator app is not deployed")}}},
            "/rapi/screenshot": {"get": {
                "tags": ["debug"], "summary": "Dashboard screenshot (screenshot app)",
                "parameters": [q("url", "page to capture"), q("full", "1 = full page")],
                "responses": {"200": {"description": "PNG",
                                      "content": {"image/png": {"schema": {
                                          "type": "string", "format": "binary"}}}},
                              "503": e("the screenshot app is not deployed")}}},
            "/rapi/files": {"get": {"tags": ["code"],
                                    "summary": "List a folder in the service folder",
                                    "parameters": [q("path", "relative folder path")],
                                    "responses": {"200": o("entries"), "404": e("not found")}}},
            "/rapi/file": {"get": {"tags": ["code"], "summary": "Read or download one file",
                                   "parameters": [q("path", "relative file path"),
                                                  q("download", "1 = attachment")],
                                   "responses": {"200": {"description": "file content"}}},
                           "delete": {"tags": ["code"], "summary": "Delete one file",
                                      "description": "Cleanup counterpart of /rapi/upload "
                                                     "(the smoke script uses it). Files only; "
                                                     "confined to the service folder.",
                                      "parameters": [q("path", "relative file path", True)],
                                      "responses": {"200": o("removed"),
                                                    "403": e("path outside the service folder"),
                                                    "404": e("not a file")}}},
            "/rapi/upload": {"post": {
                "tags": ["code"], "summary": "Write one file (raw body)",
                "parameters": [q("path", "relative target path", True)],
                "requestBody": {"required": True, "content": {"application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}}}},
                "responses": {"200": o("bytes written")}}},
            "/rapi/upload-tar": {"post": {
                "tags": ["code"],
                "summary": "Extract a tar/tar.gz into the service folder",
                "description": "The git-free code push: `tar cz . | curl --data-binary @- "
                               "`. With `mirror`, the listed directories are made to match "
                               "the archive exactly (files deleted on the dev side are "
                               "deleted here too); everything else is left untouched.",
                "parameters": [q("mirror", "comma-separated directories to mirror, "
                                          "e.g. tests,docs,apps")],
                "requestBody": {"required": True, "content": {"application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}}}},
                "responses": {"200": o("files written and removed")}}},
            "/rapi/ha": {"get": {
                "tags": ["homeassistant"],
                "summary": "Home Assistant app status",
                "description": "Reachability, onboarding state, stored user, token present, "
                               "Home Assistant version and the available scripts. "
                               "`?reveal=1` also returns the token.",
                "parameters": [q("reveal", "1 = include the long-lived token")],
                "responses": {"200": o("app status")}}},
            "/rapi/ha/start": {"post": {
                "tags": ["homeassistant"],
                "summary": "Deploy and start the Home Assistant app",
                "description": "Deploys `mqtt` and `homeassistant` if they are not deployed "
                               "yet, waits until Home Assistant answers, then wires it: owner "
                               "user and token, MQTT integration with discovery, the simulator "
                               "entities and the HeatpumpsN controller entities. Every step is "
                               "idempotent and reported under `steps`.",
                "requestBody": body(script_body, {}, required=False),
                "responses": {"200": o("compose output, wiring steps + status"),
                              "400": e("compose unavailable")}}},
            "/rapi/ha/onboard": {"post": {
                "tags": ["homeassistant"],
                "summary": "Create the owner user and a long-lived token",
                "description": "Runs Home Assistant's own onboarding, then the login flow and "
                               "`/api/auth/long_lived_access_token`. On an instance that is "
                               "already onboarded it logs in with the given (or previously "
                               "stored) credentials instead. The token is stored in "
                               "`state/homeassistant.json` and returned once.",
                "requestBody": body(onboard_body,
                                    {"username": "thermobench", "password": "thermobench"},
                                    required=False),
                "responses": {"200": o("url, username, token, version"),
                              "400": e("HA unreachable or onboarding refused")}}},
            "/rapi/ha/token": {"post": {
                "tags": ["homeassistant"],
                "summary": "Adopt an existing long-lived token",
                "description": "When you onboarded Home Assistant by hand in the browser, "
                               "create a token under Profile -> Security and post it here. "
                               "It is verified against `/api/config` before it is stored.",
                "requestBody": body(obj({"token": {"type": "string"}}, required=["token"])),
                "responses": {"200": o("stored"), "400": e("rejected")}}},
            "/rapi/ha/scripts": {"get": {
                "tags": ["homeassistant"], "summary": "Integration scripts",
                "responses": {"200": o("name + description per script")}}},
            "/rapi/ha/mcp": {"get": {
                "tags": ["homeassistant"],
                "summary": "MCP connection info for clients",
                "description": "Home Assistant's Model Context Protocol server: whether the "
                               "integration is installed, the streamable-HTTP endpoint "
                               "(`/api/mcp`), the SSE fallback, the protocol version and the "
                               "token to send as `Authorization: Bearer`. `?reveal=0` omits "
                               "the token. Install it with POST /rapi/ha/scripts/mcp.",
                "parameters": [q("reveal", "0 = hide the token (default 1)")],
                "responses": {"200": o("endpoint, transport, token, entry state")}}},
            "/rapi/ha/scripts/{name}": {"post": {
                "tags": ["homeassistant"],
                "summary": "Run an integration script",
                "description": "`wire` does the whole chain idempotently (onboarding, MQTT, "
                               "simulator entities, HeatpumpsN entities and blueprint) and is "
                               "what `start` runs, `mqtt` adds the MQTT integration (broker, "
                               "discovery), `bridge` republishes the simulator entities, "
                               "`heatpumpsn` installs the HeatpumpsN blueprint and controller "
                               "entities, `onboard` is the same as POST /rapi/ha/onboard. The "
                               "body is passed to the script as parameters.",
                "parameters": [p("name")],
                "requestBody": body(script_body, {"broker": "mosquitto", "port": 1883},
                                    required=False),
                "responses": {"200": o("script result"),
                              "400": e("failed or unknown script")}}},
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

def create_app(tb_home=None, mode=None, sim_url=None, shot_url=None, apps=None) -> Flask:
    app = Flask("thermobench-runtime")
    app.config["TB_HOME"] = Path(tb_home or os.environ.get("TB_HOME") or DEFAULT_TB_HOME).resolve()
    app.config["MODE"] = mode or _detect_mode()
    # the one published port of the stack: it belongs to the edge app, and it is
    # the only address a client needs (dashboard, /rapi/* API, /mqtt, and the
    # named routes ha./sim./api. + TB_EDGE_DOMAIN)
    app.config["TB_PORT"] = os.environ.get("TB_PORT", "8090")
    app.config["SIM_URL"] = (sim_url or os.environ.get("SIM_URL")
                             or f"http://localhost:{app.config['TB_PORT']}")
    app.config["SHOT_URL"] = shot_url if shot_url is not None else os.environ.get("SHOT_URL", "")
    app.config["EDGE_DOMAIN"] = (os.environ.get("TB_EDGE_DOMAIN") or "localhost").strip(".")
    app.config["REPO"] = os.environ.get("TB_REPO", "")
    app.config["BRANCH"] = os.environ.get("TB_BRANCH", "main")
    app.config["DEFAULT_APPS"] = ([str(a) for a in apps] if apps is not None
                                  else [a for a in os.environ.get("TB_APPS", "").split() if a]) \
        or list(DEFAULT_APPS)
    app.config["TB_SCENARIO"] = os.environ.get("TB_SCENARIO", "scenarios/demo_house.yaml")
    # inside the stack the app is reached by service name; stand-alone hosts use the
    # published port instead
    app.config["HA_URL"] = (os.environ.get("HA_URL")
                            or ("http://homeassistant:8123" if app.config["MODE"] == "docker"
                                else "http://localhost:8123"))
    app.config["MAX_TEXT_BYTES"] = 2 * 1024 * 1024
    # container name of this agent, used by POST /rapi/restart-agent
    app.config["AGENT_CONTAINER"] = os.environ.get("TB_AGENT_CONTAINER",
                                                   "thermobench-runtime")

    TB_HOME: Path = app.config["TB_HOME"]
    APP_DIRS = (TB_HOME / "apps", TB_HOME / "apps.d")
    STATE_PATH = TB_HOME / "state" / "apps.json"
    EXTERNAL_PATH = TB_HOME / "state" / "apps-external.json"
    SOURCE_CACHE = TB_HOME / ".cache" / "src"

    # ---- helpers -------------------------------------------------------------
    def err(exc, code=400):
        return jsonify({"ok": False, "error": str(exc)}), code

    def safe_path(rel: str) -> Path:
        rel = (rel or "").strip().lstrip("/")
        p = (TB_HOME / rel).resolve()
        if p != TB_HOME and TB_HOME not in p.parents:
            raise ValueError(f"path escapes the service folder: {rel!r}")
        return p

    def run(cmd, timeout=300, cwd=None):
        """Run a command inside the service folder and wrap its result.

        The wrapper always has returncode/stdout/stderr/text, so callers do not
        care whether the command actually ran or was refused before starting.
        """
        r = subprocess.run(cmd, cwd=cwd or TB_HOME, capture_output=True,
                           text=True, timeout=timeout)
        return _Result(r.returncode, r.stdout or "", r.stderr or "")

    class _Result:
        def __init__(self, returncode: int, stdout: str = "", stderr: str = ""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

        @property
        def text(self) -> str:
            return ((self.stdout or "") + (self.stderr or ""))[-8000:]

    # ---- app metadata --------------------------------------------------------
    def app_dir(name: str) -> Path | None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name or ""):
            return None
        for base in APP_DIRS:
            cand = base / name
            if cand.is_dir():
                return cand
        return None

    def manifest(name: str) -> dict | None:
        d = app_dir(name)
        if d is None:
            return None
        meta: dict = {}
        try:
            meta.update(json.loads((d / "app.json").read_text()))
        except (OSError, ValueError):
            pass
        meta["name"] = name
        meta.setdefault("kind", "service")
        meta.setdefault("profile", name)
        meta.setdefault("services", [name])
        meta.setdefault("files", [])
        meta.setdefault("depends_on", [])
        if "compose" not in meta:
            frag = d / "docker-compose.yml"
            meta["compose"] = str(frag.relative_to(TB_HOME)) if frag.exists() else ""
        meta["directory"] = str(d.relative_to(TB_HOME))
        return meta

    def available_apps() -> dict:
        found = {}
        for base in APP_DIRS:
            if not base.is_dir():
                continue
            for child in sorted(base.iterdir()):
                if child.is_dir() and child.name not in found:
                    found[child.name] = manifest(child.name)
        return {k: v for k, v in found.items() if v}

    def load_deployed() -> list:
        try:
            data = json.loads(STATE_PATH.read_text())
            names = data.get("deployed", []) if isinstance(data, dict) else data
            return [str(a) for a in names if str(a) in available_apps()]
        except (OSError, ValueError, AttributeError):
            return []

    def load_versions() -> dict:
        try:
            data = json.loads(STATE_PATH.read_text())
        except (OSError, ValueError):
            return {}
        versions = data.get("versions") if isinstance(data, dict) else None
        return {str(k): str(v) for k, v in (versions or {}).items()}

    def save_deployed(names: list, versions: dict | None = None) -> None:
        """Persist the deployed set, plus the app versions it was built from."""
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else {}
        if not isinstance(data, dict):
            data = {}
        merged = {**load_versions(), **(versions or {})}
        data["deployed"] = list(dict.fromkeys(names))
        if merged:
            data["versions"] = merged
        STATE_PATH.write_text(json.dumps(data, indent=2, sort_keys=True))

    def deployed_apps() -> list:
        return load_deployed()

    def app_services(name: str) -> list:
        return [str(s) for s in (manifest(name) or {}).get("services") or [name]]

    # ---- compose -------------------------------------------------------------
    def compose_args(project_dir: str) -> list | None:
        """`-f`/`--profile` for the deployed apps, core app first. None = nothing."""
        names = deployed_apps()
        if not names:
            return None
        files, profiles = [], []
        ordered = sorted(names, key=lambda n: 0 if (manifest(n) or {}).get("kind") == "core" else 1)
        for name in ordered:
            rel = str((manifest(name) or {}).get("compose") or "")
            if rel and (TB_HOME / rel).exists():
                files += ["-f", str(TB_HOME / rel)]
            profiles += ["--profile", str((manifest(name) or {}).get("profile") or name)]
        if not files:
            return None
        return [*files, "--project-directory", project_dir, *profiles]

    def project_name() -> str:
        """Compose project of the app stack, e.g. `thermobench`.

        The compose file may interpolate it (`name: ${TB_STACK_PROJECT:-thermobench}`),
        so the pattern is resolved with this container's environment.
        """
        rel = str((manifest("simulator") or {}).get("compose") or "docker-compose.yml")
        try:
            text = (TB_HOME / rel).read_text()
        except OSError:
            return ""
        m = re.search(r"^name:\s*(\S+)\s*$", text, re.MULTILINE)
        return _interpolate(m.group(1)) if m else ""

    def _interpolate(value: str) -> str:
        """Resolve `${VAR:-default}` / `${VAR}` in a compose value."""
        def repl(match):
            var, _, default = match.group(1).partition(":-")
            return os.environ.get(var, default)
        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*(?::-?[^}]*)?)\}", repl, value)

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

    def dc(*args, timeout=300):
        project_dir = host_project_dir()
        if project_dir is None:
            return _Result(1, "", "cannot determine the host path of the service "
                                  "folder; run docker compose on the host instead")
        cargs = compose_args(project_dir)
        if cargs is None:
            return _Result(1, "", "no app is deployed yet; POST /rapi/deploy first")
        return run(["docker", "compose", *cargs, *args], timeout=timeout)

    def stack_services() -> list:
        r = dc("config", "--services", timeout=60)
        return [s for s in (r.stdout or "").split() if s]

    def app_network() -> str:
        """Name of the app stack's default network (`<project>_default`)."""
        return f"{project_name() or 'thermobench'}_default"

    def ensure_agent_network() -> dict:
        """Attach this container to the app stack network.

        The agent is its own compose project, so `simulator`/`screenshot` are not
        resolvable from here until it joins their network. Idempotent; called
        whenever the app stack comes up.
        """
        if app.config["MODE"] != "docker":
            return {"ok": False, "note": "offline mode"}
        net = app_network()
        self_name = app.config["AGENT_CONTAINER"]
        r = run(["docker", "network", "inspect", net, "--format",
                 "{{json .Containers}}"], timeout=30)
        if r.returncode != 0:
            return {"ok": False, "network": net,
                    "note": "the app stack network does not exist yet"}
        try:
            peers = json.loads(r.stdout or "{}") or {}
        except ValueError:
            peers = {}
        for info in peers.values():
            if (info or {}).get("Name") == self_name:
                return {"ok": True, "network": net, "note": "already attached"}
        r = run(["docker", "network", "connect", net, self_name], timeout=60)
        return {"ok": r.returncode == 0, "network": net, "output": r.text[-800:]}

    def prune_dirs(arrived: set, mirror: str) -> list:
        """Delete files of the listed directories that the pushed archive lacks.

        A code push only adds and overwrites files, so a file deleted on the dev
        side would keep running here (an old test module, an old module). `mirror`
        names the directories that must match the archive exactly, e.g.
        `mirror=tests,docs`. Everything outside them is left alone, so volumes,
        state and hand-placed files survive.
        """
        removed = []
        for raw_dir in (mirror or "").split(","):
            name = raw_dir.strip().strip("/")
            if not name or ".." in Path(name).parts:
                continue
            try:
                base = safe_path(name)
            except ValueError:
                continue
            if not base.is_dir() or base == TB_HOME:
                continue
            for path in sorted(base.rglob("*"), key=lambda x: len(x.parts), reverse=True):
                if "__pycache__" in path.parts:
                    continue          # byte code caches are not part of the archive
                rel = str(path.relative_to(TB_HOME))
                if path.is_dir():
                    if not any(path.iterdir()):
                        path.rmdir()
                    continue
                if rel not in arrived:
                    try:
                        path.unlink()
                        removed.append(rel)
                    except OSError:
                        pass
        return removed

    def fix_tree_perms() -> None:
        """Make the service folder readable/manageable by the host user.

        Uploaded files are written by the container user; without this the folder
        can end up 0600 and a later build or a host-side `git pull` cannot read it.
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

    # ---- app sources ---------------------------------------------------------
    def tarball_url() -> str:
        repo = (app.config["REPO"] or "").rstrip("/")
        if not repo:
            return ""
        if repo.endswith(".git"):
            repo = repo[:-4]
        return f"{repo}/archive/refs/heads/{app.config['BRANCH']}.tar.gz"

    def fetch_source(refresh: bool = False) -> tuple:
        """Download TB_REPO once and extract it; returns (root, note)."""
        url = tarball_url()
        root = SOURCE_CACHE / f"{app.config['BRANCH']}"
        if root.is_dir() and not refresh:
            return root, "cached"
        if not url:
            return None, "no TB_REPO configured"
        SOURCE_CACHE.mkdir(parents=True, exist_ok=True)
        tmp = SOURCE_CACHE / f".{app.config['BRANCH']}.tar.gz"
        try:
            with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as fh:
                shutil.copyfileobj(r, fh)
            staging = SOURCE_CACHE / f".{app.config['BRANCH']}.new"
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True)
            with tarfile.open(tmp, "r:*") as tf:
                tf.extractall(staging)
            inner = next((p for p in staging.iterdir() if p.is_dir()), None)
            if inner is None:
                return None, f"empty archive from {url}"
            shutil.rmtree(root, ignore_errors=True)
            inner.rename(root)
            shutil.rmtree(staging, ignore_errors=True)
            tmp.unlink(missing_ok=True)
            fix_tree_perms()
            return root, f"fetched {url}"
        except Exception as e:                        # noqa: BLE001 - reported to the client
            return None, f"cannot fetch {url}: {e}"

    def copy_source(src: Path, dest: Path, refresh: bool) -> bool:
        """Copy a file/folder from the downloaded source into the service folder."""
        if dest.exists() and not refresh:
            return False
        if src.is_dir():
            shutil.copytree(src, dest, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        return True

    def ensure_app_source(name: str, refresh: bool = False) -> dict:
        """Make apps/<name> and the files its manifest declares exist locally.

        The installer drops every app's `app.json` into the service folder so the
        catalogue is complete, but that is a manifest without code: an app whose
        declared compose file is not here yet still has to be fetched.
        """
        notes = []
        made = []
        declared = manifest(name) or {}
        needs_code = app_needs_code(TB_HOME, declared)
        # a catalogue entry is a folder with only app.json in it, so an existing
        # folder is not proof that the code is here: merge instead of skipping
        merge = refresh or needs_code
        if app_dir(name) is None or merge:
            root, note = fetch_source(refresh=refresh)
            notes.append(note)
            if root is None:
                return {"ok": False, "error": note}
            cand = root / "apps" / name
            if not cand.is_dir():
                return {"ok": False, "error": f"app '{name}' is not in {app.config['REPO']}"}
            if copy_source(cand, TB_HOME / "apps" / name, merge):
                made.append(f"apps/{name}")
        meta = manifest(name)
        if meta is None:
            return {"ok": False, "error": f"app '{name}' has no app.json"}
        wanted = [str(f) for f in meta.get("files") or []]
        if wanted:
            root, note = fetch_source(refresh=refresh)
            if not notes:
                notes.append(note)
            if root is not None:
                for rel in wanted:
                    src = root / rel
                    if not src.exists():
                        continue
                    if copy_source(src, TB_HOME / rel, merge):
                        made.append(rel)
        fix_tree_perms()
        return {"ok": True, "app": name, "copied": made,
                "source": notes[-1] if notes else "local"}

    # ---- deployment ----------------------------------------------------------
    def deploy_app(name: str, build: bool = True, refresh: bool = False,
                   _seen: set | None = None) -> dict:
        seen = _seen if _seen is not None else set()
        if name in seen:
            return {"app": name, "ok": True, "note": "already handled"}
        seen.add(name)
        meta = manifest(name)
        if meta is None:
            src = ensure_app_source(name, refresh=refresh)
            if not src.get("ok"):
                return {"app": name, "ok": False, "error": src.get("error", "unknown app")}
            meta = manifest(name) or {"name": name, "services": [name]}
        dep_results = [deploy_app(dep, build=build, refresh=refresh, _seen=seen)
                       for dep in meta.get("depends_on") or []]
        source = ensure_app_source(name, refresh=refresh)
        if not source.get("ok"):
            return {"app": name, "ok": False, "error": source.get("error"),
                    "dependencies": dep_results}
        names = deployed_apps()
        if name not in names:
            names.append(name)
            save_deployed(names)
        result = {"app": name, "ok": True, "kind": meta.get("kind"),
                  "services": app_services(name), "copied": source.get("copied", []),
                  "source": source.get("source"), "dependencies": dep_results}
        if app.config["MODE"] != "docker":
            result["note"] = "offline mode: source copied, no container started"
            return result
        if build:
            r = dc("build", timeout=1800)
            result["build"] = {"ok": r.returncode == 0, "output": r.text}
        profile = str(meta.get("profile") or name)
        r = dc("--profile", profile, "up", "-d", *app_services(name), timeout=900)
        result["up"] = {"ok": r.returncode == 0, "output": r.text}
        result["network"] = ensure_agent_network()
        if r.returncode == 0:
            # remember which version this container was built from: /rapi/versions
            # compares it with the version in app.json and calls the difference stale
            result["version"] = str(meta.get("version") or "")
            save_deployed(deployed_apps(), {name: result["version"]})
        result["ok"] = bool(result.get("up", {}).get("ok")) and \
            bool(result.get("build", {"ok": True}).get("ok", True))
        return result

    # ---- external apps (registry) -------------------------------------------
    def load_registry() -> dict:
        try:
            data = json.loads(EXTERNAL_PATH.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_registry(data: dict) -> None:
        EXTERNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
        EXTERNAL_PATH.write_text(json.dumps(data, indent=2, sort_keys=True))

    def container_states() -> dict:
        """service name -> {state, status, name, image} from docker compose ps."""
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

    def app_entry(name: str, states: dict) -> dict:
        meta = manifest(name) or {"name": name, "services": [name], "kind": "unknown"}
        services = app_services(name)
        info = next((states[s] for s in services if s in states), {})
        return {"name": name, "kind": meta.get("kind"),
                "version": str(meta.get("version") or ""),
                "installed": load_versions().get(name) or None,
                "description": meta.get("description", ""),
                "deployed": name in deployed_apps(),
                "profile": meta.get("profile", name),
                "services": services,
                "compose": meta.get("compose", ""),
                "ports": meta.get("ports") or {},
                "hosts": meta.get("hosts") or {},
                "state": info.get("state", ""),
                "status": info.get("status", "") or ("offline" if app.config["MODE"] != "docker"
                                                     else "stopped")}

    def version_report() -> dict:
        """Available version vs the one each app was last deployed with."""
        states = container_states()
        recorded = load_versions()
        deployed = deployed_apps()
        names = sorted(set(available_apps()) | set(deployed))
        apps_out = []
        for name in names:
            meta = manifest(name) or {}
            available = str(meta.get("version") or "")
            installed = str(recorded.get(name) or "")
            is_deployed = name in deployed
            entry = {"name": name, "kind": meta.get("kind"), "version": available,
                     "installed": installed or None, "deployed": is_deployed,
                     "state": (container_states_entry(states, name) or {}).get("state", "")}
            if is_deployed:
                entry["up_to_date"] = bool(installed) and installed == available
            else:
                entry["up_to_date"] = None
            apps_out.append(entry)
        stale = [a["name"] for a in apps_out if a["up_to_date"] is False]
        return {"ok": True, "runtime": {"version": AGENT_VERSION,
                                        "mode": app.config["MODE"],
                                        "branch": app.config["BRANCH"],
                                        "repo": app.config["REPO"]},
                "apps": apps_out, "stale": stale}

    def container_states_entry(states: dict, name: str) -> dict:
        for service in app_services(name):
            if service in states:
                return states[service]
        return {}

    def external_apps(prune: bool = True) -> list:
        now = time.time()
        registry = load_registry()
        fresh, out = {}, []
        for name, entry in registry.items():
            last = float(entry.get("last_seen", 0) or 0)
            age = now - last
            if age > HEARTBEAT_TTL_S:
                continue
            item = dict(entry)
            item.update({"name": name, "age_s": round(age, 1), "alive": True,
                         "where": "external"})
            fresh[name] = entry
            out.append(item)
        if prune and len(fresh) != len(registry):
            save_registry(fresh)
        return sorted(out, key=lambda e: e["name"])

    # ---- simulator probing ---------------------------------------------------
    def sim_probe(path="/api/status", timeout=3):
        try:
            with urllib.request.urlopen(app.config["SIM_URL"] + path, timeout=timeout) as r:
                return json.load(r)
        except Exception as e:
            return {"error": str(e)}

    def reachable_url(url: str) -> str:
        """Rewrite a tunnel URL into one the containers can reach.

        Clients hand in `http://localhost:<TB_PORT>/...` (the tunnel), but the screenshot
        container reaches the simulator as `http://simulator:8080/...`. Path and query
        are preserved; anything else is passed through untouched.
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

    # ---- the single door (edge app) ---------------------------------------------
    def edge_url_for(sub: str) -> str:
        """Public URL of one edge route, e.g. http://api.localhost:8090."""
        domain = app.config["EDGE_DOMAIN"]
        port = str(app.config["TB_PORT"])
        host = domain if sub in ("", "@") else f"{sub}.{domain}"
        return f"http://{host}:{port}" if port not in ("", "80") else f"http://{host}"

    def edge_probe(host: str, path: str = "/") -> dict:
        """Ask the edge for one route the way a client would: with a Host header.

        The edge is reached by container name, so this works without DNS and
        without exposing the port to this container.
        """
        if app.config["MODE"] != "docker":
            return {"error": "offline mode: no containers to probe"}
        name = f"{project_name() or 'thermobench'}-edge"
        req = urllib.request.Request(f"http://{name}:80{path or '/'}",
                                     headers={"Host": host})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return {"code": r.status}
        except urllib.error.HTTPError as e:
            return {"code": e.code}
        except Exception as e:
            return {"error": str(e)}

    def edge_routes(probe: bool = False) -> dict:
        meta = manifest("edge") or {}
        deployed = "edge" in deployed_apps()
        running = False
        if deployed and app.config["MODE"] == "docker":
            state = (container_states().get("edge") or {}).get("state", "")
            running = state == "running"
        routes = []
        for sub, spec in sorted((meta.get("hosts") or {}).items()):
            spec = spec if isinstance(spec, dict) else {"what": str(spec)}
            route = {"name": sub, "host": (app.config["EDGE_DOMAIN"] if sub in ("", "@")
                                          else f"{sub}.{app.config['EDGE_DOMAIN']}"),
                     "url": edge_url_for(sub), "what": spec.get("what", ""),
                     "probe": spec.get("probe")}
            if probe and running and route["probe"]:
                route["status"] = edge_probe(route["host"], str(route["probe"]))
            routes.append(route)
        return {"ok": True, "deployed": deployed, "running": running,
                "domain": app.config["EDGE_DOMAIN"], "port": str(app.config["TB_PORT"]),
                "url": edge_url_for(""), "hosts": routes}

    # ---- agent info ------------------------------------------------------------
    @app.get("/rapi/health")
    def health():
        return jsonify({"ok": True, "agent": "thermobench-runtime",
                        "version": AGENT_VERSION,
                        "mode": app.config["MODE"], "tb_home": str(TB_HOME),
                        "host_dir": host_project_dir(), "apps": deployed_apps(),
                        "default_apps": app.config["DEFAULT_APPS"],
                        "available": sorted(available_apps()),
                        "repo": app.config["REPO"], "branch": app.config["BRANCH"],
                        "time": time.time()})

    @app.get("/rapi/versions")
    def versions():
        """Which version each app is, which one is installed, and what is stale."""
        return jsonify(version_report())

    @app.post("/rapi/upgrade")
    def upgrade():
        """Deploy the apps whose app.json version differs from the installed one.

        Works in offline mode too: the source is refreshed and the answer says that
        no container was started, exactly like `POST /rapi/apps/<name>/deploy`.
        """
        body = request.get_json(silent=True) or {}
        wanted = body.get("apps") or version_report()["stale"]
        if isinstance(wanted, str):
            wanted = wanted.split()
        wanted = [str(a) for a in wanted]
        report = version_report()
        known = {a["name"] for a in report["apps"]}
        unknown = [a for a in wanted if a not in known]
        results, skipped = [], []
        for name in wanted:
            if name in unknown:
                skipped.append({"app": name, "reason": "unknown app"})
                continue
            # a build and a restart: the image has to be rebuilt for a new version
            # to be what the container actually runs
            results.append(deploy_app(name, build=True))
        ok = all(bool(r.get("ok", True)) for r in results)
        return jsonify({"ok": ok, "upgraded": [r.get("app") for r in results],
                        "skipped": skipped, "results": results,
                        "versions": version_report()})

    @app.get("/rapi/admin")
    def admin():
        """The admin dashboard: versions, deployed apps, containers, the simulation."""
        page = ADMIN_HTML
        if page is None:
            return err("admin.html is missing next to agent.py; push runtime/ again",
                       500)
        resp = app.response_class(page, mimetype="text/html")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/rapi/edge")
    def edge():
        """The single door: host-based routes, optionally probed live."""
        return jsonify(edge_routes(probe=request.args.get("probe") == "1"))

    # ---- stack -----------------------------------------------------------------
    @app.get("/rapi/status")
    def status():
        if app.config["MODE"] != "docker":
            stack = {"ok": False, "containers": [],
                     "error": "docker is not reachable; the agent runs in offline mode"}
        else:
            states = container_states()
            stack = {"ok": bool(states) or not deployed_apps(),
                     "containers": [{"service": s, **v} for s, v in sorted(states.items())]}
        return jsonify({"ok": True, "mode": app.config["MODE"], "apps": deployed_apps(),
                        "tb_home": str(TB_HOME),
                        "host_dir": app.config.get("HOST_PROJECT_DIR") or "",
                        "stack": stack, "simulator": sim_probe()})

    @app.get("/rapi/logs")
    def logs():
        service = request.args.get("service", "")
        tail = request.args.get("tail", "200")
        try:
            tail_n = max(1, min(int(tail), 5000))
        except ValueError:
            return err("tail must be an integer")
        if app.config["MODE"] != "docker":
            return err("logs need docker; the agent runs in offline mode", 503)
        args = ["logs", "--tail", str(tail_n)]
        if service:
            args.append(service)
        r = dc(*args, timeout=60)
        return jsonify({"ok": r.returncode == 0, "service": service or "all",
                        "logs": (r.stdout or "") + (r.stderr or "")})

    @app.post("/rapi/install")
    def install():
        """Build the images of the deployed apps (`docker compose build`)."""
        if app.config["MODE"] != "docker":
            return err("builds need docker; the agent runs in offline mode", 503)
        if not deployed_apps():
            return err("no app is deployed yet; POST /rapi/deploy first", 409)
        # Builds are client-side: the build contexts must be paths *this* container
        # can see, so the project directory is TB_HOME here. The host path is only
        # needed for `up`/`restart`, where the daemon resolves bind mounts.
        cargs = compose_args(str(TB_HOME)) or []
        r = run(["docker", "compose", *cargs, "build"], timeout=1800)
        return jsonify({"ok": r.returncode == 0, "apps": deployed_apps(),
                        "output": ("".join([r.stdout or "", r.stderr or ""]))[-8000:]})

    @app.post("/rapi/up")
    def up():
        if app.config["MODE"] != "docker":
            return err("the stack needs docker; the agent runs in offline mode", 503)
        names = stack_services()
        r = dc("up", "-d", *names) if names else dc("up", "-d")
        return jsonify({"ok": r.returncode == 0, "apps": deployed_apps(),
                        "services": names, "output": r.text,
                        "network": ensure_agent_network()})

    @app.post("/rapi/down")
    def down():
        """Stop the apps.

        The agent is a separate compose project, so it stays up — and so does the
        edge, which publishes the only host port: stopping it would take away the
        very API that could start the stack again.
        """
        if app.config["MODE"] != "docker":
            return err("the stack needs docker; the agent runs in offline mode", 503)
        names = [n for n in stack_services() if n != EDGE_APP]
        r = dc("stop", *names) if names else dc("stop")
        return jsonify({"ok": r.returncode == 0, "services": names,
                        "kept_running": [EDGE_APP], "output": r.text})

    @app.post("/rapi/restart")
    def restart():
        if app.config["MODE"] != "docker":
            return err("the stack needs docker; the agent runs in offline mode", 503)
        names = stack_services()
        if not names:
            return err("no app is deployed yet; POST /rapi/deploy first", 409)
        r = dc("up", "-d", "--force-recreate", "--no-deps", *names)
        return jsonify({"ok": r.returncode == 0, "services": names, "output": r.text,
                        "network": ensure_agent_network()})

    @app.post("/rapi/restart-agent")
    def restart_agent():
        """Restart this container, so pushed agent code takes effect.

        The restart kills the process answering the call, so the response is sent
        first and the container is bounced a moment later. Reconnect through
        /rapi/health once it is back.
        """
        if app.config["MODE"] != "docker":
            return err("the agent is not running in a container; restart it yourself", 503)
        name = app.config["AGENT_CONTAINER"]
        r = run(["docker", "inspect", "-f", "{{.State.Status}}", name], timeout=30)
        if r.returncode != 0:
            return err(f"cannot find the agent container {name!r}; restart it from the "
                       f"host instead: {r.text}", 503)

        def _bounce():
            time.sleep(1.0)
            run(["docker", "restart", name], timeout=180)

        threading.Thread(target=_bounce, daemon=True).start()
        return jsonify({"ok": True, "restarting": name,
                        "hint": "poll /rapi/health until it answers again"}), 202

    @app.post("/rapi/refresh")
    def refresh():
        """Re-fetch the sources of the deployed apps, rebuild, restart."""
        if not deployed_apps():
            return err("no app is deployed yet; POST /rapi/deploy first", 409)
        results = [ensure_app_source(name, refresh=True) for name in deployed_apps()]
        if app.config["MODE"] != "docker":
            return jsonify({"ok": True, "mode": "offline", "apps": results})
        cargs = compose_args(str(TB_HOME)) or []
        built = run(["docker", "compose", *cargs, "build"], timeout=1800)
        names = stack_services()
        up_result = (dc("up", "-d", "--force-recreate", "--no-deps", *names) if names
                     else dc("up", "-d"))
        return jsonify({"ok": built.returncode == 0 and up_result.returncode == 0,
                        "apps": results,
                        "build": (built.stdout + built.stderr)[-4000:],
                        "restart": up_result.text[-4000:],
                        "network": ensure_agent_network()})

    # ---- apps ------------------------------------------------------------------
    @app.get("/rapi/apps")
    def apps_list():
        states = container_states()
        names = sorted(set(available_apps()) | set(deployed_apps()))
        return jsonify({"ok": True, "mode": app.config["MODE"],
                        "default": app.config["DEFAULT_APPS"],
                        "deployed": deployed_apps(),
                        "ttl_s": HEARTBEAT_TTL_S,
                        "apps": [app_entry(n, states) for n in names],
                        "external": external_apps()})

    @app.post("/rapi/apps/<name>/deploy")
    def apps_deploy(name):
        build = _truthy(request.args.get("build", "1"))
        refresh = _truthy(request.args.get("refresh", ""))
        if app_dir(name) is None:
            probe = ensure_app_source(name)
            if not probe.get("ok"):
                return err(f"unknown app '{name}' (known: {sorted(available_apps())})", 404)
        result = deploy_app(name, build=build, refresh=refresh)
        return jsonify({"ok": bool(result.get("ok", True)), **result})

    @app.post("/rapi/apps/<name>/up")
    def apps_up(name):
        meta = manifest(name)
        if meta is None:
            return err(f"unknown app '{name}'", 404)
        if name not in deployed_apps():
            return err(f"app '{name}' is not deployed; POST /rapi/apps/{name}/deploy", 409)
        if app.config["MODE"] != "docker":
            return err("apps need docker; the agent runs in offline mode", 503)
        r = dc("--profile", str(meta.get("profile") or name), "up", "-d",
               *app_services(name), timeout=900)
        return jsonify({"ok": r.returncode == 0, "app": name, "output": r.text,
                        "network": ensure_agent_network()})

    @app.post("/rapi/apps/<name>/down")
    def apps_down(name):
        if manifest(name) is None:
            return err(f"unknown app '{name}'", 404)
        if name not in deployed_apps():
            return err(f"app '{name}' is not deployed", 409)
        if name == EDGE_APP:
            return err("the edge publishes the only host port; stopping it would cut "
                       "off this API. Reload it instead: POST /rapi/edge/reload", 409)
        if app.config["MODE"] != "docker":
            return err("apps need docker; the agent runs in offline mode", 503)
        r = dc("stop", *app_services(name), timeout=300)
        return jsonify({"ok": r.returncode == 0, "app": name, "output": r.text})

    @app.post("/rapi/apps/register")
    def apps_register():
        """Register an app running elsewhere (heartbeat)."""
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
        entry.setdefault("kind", "controller")
        registry[name] = entry
        save_registry(registry)
        return jsonify({"ok": True, "name": name, "ttl_s": HEARTBEAT_TTL_S})

    @app.post("/rapi/apps/<name>/unregister")
    def apps_unregister(name):
        registry = load_registry()
        removed = registry.pop(name, None) is not None
        save_registry(registry)
        return jsonify({"ok": True, "removed": removed, "name": name})

    @app.post("/rapi/deploy")
    def deploy():
        body = request.get_json(silent=True) or {}
        wanted = body.get("apps") or app.config["DEFAULT_APPS"]
        if isinstance(wanted, str):
            wanted = wanted.split()
        wanted = [str(a) for a in wanted]
        # the edge owns the only published port: without it nothing outside can
        # reach this API any more, so it is deployed with everything else
        if EDGE_APP not in wanted:
            wanted.append(EDGE_APP)
        build = body.get("build", True)
        refresh = body.get("refresh", False)
        results = []
        for name in wanted:
            if app_dir(str(name)) is None and not ensure_app_source(str(name)).get("ok"):
                results.append({"app": str(name), "ok": False, "error": "unknown app"})
                continue
            results.append(deploy_app(str(name), build=bool(build), refresh=bool(refresh)))
        ok = all(bool(r.get("ok", True)) for r in results)
        return jsonify({"ok": ok, "apps": results, "deployed": deployed_apps()})

    # ---- Home Assistant app ----------------------------------------------------
    def ha_stack_up() -> dict:
        results = [deploy_app(n) for n in ("mqtt", "homeassistant")]
        bad = [r for r in results if not r.get("ok", True)]
        if bad:
            raise RuntimeError(f"cannot deploy the homeassistant app: {bad}")
        r = dc("up", "-d", "mosquitto", "homeassistant", "ha-bridge", timeout=900)
        if r.returncode != 0:
            raise RuntimeError(f"compose up failed: {r.text[-2000:]}")
        network = ensure_agent_network()
        return {"services": ["mosquitto", "homeassistant", "ha-bridge"],
                "apps": results, "output": r.text[-4000:], "network": network}

    def ha_exec(service: str, argv: list, env: dict | None = None) -> tuple:
        opts = [f"--env={k}={v}" for k, v in (env or {}).items()]
        r = dc("exec", "-T", *opts, service, *argv, timeout=180)
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    HA = HaManager(TB_HOME, url=app.config["HA_URL"], port=app.config["TB_PORT"],
                   public_url=f"http://ha.{app.config['EDGE_DOMAIN']}:{app.config['TB_PORT']}",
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
        body = request.get_json(silent=True) or {}
        try:
            return jsonify({"ok": True, **HA.start(body)})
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
                wait=float(body.get("wait") or 90),
                wire=_truthy(body.get("wire", True)))})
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
        """Run the test suite on this host, inside the simulator container."""
        extra = shlex.split(request.args.get("args", "-q"))
        if app.config["MODE"] != "docker":
            return err("the test suite runs inside the simulator app; deploy it first", 503)
        try:
            r = dc("exec", "-T", "simulator", "python3", "-m", "pytest",
                   "tests/", *extra, timeout=900)
        except Exception as e:
            return err(f"failed to run tests: {e}", 500)
        if r.returncode != 0 and "no such service" in r.text.lower():
            return err("the simulator app is not deployed; "
                       "POST /rapi/apps/simulator/deploy", 503)
        return jsonify({"ok": r.returncode == 0, "returncode": r.returncode,
                        "output": r.text[-20000:]})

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
        paths, no '..', no symlinks/devices). `?mirror=a,b` also deletes the files
        of those directories that the archive does not carry.
        """
        raw = request.get_data()
        if not raw:
            return err("empty body (expected tar/tar.gz)")
        try:
            tf = tarfile.open(fileobj=io.BytesIO(raw), mode="r:*")
        except tarfile.TarError as e:
            return err(f"not a tar archive: {e}")
        with tf:
            safe_members = []
            for m in tf.getmembers():
                parts = [x for x in Path(m.name).parts if x not in ("", "/", "..")]
                if not parts or Path(m.name).is_absolute() or ".." in Path(m.name).parts:
                    continue
                if m.issym() or m.islnk() or m.isdev():
                    continue
                m.name = str(Path(*parts))
                safe_members.append(m)
            tf.extractall(TB_HOME, members=safe_members)
            count = sum(1 for m in safe_members if m.isfile())
            arrived = {m.name for m in safe_members}
        removed = prune_dirs(arrived, request.args.get("mirror", ""))
        fix_tree_perms()
        return jsonify({"ok": True, "files_written": count, "files_removed": removed,
                        "tb_home": str(TB_HOME)})

    # ---- screenshot ---------------------------------------------------------------
    @app.get("/rapi/screenshot")
    def screenshot():
        shot_url = app.config["SHOT_URL"]
        if not shot_url:
            return err("the screenshot app is not deployed; "
                       "POST /rapi/apps/screenshot/deploy", 503)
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
    port = int(os.environ.get("RUNTIME_PORT", "8090"))
    app = create_app()
    print(f"[runtime-agent] mode={app.config['MODE']} tb_home={app.config['TB_HOME']} "
          f"apps={app.config['DEFAULT_APPS']} listening on 0.0.0.0:{port}", flush=True)
    if app.config["MODE"] != "docker":
        print("[runtime-agent] WARNING: docker is not reachable; only the file and "
              "documentation endpoints work", flush=True)
    app.run(host="0.0.0.0", port=port, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
