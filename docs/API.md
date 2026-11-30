# API workflow

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

The simulator API is documented live: `GET /docs` (Swagger UI), `GET /api/openapi.json`
(OpenAPI 3.0), `GET /api/component-types`, `GET /api/scenario/schema`. This page is the
same story as a sequence of `curl` calls, against the tunnel.

```bash
API=http://localhost:8090/api                        # plain port (forward 8090)
# through the single door instead, with no extra forward: port 8090 + the header
#   curl -H 'Host: sim.localhost' http://localhost:8090/api/status
```

`curl` and `getent` do not resolve `*.localhost`, so the door needs the Host header
while a browser does not — see [EDGE.md](EDGE.md#reach-it-from-your-machine).

## 1. Learn the model

```bash
curl -s $API/component-types | jq '.types.mixer'
```

```json
{
  "type": "mixer",
  "controls": {"pulse_open": {"kind": "bool", "momentary": true, ...},
               "pulse_close": {"kind": "bool", "momentary": true, ...}},
  "sensors": {"position": {"kind": "number", "unit": "0..1"}, "supply_temp": {...}},
  "params": {"pulse_rate": {"default": 0.1, "min": 0.001, "max": 1.0, "unit": "1/s"}, ...},
  "input_ports": {"hot_temp": {...}, "cold_temp": {...}},
  "output_ports": {"supply_temp": {...}}
}
```

`GET /api/scenario/schema` returns a JSON Schema you can validate a scenario file
against (`jsonschema`, `python -m json.tool`, an editor with YAML schema support…).
Its `x-component-types` key holds the same catalogue.

## 2. Build a scenario

YAML (see [SCENARIO.md](SCENARIO.md) for every field):

```yaml
name: my_house
time: {dt: 5, tick_interval: 1.0}
weather: {outdoor_temp: -4.0}
components:
  - {id: boiler1, type: boiler, controls: {on: true, setpoint: 60}}
  - {id: pump1, type: pump, params: {rated_flow_lpm: 10}}
  - {id: rad1, type: radiator, params: {circuit: main}}
  - {id: room1, type: room, params: {volume_m3: 45, ua_w_per_k: 40}}
connections:
  - {from: boiler1.supply_temp, to: rad1.supply_temp}
  - {from: pump1.flow, to: rad1.flow}
  - {from: room1.temperature, to: rad1.room_temp}
  - {from: rad1.heat_kw, to: room1.heat_kw}
```

## 3. Upload it

```bash
curl -s -X POST "$API/scenario?run=1" -H 'Content-Type: text/yaml' \
     --data-binary @my_house.yaml | jq
```

```json
{
  "ok": true,
  "name": "my_house",
  "running": true,
  "sim_time": 0.0,
  "saved": null,
  "components": ["boiler1", "pump1", "rad1", "room1"],
  "controls": {"boiler1": ["on", "setpoint"], "pump1": ["on"], "rad1": [], "room1": []},
  "sensors": {"boiler1": ["burner_on", "energy_kwh", ...], "room1": ["temperature", ...]},
  "mqtt_mapped_topics": [],
  "next": {"components": "/api/components", "state": "/api/state", ...}
}
```

* `run=1` starts live mode, `run=0` loads it stopped, omitted keeps the current state.
* `save=1` also writes `scenarios/<name>.yaml` in the service folder.
* JSON bodies work too (`-H 'Content-Type: application/json'`).
* A rejected document returns `400` with the reason (`unknown type`, `no input port`,
  `mqtt: unknown component …`) and leaves the running scenario untouched.

## 4. Run and drive it

```bash
curl -s -X POST $API/sim/start            # live mode
curl -s -X POST $API/sim/stop
curl -s -X POST $API/sim/step -H 'Content-Type: application/json' -d '{"steps": 60}'
curl -s -X POST $API/sim/restart -H 'Content-Type: application/json' -d '{"run": true}'
```

## 5. Find controls and sensors

```bash
curl -s $API/components | jq '.components.boiler1'      # type description
curl -s $API/components/boiler1 | jq '.state'           # live values
curl -s $API/components/boiler1/controls | jq           # values + specs
curl -s $API/components/mixer1/params | jq '.params'
curl -s $API/sensors | jq '.sensors'                    # everything, one flat map
```

```json
{"boiler1.supply_temp": 61.8, "boiler1.burner_on": true,
 "mixer1.position": 0.62, "room1.temperature": 20.4}
```

## 6. Write controls and parameters

```bash
curl -s -X POST $API/components/boiler1/controls/on \
     -H 'Content-Type: application/json' -d '{"value": true}'
curl -s -X POST $API/components/boiler1/controls/setpoint \
     -H 'Content-Type: application/json' -d '{"value": 62.5}'
# momentary control: hold the pulse for 20 simulated seconds
curl -s -X POST $API/components/mixer1/controls/pulse_open \
     -H 'Content-Type: application/json' -d '{"value": true, "duration": 20}'
# many at once
curl -s -X POST $API/controls -H 'Content-Type: application/json' \
     -d '{"boiler1": {"on": true, "setpoint": 60}, "pump1": {"on": true}}'
# internal parameter
curl -s -X POST $API/components/mixer1/params/pulse_rate \
     -H 'Content-Type: application/json' -d '{"value": 0.05}'
```

Errors: `404` unknown component, `400` unknown control/param or bad value, `409`
stepping while live mode runs.

## 7. Watch it

```bash
curl -s $API/state | jq '.components.room1.sensors.temperature'
curl -s $API/history | jq '.series["room1.temperature"] | .[-1]'
curl -s $API/diagram | jq '.columns'          # layout data
curl -s $API/diagram.svg > plan.svg           # schematic with live values
open http://sim.localhost:8090/              # dashboard (browser: the door resolves)
open http://localhost:8090/                  # the same, plain port
```

## MQTT

With the `mqtt` app enabled the simulator publishes and subscribes on:

```
publish    thermobench/<scenario>/time                              sim seconds
publish    thermobench/<scenario>/status                            online / offline (retained)
publish    thermobench/<scenario>/sensors/<component>/<sensor>      every tick
publish    thermobench/<scenario>/controls/<component>/<control>    every tick, JSON
subscribe  thermobench/<scenario>/control/<component>/<control>/set JSON or raw value
subscribe  thermobench/<scenario>/control/<component>/<control>/pulse seconds (default 1)
subscribe  thermobench/<scenario>/param/<component>/<param>/set     JSON or raw value
subscribe  thermobench/<scenario>/sim/{start|stop|restart|step}
```

Numbers are published as plain decimal text, booleans as JSON `true` / `false`
(so an on/off sensor can be consumed as a binary sensor with
`payload_on: "true"`), and the `controls/...` state is JSON.

The control values are published so a client can mirror the plant state without
polling: that is what the Home Assistant bridge uses
([HOME_ASSISTANT.md](HOME_ASSISTANT.md)). The `pulse` topic exists for momentary
controls (the mixer's `pulse_open` / `pulse_close`): publish `5` and the simulator holds
the control for five seconds and releases it itself, which is exactly what a stateless
MQTT client such as an HA `button` needs.

```bash
docker compose exec mosquitto mosquitto_sub -t 'thermobench/#' -v
docker compose exec mosquitto mosquitto_pub \
  -t thermobench/my_house/control/boiler1/setpoint/set -m 58
docker compose exec mosquitto mosquitto_pub \
  -t thermobench/my_house/control/mixer1/pulse_open/pulse -m 5
curl -s $API/components/mixer1/sensors | jq '.sensors.position'   # valve moved open
```

A scenario with an `mqtt:` section additionally maps external topics onto its controls
and sensors — that is how controller apps talk to the plant
([SCENARIO.md](SCENARIO.md#mqtt--mapping-an-external-controllers-topics),
[CONTROLLERS.md](CONTROLLERS.md)).

## Controllers over REST

A controller that speaks REST instead of MQTT uses exactly the calls above, and can
announce itself to the runtime agent so the stack knows it is there:

```bash
RAPI=http://localhost:8090/rapi
curl -s -X POST $RAPI/apps/register -H 'Content-Type: application/json' \
     -d '{"name": "my_controller", "kind": "controller", "url": "http://10.0.0.5:8080"}'
curl -s $RAPI/apps | jq '.external'    # listed while the heartbeat is < 120 s old
```

## Everything `bin/tbctl` does, over the API

`bin/tbctl` is a convenience wrapper: every operation is one `curl` call, and the
runtime API is the only interface (no ssh, no rsync, no shared filesystem — you
create the tunnel). The complete mapping:

| `bin/tbctl …` | API |
|---|---|
| `status` | `GET /rapi/status` (containers + live simulator) and `GET /api/status` |
| `ps` | `GET /rapi/status` → `.stack.containers` |
| `install` | `POST /rapi/install` (build the images of the deployed apps) |
| `up` `start` | `POST /rapi/up` |
| `down` `stop` | `POST /rapi/down` (keeps the agent; `?all=1` tears down everything) |
| `restart` | `POST /rapi/restart` |
| `logs [svc] [n]` | `GET /rapi/logs?service=…&tail=…` |
| `test [args]` | `POST /rapi/test?args=…` (pytest inside the simulator container) |
| `refresh` | `POST /rapi/refresh` (re-download `TB_REPO`, rebuild, restart the deployed apps) |
| `push-api` | `POST /rapi/upload-tar` (+ `POST /rapi/restart`) |
| `api <path>` | the simulator itself: `GET /api/<path>` |
| `rapi <path>` | `GET /rapi/<path>` |
| `shot <url> <out>` | `GET /rapi/screenshot?url=…&full=0` (PNG body) |
| `routes` | `GET /rapi/edge?probe=1` (the single door, one route per Host name) |
| `apps` | `GET /rapi/apps` |
| `versions` | `GET /rapi/versions` (runtime version, per-app offered vs installed, `stale`) |
| `upgrade [app...]` | `POST /rapi/upgrade` (rebuild + recreate the apps whose `version` changed) |
| `admin` | `GET /rapi/admin` (the HTML page; its button is `POST /rapi/upgrade`) |
| `deploy [app...]` | `POST /rapi/deploy` |
| `app <name> deploy\|up\|down` | `POST /rapi/apps/<name>/deploy` · `/up` · `/down` |
| `ha status\|start\|onboard\|token\|scripts\|mcp\|run` | `GET /rapi/ha`, `POST /rapi/ha/start`, `/token`, `/onboard`, `GET /rapi/ha/scripts`, `POST /rapi/ha/scripts/<name>`, `GET /rapi/ha/mcp` |
| `docs` | `GET /api/guides`, `GET /api/openapi.json`, `GET /rapi/openapi.json`, this file |

Shell access to a container is **not** a tbctl command either: use
`POST /rapi/exec` `{"service": …, "cmd": …}` (debug only, allowlisted commands).
Installing the runtime in the first place and creating the tunnel are yours to do
before any of this exists.

Two details that only show up in practice:

* run `POST /rapi/install` before `POST /rapi/up` when images are missing (a new app);
  `up` starts what exists and does not build client-side contexts;
* `up`, `down` and `restart` never recreate the agent's own container, so the HTTP request
  you are waiting on always gets an answer.

### The smoke script

`bin/api-smoke.sh` does all of the above with plain `curl` and `jq`, checks every
response, and prints a pass/fail line per operation:

```bash
bin/api-smoke.sh              # reads, build, restart, simulation control, the door
bin/api-smoke.sh --full       # + POST /rapi/down then /rapi/up (whole stack cycle)
                              # the edge section is skipped when the door is not reachable
                              # forwarded; it prints "skip" instead of failing
bin/api-smoke.sh --list       # print the curl calls, run nothing

TB_SIM_URL=http://localhost:8090 TB_RUNTIME_URL=http://localhost:8090 bin/api-smoke.sh
```

It is idempotent — it cleans up the files it uploads, unregisters the controller it
registers, and starts the simulation again at the end — so it can be pointed at a stack
someone is using. It is also the fastest way to find out whether a runtime is healthy
after an update: it covers both APIs, the screenshot app, the controller apps and Home
Assistant, and it exits non-zero on the first failure.

```
$ bin/api-smoke.sh
[who is out there (tbctl status)]
  ok    runtime agent health
  ok    stack + simulator status
...
[Home Assistant (tbctl ha)]
  ok    app status
  ok    integration scripts
  ok    start the app
  ok    republish the bridge
  ok    MCP endpoint (token hidden)

51 passed, 0 failed
```

## Error shape

Every error is JSON with the same shape:

```json
{"ok": false, "error": "component 'pump9': unknown output port 'floww'"}
```
