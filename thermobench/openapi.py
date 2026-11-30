"""OpenAPI 3.0 description of the simulator API, generated from the live component
registry.

The spec is served at ``/api/openapi.json`` and rendered by Swagger UI at ``/docs``.
It is the machine-readable part of the documentation: a client can read the component
catalogue, learn how to build a scenario, upload it, run it, and then find the controls
and sensors of the running simulation, without reading the source.
"""
from __future__ import annotations

from typing import Any, Dict

from .component import component_types

API_VERSION = "1.0.0"

DOCS_PATH = "/docs"
SPEC_PATH = "/api/openapi.json"

# The example a client copies to start from. It is validated against the loader by
# tests/test_openapi.py, so the documentation cannot drift from the model.
QUICKSTART_SCENARIO = """name: my_house
time: {dt: 5, tick_interval: 1.0, max_dt: 10, history: 7200}
weather: {outdoor_temp: -3.0}
components:
  - {id: boiler1, type: boiler, params: {rated_power_kw: 24}, controls: {on: true, setpoint: 60}}
  - {id: pump1, type: pump, params: {rated_flow_lpm: 8}}
  - {id: rad1, type: radiator, params: {rated_power_kw: 2, circuit: rad1}}
  - {id: room1, type: room, params: {volume_m3: 45, ua_w_per_k: 40}}
connections:
  - {from: boiler1.supply_temp, to: rad1.supply_temp}
  - {from: pump1.flow, to: rad1.flow}
  - {from: pump1.flow, to: boiler1.flow}
  - {from: rad1.return_temp, to: boiler1.return_temp}
  - {from: rad1.heat_kw, to: room1.heat_kw}
  - {from: room1.temperature, to: rad1.room_temp}
"""

QUICKSTART = """
# ThermoBench simulator API

A **scenario** describes a heating plant: components (`boiler`, `pump`, `mixer`,
`radiator`, `floor`, `ac`, `room`) plus the connections between their ports. The engine
steps them and exposes every control, sensor and parameter over HTTP.

## Build your own scenario

1. `GET /api/component-types` — for each component type: its **controls** (writable),
   **sensors** (readable), **params** (internal tunables, also readable/writable) and
   **ports** (for connections: `output_ports` may feed `input_ports` of the same kind).
2. `GET /api/scenario/schema` — JSON Schema of a scenario document. It also lists the
   per-type catalogue under `x-component-types`, so you can validate your file locally.
3. Write YAML or JSON:

```yaml
""" + QUICKSTART_SCENARIO + """
```

## Upload and run it

* `POST /api/scenario` with the YAML/JSON body (content type `text/yaml`,
  `application/yaml` or `application/json`). The document is validated and swapped in;
  `run: true` starts live mode immediately. Optionally `save: true` stores it as
  `scenarios/<name>.yaml` inside the service folder.
* `POST /api/sim/start` / `POST /api/sim/stop` / `POST /api/sim/step` control the clock.
* `POST /api/sim/restart` reloads the scenario file from disk.

## Find the controls and sensors of the running simulation

* `GET /api/components` — every component with the type-level description.
* `GET /api/components/{id}` — live state: `controls`, `sensors`, `params`, `inputs`,
  `outputs`.
* `GET /api/components/{id}/sensors` and `GET /api/components/{id}/controls` — flat
  name → value maps (plus `specs` with units, ranges, momentary flags).
* `GET /api/sensors` — one flat map of every sensor: `"component.sensor": value`.
* `POST /api/components/{id}/controls/{name}` with `{"value": ...}` — write a control
  (`{"value": true, "duration": 5}` for momentary pulses).
* `GET /api/state` — whole snapshot; `GET /api/diagram.svg` — schematic drawing.

## What happened, and what did I send?

* `GET /api/history` (alias `GET /api/events`) — the event log, newest last: scenario
  loaded or switched, live mode started/stopped, an explicit step, every control and
  parameter write, and every rejected command. Each entry carries both clocks —
  `sim_time` and `wall`/`time` — plus `seq`, which is what `?since=` takes.
* `GET /api/commands` — the command log: one entry per attempted write with
  `component`, `target`, `value`, `previous`, `ok`, `source` (`rest`, `mqtt`) and
  `duration_s` for a momentary control.
* `GET /api/series` — the recorded sensor values (`t` plus one array per key), one
  point per tick, `time.history` ticks deep. This used to be `/api/history`.

## MQTT (optional)

Generic topics are always published when the bridge is enabled:

```
publish   <prefix>/<scenario>/time
publish   <prefix>/<scenario>/sensors/<component>/<sensor>
subscribe <prefix>/<scenario>/control/<component>/<control>/set     # JSON or raw value
subscribe <prefix>/<scenario>/param/<component>/<param>/set
subscribe <prefix>/<scenario>/sim/{start|stop|restart|step}
```

A scenario can additionally map external topics (used by controllers that speak their
own contract, see `mqtt` in the scenario schema): `subscribe` rules write controls from
foreign topics, `publish` rules republish sensors on foreign topics.
"""


def component_catalog() -> Dict[str, Any]:
    """Type-level description of every registered component type."""
    types = component_types()
    return {name: cls.describe_class() for name, cls in sorted(types.items())}


def _field_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["number", "bool", "string"]},
            "default": {},
            "min": {"type": "number", "nullable": True},
            "max": {"type": "number", "nullable": True},
            "unit": {"type": "string"},
            "momentary": {"type": "boolean", "description": "controls only: the value "
                                                          "auto-releases after a duration"},
            "description": {"type": "string"},
        },
    }


def _port_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["number", "bool", "string"]},
            "unit": {"type": "string"},
            "combine": {"type": "string", "enum": ["last", "sum", "average"],
                        "description": "how several connections into one input merge"},
            "description": {"type": "string"},
        },
    }


def scenario_json_schema() -> dict:
    """JSON Schema for scenario documents (with the component catalogue attached)."""
    types = component_types()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ThermoBench scenario",
        "type": "object",
        "required": ["components"],
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "description": "Scenario name (drives MQTT topic "
                                                     "names and the dashboard title)"},
            "time": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "dt": {"type": "number", "default": 1.0,
                           "description": "simulated seconds per tick"},
                    "tick_interval": {"type": "number", "default": 1.0,
                                      "description": "wall-clock seconds between ticks in "
                                                     "live mode"},
                    "max_dt": {"type": "number", "default": 10.0,
                               "description": "internal sub-step limit for stability"},
                    "history": {"type": "integer", "default": 7200,
                                "description": "number of recorded ticks kept"},
                },
            },
            "weather": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "outdoor_temp": {"type": "number", "description": "°C, applied to rooms "
                                                                    "that do not set their own"},
                },
            },
            "components": {
                "type": "array",
                "minItems": 1,
                "items": {"$ref": "#/$defs/Component"},
            },
            "connections": {
                "type": "array",
                "items": {"$ref": "#/$defs/Connection"},
            },
            "mqtt": {"$ref": "#/$defs/MqttSection"},
        },
        "$defs": {
            "Component": {
                "type": "object",
                "required": ["id", "type"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string", "description": "unique component id"},
                    "type": {"type": "string", "enum": sorted(types)},
                    "params": {"type": "object", "description": "internal tunables; see "
                                                               "x-component-types"},
                    "controls": {"type": "object", "description": "initial control values; "
                                                                 "see x-component-types"},
                },
            },
            "Connection": {
                "type": "object",
                "required": ["from", "to"],
                "properties": {
                    "from": {"type": "string", "pattern": "^[^.]+\\.[^.]+$",
                             "description": "'component.output_port'"},
                    "to": {"type": "string", "pattern": "^[^.]+\\.[^.]+$",
                           "description": "'component.input_port'"},
                },
            },
            "MqttSection": {
                "type": "object",
                "description": "Map external controller topics onto simulator "
                               "controls/sensors (optional)",
                "additionalProperties": False,
                "properties": {
                    "subscribe": {"type": "array", "items": {"$ref": "#/$defs/MqttSubscribe"}},
                    "publish": {"type": "array", "items": {"$ref": "#/$defs/MqttPublish"}},
                },
            },
            "MqttSubscribe": {
                "type": "object",
                "required": ["topic", "component", "control"],
                "additionalProperties": False,
                "properties": {
                    "topic": {"type": "string", "description": "topic or wildcard "
                                                              "(+, #) to listen on"},
                    "component": {"type": "string"},
                    "control": {"type": "string"},
                    "kind": {"type": "string", "enum": ["bool", "number", "string"],
                             "default": "bool"},
                    "on": {"type": "string", "default": "ON"},
                    "off": {"type": "string", "default": "OFF"},
                    "scale": {"type": "number", "default": 1.0},
                    "offset": {"type": "number", "default": 0.0},
                },
            },
            "MqttPublish": {
                "type": "object",
                "required": ["topic", "component", "sensor"],
                "additionalProperties": False,
                "properties": {
                    "topic": {"type": "string"},
                    "component": {"type": "string"},
                    "sensor": {"type": "string"},
                    "decimals": {"type": "integer", "default": 1},
                    "retain": {"type": "boolean", "default": False},
                },
            },
        },
        "x-component-types": component_catalog(),
    }


def _s(name: str) -> dict:
    return {"$ref": f"#/components/schemas/{name}"}


def _json(desc: str, schema: dict | None = None) -> dict:
    return {"description": desc,
            "content": {"application/json": {"schema": schema or {"type": "object"}}}}


def _err(desc: str = "invalid request") -> dict:
    return {"description": desc,
            "content": {"application/json": {"schema": _s("Error")}}}


def _tag(name: str, desc: str) -> dict:
    return {"name": name, "description": desc}


def build_spec(server_url: str = "/") -> dict:
    """Complete OpenAPI 3.0 document for the simulator API."""
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "ThermoBench simulator API",
            "version": API_VERSION,
            "description": QUICKSTART.strip(),
            "license": {"name": "MIT"},
        },
        "servers": [{"url": server_url.rstrip("/") or "/", "description": "this simulator"}],
        "tags": [
            _tag("docs", "Self-description: component catalogue, scenario schema, OpenAPI"),
            _tag("scenario", "Read, upload and validate scenarios"),
            _tag("simulation", "Start, stop, step and restart the clock"),
            _tag("components", "Inspect components; read sensors; write controls and params"),
            _tag("views", "Aggregated state, the recorded series and the schematic diagram"),
            _tag("logs", "Event log (what happened) and command log (what was written)"),
        ],
        "externalDocs": {"description": "Project documentation",
                         "url": "https://github.com/gume/ThermoBench#readme"},
        "paths": {
            "/api/component-types": {
                "get": {
                    "tags": ["docs"],
                    "summary": "Catalogue of component types",
                    "description": "For every registered type: controls, sensors, params, "
                                   "input/output ports, with kind, unit, range and a "
                                   "description. This is the source of truth a client uses "
                                   "to compose a scenario and to address controls/sensors.",
                    "responses": {"200": _json("component catalogue", {
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"},
                                       "types": {"type": "object",
                                                 "additionalProperties": _s("ComponentType")}}})},
                }
            },
            "/api/scenario/schema": {
                "get": {
                    "tags": ["docs", "scenario"],
                    "summary": "JSON Schema of a scenario document",
                    "description": "Validate or generate a scenario offline. "
                                   "`x-component-types` carries the same catalogue as "
                                   "`/api/component-types`.",
                    "responses": {"200": _json("JSON Schema", _s("ScenarioSchema"))},
                }
            },
            "/api/openapi.json": {
                "get": {
                    "tags": ["docs"],
                    "summary": "This document",
                    "responses": {"200": _json("OpenAPI 3.0 document")},
                }
            },
            "/api/guides": {
                "get": {
                    "tags": ["docs"],
                    "summary": "The written guides that ship with this build",
                    "description": "One entry per markdown page in `docs/` (name, title, "
                                   "size, URL, and which one is the index). Read one with "
                                   "`GET /api/guides/<name>.md`; the same files are in the "
                                   "repository under `docs/`.",
                    "responses": {"200": _json("guide list", {
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"},
                                       "index": {"type": "string", "nullable": True},
                                       "docs": {"type": "array", "items": {
                                           "type": "object",
                                           "properties": {
                                               "name": {"type": "string"},
                                               "title": {"type": "string"},
                                               "bytes": {"type": "integer"},
                                               "path": {"type": "string"}}}}}})},
                }
            },
            "/api/guides/{name}": {
                "get": {
                    "tags": ["docs"],
                    "summary": "One guide, as markdown",
                    "description": "The how-to pages: scenario setup, running a simulation, "
                                   "controllers, Home Assistant, modules and the API "
                                   "workflow. `text/markdown`, no path escape out of `docs/`.",
                    "parameters": [{"name": "name", "in": "path", "required": True,
                                    "schema": {"type": "string"},
                                    "example": "SCENARIO.md"}],
                    "responses": {"200": {"description": "the markdown page",
                                          "content": {"text/markdown": {
                                              "schema": {"type": "string"}}}},
                                  "404": _err("unknown guide")},
                }
            },
            "/api/scenario": {
                "get": {
                    "tags": ["scenario"],
                    "summary": "Active scenario",
                    "responses": {"200": _json("validated scenario document", {
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"},
                                       "scenario": _s("Scenario")}})},
                },
                "post": {
                    "tags": ["scenario"],
                    "summary": "Upload and activate a scenario",
                    "description": "Accepts a scenario document as YAML "
                                   "(`text/yaml`, `application/yaml`) or JSON "
                                   "(`application/json`). The document is validated "
                                   "(component types, ports, mqtt mapping) before it "
                                   "replaces the running one; on error nothing changes and "
                                   "you get a 400 with the reason.\n\n"
                                   "Query parameters: `run` (start live mode after the "
                                   "swap, default: keep the current run state), `save` "
                                   "(also write `scenarios/<name>.yaml`, default false).\n\n"
                                   "The response is the summary a client needs to continue: "
                                   "component list, how many controls/sensors exist and "
                                   "where to read them.",
                    "parameters": [
                        {"name": "run", "in": "query", "schema": {"type": "boolean"},
                         "description": "start live mode after activating"},
                        {"name": "save", "in": "query", "schema": {"type": "boolean"},
                         "description": "persist as scenarios/<name>.yaml"},
                    ],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "text/yaml": {"schema": {"type": "string"},
                                          "example": "name: my_house\ncomponents:\n"
                                                     "  - {id: boiler1, type: boiler, "
                                                     "controls: {on: true}}\n"},
                            "application/yaml": {"schema": {"type": "string"}},
                            "application/json": {"schema": _s("Scenario")},
                        },
                    },
                    "responses": {
                        "200": _json("scenario activated", _s("ScenarioSummary")),
                        "400": _err("scenario rejected (validation error)"),
                    },
                },
            },
            "/api/connections": {
                "get": {
                    "tags": ["scenario"],
                    "summary": "Connections of the active scenario",
                    "responses": {"200": _json("connections", {
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"},
                                       "connections": {"type": "array",
                                                       "items": _s("Connection")}}})},
                }
            },
            "/api/sim/start": {
                "post": {
                    "tags": ["simulation"],
                    "summary": "Start live mode",
                    "description": "Advances the simulation by `time.dt` every "
                                   "`time.tick_interval` wall-clock seconds.",
                    "responses": {"200": _json("simulation status", _s("Status"))},
                }
            },
            "/api/sim/stop": {
                "post": {
                    "tags": ["simulation"],
                    "summary": "Stop live mode",
                    "responses": {"200": _json("simulation status", _s("Status"))},
                }
            },
            "/api/sim/restart": {
                "post": {
                    "tags": ["simulation"],
                    "summary": "Reload the current scenario and reset state",
                    "requestBody": {"required": False, "content": {"application/json": {
                        "schema": {"type": "object",
                                   "properties": {"run": {"type": "boolean",
                                                          "description": "start after reload; "
                                                                         "default: keep"}}}}}},
                    "responses": {"200": _json("simulation status", _s("Status"))},
                }
            },
            "/api/sim/step": {
                "post": {
                    "tags": ["simulation"],
                    "summary": "Advance a stopped simulation by N steps",
                    "requestBody": {"required": False, "content": {"application/json": {
                        "schema": {"type": "object",
                                   "properties": {"steps": {"type": "integer", "default": 1},
                                                  "dt": {"type": "number",
                                                         "description": "override dt"}}}}}},
                    "responses": {"200": _json("new sim time", _s("StepResult")),
                                  "409": _err("simulation is running in live mode")},
                }
            },
            "/api/status": {
                "get": {
                    "tags": ["simulation"],
                    "summary": "Simulation status",
                    "responses": {"200": _json("status", _s("Status"))},
                }
            },
            "/api/components": {
                "get": {
                    "tags": ["components"],
                    "summary": "Component catalogue of the running scenario",
                    "description": "Per component id: type-level description "
                                   "(controls/sensors/params/ports). Use "
                                   "`/api/components/{id}` for live values.",
                    "responses": {"200": _json("components", {
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"},
                                       "components": {"type": "object",
                                                      "additionalProperties":
                                                          _s("ComponentType")}}})},
                }
            },
            "/api/components/{cid}": {
                "get": {
                    "tags": ["components"],
                    "summary": "One component: description and live state",
                    "parameters": [{"name": "cid", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": _json("component", _s("ComponentState")),
                                  "404": _err("unknown component")},
                }
            },
            "/api/components/{cid}/sensors": {
                "get": {
                    "tags": ["components"],
                    "summary": "Sensor values of one component",
                    "parameters": [{"name": "cid", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": _json("sensors", _s("SensorMap")),
                                  "404": _err("unknown component")},
                }
            },
            "/api/components/{cid}/controls": {
                "get": {
                    "tags": ["components"],
                    "summary": "Control values and specs of one component",
                    "parameters": [{"name": "cid", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": _json("controls", {
                        "type": "object",
                        "properties": {
                            "ok": {"type": "boolean"},
                            "component": {"type": "string"},
                            "controls": {"type": "object"},
                            "specs": {"type": "object",
                                      "additionalProperties": _s("FieldSpec")}}}),
                        "404": _err("unknown component")},
                }
            },
            "/api/components/{cid}/controls/{name}": {
                "post": {
                    "tags": ["components"],
                    "summary": "Write one control",
                    "parameters": [
                        {"name": "cid", "in": "path", "required": True,
                         "schema": {"type": "string"}},
                        {"name": "name", "in": "path", "required": True,
                         "schema": {"type": "string"}}],
                    "requestBody": {"required": True, "content": {"application/json": {
                        "schema": _s("ControlWrite"),
                        "examples": {
                            "boiler on": {"value": True},
                            "setpoint": {"value": 62.5},
                            "mixer pulse": {"value": True, "duration": 20}}}}},
                    "responses": {"200": _json("applied value", _s("ControlResult")),
                                  "400": _err("unknown control or bad value"),
                                  "404": _err("unknown component")},
                }
            },
            "/api/controls": {
                "post": {
                    "tags": ["components"],
                    "summary": "Write many controls at once",
                    "description": "Body: `{\"component\": {\"control\": value}}`. Partial "
                                   "success is reported per key.",
                    "requestBody": {"required": True, "content": {"application/json": {
                        "schema": {"type": "object",
                                   "additionalProperties": {"type": "object"}},
                        "example": {"boiler1": {"on": True, "setpoint": 60},
                                    "pump1": {"on": True}}}}},
                    "responses": {"200": _json("all applied", _s("BulkResult")),
                                  "400": _json("some failed", _s("BulkResult"))},
                }
            },
            "/api/components/{cid}/params": {
                "get": {
                    "tags": ["components"],
                    "summary": "Parameters of one component",
                    "parameters": [{"name": "cid", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": _json("params", _s("ParamMap")),
                                  "404": _err("unknown component")},
                }
            },
            "/api/components/{cid}/params/{name}": {
                "get": {
                    "tags": ["components"],
                    "summary": "Read one parameter",
                    "parameters": [{"name": "cid", "in": "path", "required": True,
                                    "schema": {"type": "string"}},
                                   {"name": "name", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": _json("value", _s("ParamResult")),
                                  "404": _err("unknown component")},
                },
                "post": {
                    "tags": ["components"],
                    "summary": "Write one parameter",
                    "parameters": [{"name": "cid", "in": "path", "required": True,
                                    "schema": {"type": "string"}},
                                   {"name": "name", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "requestBody": {"required": True, "content": {"application/json": {
                        "schema": _s("ControlWrite")}}},
                    "responses": {"200": _json("applied value", _s("ParamResult")),
                                  "400": _err("bad value"),
                                  "404": _err("unknown component")},
                },
            },
            "/api/sensors": {
                "get": {
                    "tags": ["views"],
                    "summary": "All sensors as one flat map",
                    "description": "Keys are `component.sensor`; values are live. This is "
                                   "the cheapest way to poll the whole plant.",
                    "responses": {"200": _json("sensors", _s("SensorMap"))},
                }
            },
            "/api/state": {
                "get": {
                    "tags": ["views"],
                    "summary": "Full snapshot (status, components, connections)",
                    "responses": {"200": _json("snapshot", _s("Snapshot"))},
                }
            },
            "/api/history": {
                "get": {
                    "tags": ["views", "logs"],
                    "summary": "Event log (what happened, with both clocks)",
                    "description": "Timestamped events, oldest first: scenario loaded or "
                                   "switched, live mode started/stopped, explicit steps, "
                                   "every control and parameter write, rejected commands, "
                                   "the outdoor temperature wiring. Each entry has `seq`, "
                                   "`wall`, `time` (ISO-8601), `sim_time`, `kind`, "
                                   "`source` and `message`; `?since=<seq>` makes polling "
                                   "incremental. `/api/events` is an alias.",
                    "parameters": [
                        {"name": "since", "in": "query", "schema": {"type": "integer"},
                         "description": "only entries with a larger seq"},
                        {"name": "kind", "in": "query", "schema": {"type": "string"},
                         "description": "sim, scenario, control.set, control.rejected, ..."},
                        {"name": "limit", "in": "query", "schema": {"type": "integer"},
                         "description": "newest N entries (default 200, -1 = all)"},
                    ],
                    "responses": {"200": _json("events", _s("Events"))},
                }
            },
            "/api/events": {
                "get": {"tags": ["logs"], "summary": "Alias of /api/history",
                        "responses": {"200": _json("events", _s("Events"))}},
            },
            "/api/commands": {
                "get": {
                    "tags": ["logs"],
                    "summary": "Command log: every control/parameter write",
                    "description": "One entry per attempted write, whether it was accepted "
                                   "or not: `component`, `target`, `what` (control|param), "
                                   "`value`, `previous`, `ok`, `error`, `source` (rest|mqtt), "
                                   "`duration_s` for momentary controls, plus `seq`, `wall`, "
                                   "`time` and `sim_time`.",
                    "parameters": [
                        {"name": "since", "in": "query", "schema": {"type": "integer"},
                         "description": "only entries with a larger seq"},
                        {"name": "component", "in": "query", "schema": {"type": "string"},
                         "description": "only writes to this component"},
                        {"name": "limit", "in": "query", "schema": {"type": "integer"},
                         "description": "newest N entries (default 200, -1 = all)"},
                    ],
                    "responses": {"200": _json("commands", _s("Commands"))},
                }
            },
            "/api/series": {
                "get": {
                    "tags": ["views"],
                    "summary": "Recorded time series of sensor values",
                    "description": "`t` plus one array per `component.sensor` key, "
                                   "`time.history` ticks deep. This payload used to be "
                                   "served at /api/history.",
                    "responses": {"200": _json("history", _s("History"))},
                }
            },
            "/api/diagram": {
                "get": {
                    "tags": ["views"],
                    "summary": "Schematic diagram as layout data",
                    "responses": {"200": _json("diagram", {"type": "object"})},
                }
            },
            "/api/diagram.svg": {
                "get": {
                    "tags": ["views"],
                    "summary": "Schematic diagram as SVG",
                    "description": "Boiler at the top, one column per hydraulic circuit "
                                   "(forward and return line), pumps/mixers on the forward "
                                   "line, emitters and their rooms, live values written on "
                                   "the units.",
                    "responses": {"200": {"description": "SVG rendering",
                                          "content": {"image/svg+xml": {
                                              "schema": {"type": "string"}}}}},
                }
            },
        },
        "components": {
            "schemas": {
                "Error": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean", "example": False},
                                   "error": {"type": "string"}},
                },
                "Status": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "name": {"type": "string"},
                        "running": {"type": "boolean"},
                        "sim_time": {"type": "number"},
                        "dt": {"type": "number"},
                        "tick_interval": {"type": "number"},
                        "components": {"type": "integer"},
                        "connections": {"type": "integer"},
                    },
                },
                "StepResult": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"},
                                   "sim_time": {"type": "number"}},
                },
                "FieldSpec": _field_schema(),
                "PortSpec": _port_schema(),
                "ComponentType": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string"},
                        "controls": {"type": "object", "additionalProperties": _s("FieldSpec")},
                        "sensors": {"type": "object", "additionalProperties": _s("FieldSpec")},
                        "params": {"type": "object", "additionalProperties": _s("FieldSpec")},
                        "input_ports": {"type": "object",
                                        "additionalProperties": _s("PortSpec")},
                        "output_ports": {"type": "object",
                                         "additionalProperties": _s("PortSpec")},
                    },
                },
                "Scenario": {
                    "type": "object",
                    "required": ["components"],
                    "properties": {
                        "name": {"type": "string"},
                        "time": {"type": "object"},
                        "weather": {"type": "object"},
                        "components": {"type": "array",
                                       "items": {
                                           "type": "object",
                                           "properties": {
                                               "id": {"type": "string"},
                                               "type": {"type": "string"},
                                               "params": {"type": "object"},
                                               "controls": {"type": "object"}}}},
                        "connections": {"type": "array", "items": _s("Connection")},
                        "mqtt": {"type": "object"},
                    },
                },
                "ScenarioSchema": {
                    "type": "object",
                    "description": "JSON Schema document; per-type catalogue in "
                                   "`x-component-types`",
                },
                "ScenarioSummary": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "name": {"type": "string"},
                        "running": {"type": "boolean"},
                        "sim_time": {"type": "number"},
                        "saved": {"type": "string", "nullable": True,
                                  "description": "path written when save=true"},
                        "components": {"type": "array", "items": {"type": "string"},
                                       "description": "component ids"},
                        "controls": {"type": "object",
                                     "description": "component -> [control names]"},
                        "sensors": {"type": "object",
                                    "description": "component -> [sensor names]"},
                        "next": {"type": "object",
                                 "description": "endpoints to call next"},
                    },
                },
                "Connection": {
                    "type": "object",
                    "required": ["from", "to"],
                    "properties": {"from": {"type": "string", "example": "boiler1.supply_temp"},
                                   "to": {"type": "string", "example": "mixer1.hot_temp"}},
                },
                "ComponentState": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "id": {"type": "string"},
                        "description": _s("ComponentType"),
                        "state": {"type": "object",
                                  "properties": {
                                      "id": {"type": "string"},
                                      "type": {"type": "string"},
                                      "controls": {"type": "object"},
                                      "sensors": {"type": "object"},
                                      "params": {"type": "object"},
                                      "inputs": {"type": "object"},
                                      "outputs": {"type": "object"}}},
                    },
                },
                "SensorMap": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"},
                                   "sensors": {"type": "object",
                                               "additionalProperties": {"type": "number"}},
                                   "sim_time": {"type": "number"}},
                    "example": {"ok": True,
                                "sensors": {"boiler1.supply_temp": 63.4,
                                            "mixer1.position": 0.62,
                                            "room1.temperature": 21.1},
                                "sim_time": 3600.0},
                },
                "ParamMap": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"},
                                   "component": {"type": "string"},
                                   "params": {"type": "object"}},
                },
                "ParamResult": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"},
                                   "component": {"type": "string"},
                                   "param": {"type": "string"},
                                   "value": {}},
                },
                "ControlWrite": {
                    "type": "object",
                    "required": ["value"],
                    "properties": {
                        "value": {"description": "new control value (bool, number or string)"},
                        "duration": {"type": "number", "nullable": True,
                                     "description": "momentary controls: auto-release after "
                                                    "this many simulated seconds"},
                    },
                },
                "ControlResult": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"},
                                   "component": {"type": "string"},
                                   "control": {"type": "string"},
                                   "value": {}},
                },
                "BulkResult": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"},
                                   "set": {"type": "object"},
                                   "errors": {"type": "object"}},
                },
                "Snapshot": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "status": _s("Status"),
                        "components": {"type": "object"},
                        "connections": {"type": "array", "items": _s("Connection")},
                        "scenario": {"type": "object"},
                    },
                },
                "History": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "points": {"type": "integer"},
                        "t": {"type": "array", "items": {"type": "number"}},
                        "series": {"type": "object",
                                   "additionalProperties": {"type": "array",
                                                            "items": {"type": "number"}}},
                    },
                },
                "Events": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "count": {"type": "integer"},
                        "seq": {"type": "integer"},
                        "events": {"type": "array", "items": _s("Event")},
                    },
                },
                "Event": {
                    "type": "object",
                    "properties": {
                        "seq": {"type": "integer",
                                "description": "monotonic; what `?since=` takes"},
                        "wall": {"type": "number", "description": "unix time"},
                        "time": {"type": "string", "format": "date-time"},
                        "sim_time": {"type": "number",
                                     "description": "seconds of simulated time"},
                        "kind": {"type": "string"},
                        "source": {"type": "string",
                                   "description": "rest | mqtt | engine | scenario"},
                        "message": {"type": "string"},
                        "detail": {"type": "object"},
                    },
                },
                "Commands": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "count": {"type": "integer"},
                        "seq": {"type": "integer"},
                        "commands": {"type": "array", "items": _s("CommandEntry")},
                    },
                },
                "CommandEntry": {
                    "type": "object",
                    "properties": {
                        "seq": {"type": "integer"},
                        "wall": {"type": "number"},
                        "time": {"type": "string", "format": "date-time"},
                        "sim_time": {"type": "number"},
                        "what": {"type": "string", "description": "control | param"},
                        "component": {"type": "string"},
                        "target": {"type": "string"},
                        "value": {},
                        "previous": {},
                        "ok": {"type": "boolean"},
                        "error": {"type": "string"},
                        "source": {"type": "string"},
                        "duration_s": {"type": "number"},
                    },
                },
            }
        },
    }


def swagger_ui_html(spec_url: str = SPEC_PATH, title: str = "ThermoBench API") -> str:
    """Minimal Swagger UI page (assets from CDN; the spec itself is served locally)."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css">
  <style>
    body {{ margin: 0; background: #14181d; }}
    .tb-fallback {{ font: 14px/1.5 system-ui, sans-serif; color: #d7dee6; padding: 24px; }}
    .tb-fallback a {{ color: #7fb2e5; }}
  </style>
</head>
<body>
<div id="swagger-ui"></div>
<noscript><div class="tb-fallback">
  Swagger UI needs JavaScript. The raw specification is at
  <a href="{spec_url}">{spec_url}</a>.
</div></noscript>
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
<script>
  if (window.SwaggerUIBundle) {{
    window.ui = SwaggerUIBundle({{
      url: '{spec_url}',
      dom_id: '#swagger-ui',
      deepLinking: true,
      persistAuthorization: true,
      docExpansion: 'list',
      defaultModelsExpandDepth: 1,
      displayRequestDuration: true
    }});
  }} else {{
    document.body.innerHTML = '<div class="tb-fallback">Could not load Swagger UI from the '
      + 'CDN (offline?). The raw specification is at <a href="{spec_url}">{spec_url}</a>.'
      + '</div>';
  }}
</script>
</body>
</html>
"""
