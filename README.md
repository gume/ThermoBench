# ThermoBench

A home heating/cooling simulator for testing and demoing your own house setup.

- **L1 — simulation core** (`thermobench/`): a tick-based engine running a scenario of
  connected components (boiler, pump, three-way mixer, radiators, floor heating, AC
  unit, rooms). Web dashboard + REST API + optional MQTT.
- **L0 — runtime environment** (`install.sh`, `runtime/`, `bin/tbctl`, `apps/`): a
  minimal agent container on a headless host (one `curl | sh` command, docker only,
  no python on the host), everything confined to one service folder. The agent
  deploys the *apps* — simulator, MQTT, HeatpumpsN, Home Assistant, screenshots —
  through its own HTTP API, which your dev machine reaches through a tunnel.

Repo: https://github.com/gume/ThermoBench

New here? Start with [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md).

## Architecture

```
 dev machine (WSL)                    tunnel          target host (docker)
 ----------------------------------- -------------   ---------------------------------
 browser                                    8099 -->  edge (Caddy): one published port,
   http://sim.localhost:8099/                             the Host header picks the service
   http://api.localhost:8099/rapi/docs                    +-- api.localhost -> runtime agent
   http://ha.localhost:8099/                              +-- sim.localhost -> simulator
   ws://mqtt.localhost:8099/mqtt                          +-- ha.localhost  -> Home Assistant
                                                          +-- mqtt.localhost-> broker ws:9001
 bin/tbctl                                  8091 -->  runtime agent   /rapi/*
   deploy, apps, logs, test, routes         8081 -->  simulator       /api/*
   push-api (code as tar over HTTP)
```

One channel only: HTTP to the runtime API. `bin/tbctl` never uses ssh, rsync or a
shared filesystem — you create the tunnel, it does the calls. The `edge` app is the
optional single door in front of everything ([docs/EDGE.md](docs/EDGE.md)); the plain
ports stay available for `curl` and for `bin/tbctl`.

Everything on the target lives inside the service folder (the actual folder
`install.sh` runs from, e.g. `/opt/thermobench` — never the home root). Nothing is
installed on the host OS: docker builds the images and runs the containers, and the
runtime refuses to install without docker rather than improvising a python setup.

## Repository layout

```
├── install.sh                 # one-line installer for the target host (curl | sh)
├── Dockerfile                 # simulator image (python + deps, tests included)
├── docker-compose.yml         # the app stack (provided by the simulator app)
├── docker-entrypoint.sh       # container entrypoint (env-configured)
├── bin/tbctl                  # runtime manager (local + remote + tunnel workflows)
├── bin/api-smoke.sh           # end-to-end health check of both APIs (curl + jq only)
├── config/tb.env.example      # all runtime settings (copy to config/tb.env)
├── thermobench/               # L1 simulation core (python package)
│   ├── engine.py              #   tick loop, wiring, live mode, restart, history
│   ├── component.py           #   Component base, ports, controls/sensors/params, registry
│   ├── scenario.py            #   scenario YAML loading + validation
│   ├── api.py / server.py     #   REST API + dashboard server
│   ├── openapi.py             #   self-description: OpenAPI spec + scenario schema
│   ├── mqtt_bridge.py         #   optional MQTT publish/subscribe
│   ├── mqtt_map.py            #   scenario `mqtt:` mapping (external controller topics)
│   ├── cli.py                 #   headless runner
│   ├── components/            #   boiler, pump, mixer, radiator, floor, ac, room
│   └── static/                #   web dashboard (index.html, app.js, style.css)
├── runtime/                   # L0 runtime agent (management/deploy API, /rapi/*)
├── docker-compose.runtime.yml # the agent's own compose project (install.sh)
├── apps/                      # deployable apps: folder + app.json (+ compose fragment)
│   ├── simulator/             #   the core app's manifest (code lives at the root)
│   ├── mqtt/                  #   eclipse-mosquitto broker
│   ├── heatpumpsn/            #   ESP32 controller emulation
│   ├── homeassistant/         #   Home Assistant + the MQTT bridge
│   ├── control/               #   demo thermostat driving the boiler via REST
│   ├── screenshot/            #   headless-chromium screenshot service
│   └── edge/                  #   the single door: Caddy, one port, Host-based routing
├── scenarios/
│   ├── demo_house.yaml        #   two-room demo, all controls on the dashboard
│   └── heatpumpsn_house.yaml  #   three circuits driven by the HeatpumpsN app
├── tests/                     # pytest suite (runs on the remote host, see below)
└── docs/                      # GETTING_STARTED, SCENARIO, APPS, EDGE, CONTROLLERS, API
```

## Quick start (on a host with docker)

```bash
mkdir -p /opt/thermobench && cd /opt/thermobench
curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh
#   -> checks docker, installs the runtime agent only, API on :8091
bin/tbctl deploy          # fetch + build + start the default set (simulator + edge)
# through the door (forward 8099):  http://sim.localhost:8099/   http://api.localhost:8099/rapi/docs
# plain ports (forward 8081/8091):  http://localhost:8081/       http://localhost:8091/rapi/health
bin/tbctl apps            # what is available, what is deployed, what runs
bin/tbctl stop            # down/stop: stop the apps, the agent keeps running
```

From another machine: point `TB_RUNTIME_URL` at your tunnel
(`TB_RUNTIME_URL=http://localhost:8091 bin/tbctl deploy`) — `bin/tbctl` never runs
docker itself, it only calls the API.

Headless run without the web server:

```bash
python3 -m thermobench.cli --scenario scenarios/demo_house.yaml --steps 720 --set boiler1.setpoint=70
```

## Installing and connecting to the remote runtime

See [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) for the full walkthrough.
In short:

```bash
# 1. on the headless host (has docker), in a console of your own: pick a dedicated
#    folder and install INTO it (the installer uses the folder it runs from and
#    refuses the home root ~):
mkdir -p /opt/thermobench && cd /opt/thermobench
curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh
#    -> checks docker, copies only runtime/ + bin/tbctl + docs/, starts the agent
#       (:8091). Nothing else: no simulator, no git, no python on the host
#    -> if a default port is taken there, set TB_PORT/TB_RUNTIME_PORT in
#       /opt/thermobench/config/tb.env and run: bin/tbctl restart

# 2. open the tunnel. Two ports, two jobs: 8091 is the runtime API that bin/tbctl and
#    curl use (it exists before any app and cannot be replaced by the door), 8099 is
#    the edge, the one port a browser needs (it picks the service by Host name). The
#    API is unauthenticated, so keep the tunnel on localhost and never publish it:
ssh -N -L 8091:localhost:8091 -L 8099:localhost:8099 user@<remote-ip>
#    browser, through the door:
#       http://sim.localhost:8099/          dashboard
#       http://api.localhost:8099/rapi/docs runtime API
#       http://ha.localhost:8099/           Home Assistant
#       ws://mqtt.localhost:8099/mqtt       MQTT over WebSocket
#    (8090 is the agent inside its container and 80 is Caddy's: never forwarded.
#     The plain per-app ports 8081/8124 still exist if you prefer them:
#     ssh -N -L 8081:localhost:8081 -L 8124:localhost:8124 ...)

# 3. on the dev machine, point tbctl at that tunnel — this is the only channel
#    it ever uses (no ssh, no rsync):
echo 'TB_RUNTIME_URL=http://localhost:8091' >> config/tb.env
bin/tbctl deploy                      # fetch + build + start the default apps
bin/tbctl apps                        # what is deployed, what runs
bin/tbctl routes                      # the single door: one URL per service
curl -s http://localhost:8081/api/status        # or: http://api.localhost:8099/rapi/health
```

Everything the runtime manager does is one `/rapi/*` request, so anything that
speaks HTTP can drive the stack; `bin/tbctl` is just a thin wrapper.

Code transfer to the remote (none of these install anything on either host):

| method | command | notes |
|---|---|---|
| HTTP push through the tunnel (default workflow) | `bin/tbctl push-api` | tar.gz → `POST /rapi/upload-tar`, then restarts the stack. No git, no ssh needed |
| update from GitHub (remote is not a clone: the agent downloads the tarball) | `bin/tbctl refresh` | re-fetch app sources → rebuild → restart |

There is no ssh/rsync path: the runtime API is the only channel between the dev
machine and the target.

## Running the simulation

- Dashboard: `http://<host>:8081/` — auto-generated **scenario diagram** (SVG:
  boiler on top, one column per hydraulic circuit with forward/return lines,
  pumps, mixers, radiators, floor pipes, rooms and AC units, live values on the
  units), component cards with live sensors, control widgets (toggles, setpoints,
  mixer pulse buttons), editable internal params, temperature chart, connection
  list, Start/Stop/Restart/Step buttons.
- Live mode: `POST /api/sim/start` (background thread ticks every `tick_interval`
  real seconds, advancing `dt` sim-seconds; time scale = `dt/tick_interval`).
  Stop with `POST /api/sim/stop`. `POST /api/sim/restart` reloads the scenario file
  and resets state. `POST /api/sim/step {"steps": N, "dt": S}` advances manually.
- REST API (prefix `/api`): `status`, `sim/start|stop|restart|step`, `scenario` (GET, and
  POST to upload+activate a YAML/JSON document), `scenario/schema`, `component-types`,
  `connections`, `components`, `components/<id>` (+ `/sensors`, `/controls`,
  `/controls/<name>` POST, `/params`, `/params/<name>` GET/POST/PUT), `controls`
  (bulk POST), `sensors` (flat), `state`, `history`, `diagram` (layout JSON),
  `diagram.svg` (scenario schematic with live values), `openapi.json`, and the Swagger
  UI on `/docs`.
- MQTT (optional, `--mqtt-host` / enabled by the `mqtt` app):
  publish `{prefix}/{sim}/sensors/{comp}/{sensor}`, `{prefix}/{sim}/controls/{comp}/{ctrl}`
  and `{prefix}/{sim}/time`; a retained `{prefix}/{sim}/status` (`online`/`offline`, with a
  last-will) says whether the simulator is alive;
  subscribe `{prefix}/{sim}/control/{comp}/{ctrl}/set`,
  `{prefix}/{sim}/control/{comp}/{ctrl}/pulse` (drive a momentary control for N seconds,
  the simulator releases it), `.../param/{comp}/{p}/set`,
  `{prefix}/{sim}/sim/{start|stop|restart|step}`.
  A scenario's `mqtt:` section maps an external controller's own topics onto its
  controls and sensors ([docs/SCENARIO.md](docs/SCENARIO.md)).

### Scenario format

YAML file (see [scenarios/demo_house.yaml](scenarios/demo_house.yaml)):

```yaml
name: demo_house
time: {dt: 5, tick_interval: 1.0, max_dt: 10, history: 7200}
weather: {outdoor_temp: -2.0}          # default ambient for rooms
components:
  - id: boiler1
    type: boiler                        # type from the component registry
    params: {rated_power_kw: 24.0}      # internal tunables: get/set/monitor
    controls: {on: true, setpoint: 65.0}  # writable via API/MQTT/dashboard
connections:
  - {from: boiler1.supply_temp, to: mixer1.hot_temp}   # output -> input
  - {from: rad_living.heat_kw, to: living.heat_kw}      # fan-in: room sums heats
```

Each tick the engine feeds every input port from the previous tick's output
snapshot (parallel update), then calls `step(dt, inputs)` on every component.
Input ports declare how multiple connections merge: `sum` (e.g. room heat), `average`
(e.g. boiler return), `last`.

### Components (starter kit)

| type | controls | sensors | main params | ports |
|---|---|---|---|---|
| `boiler` | `on`, `heat_request`, `setpoint` | `supply_temp`, `tank_temp`, `burner_on`, `power_kw`, `energy_kwh` | `rated_power_kw`, `tank_l`, `hysteresis_c`, `max_temp_c` | in: `return_temp`, `flow`; out: `supply_temp` |
| `pump` | `on` | `flow`, `running`, `power_w`, `energy_kwh` | `rated_flow_lpm`, `ramp_s`, `power_w` | out: `flow` |
| `mixer` | `pulse_open`, `pulse_close` (momentary) | `position`, `supply_temp` | `pulse_rate`, `lag_s` | in: `hot_temp`, `cold_temp`; out: `supply_temp` |
| `radiator` | — | `heat_kw`, `return_temp`, `mean_temp` | `rated_power_kw`, `nominal_delta_t`, `exponent` | in: `supply_temp`, `flow`, `room_temp`; out: `return_temp`, `heat_kw` |
| `floor` | — | `heat_kw`, `slab_temp`, `return_temp` | `slab_capacity_kj_per_k`, `pipe_ua_w_per_k`, `floor_ua_w_per_k` | in: `supply_temp`, `flow`, `room_temp`; out: `return_temp`, `heat_kw` |
| `ac` | `on`, `mode` (`heat`/`off`), `setpoint` | `heat_kw`, `elec_kw`, `running`, `energy_kwh` | `rated_heat_kw`, `cop`, `hysteresis_c`, `lag_s` | in: `room_temp`; out: `heat_kw` |
| `room` | — (no thermostat, no controls) | `temperature`, `heat_in_kw`, `loss_kw` | `volume_m3`, `ua_w_per_k`, `internal_capacity_kj_per_k`, `outdoor_temp`, `solar_gain_kw` | in: `heat_kw` (sum), `outdoor_temp`; out: `temperature` |

The boiler has two switches, like the real thing: `on` is the master switch, `heat_request`
is the contact a thermostat or controller closes. While the boiler is on it regulates its
own burner inside the hysteresis band; losing `heat_request` only stops the burner and the
boiler stays on, while switching `on` off stops the burner for good (nothing regulates it).

Rooms are **passive**: a room has no controls at all — no thermostat, nothing to switch.
It integrates the heat its emitters deliver, loses heat through its envelope and reports
`temperature`. What decides heating is a controller app or, inside a room, the AC unit,
which carries the only in-room thermostat (`on`, `mode`, `setpoint` + hysteresis).

### Extending with your own components

```python
# mycomponents/heatpump.py
from thermobench.component import Component, FieldSpec, PortSpec, register

@register
class HeatPump(Component):
    type_name = "heatpump"
    controls = {"on": FieldSpec("bool", True), "setpoint": FieldSpec("number", 55.0, 5, 90, "°C")}
    sensors = {"supply_temp": FieldSpec("number", 20.0, unit="°C"), "cop": FieldSpec("number", 3.0)}
    params = {"rated_heat_kw": FieldSpec("number", 8.0, 0, 100, "kW")}
    input_ports = {"return_temp": PortSpec("input", "number", "°C", combine="average"),
                   "flow": PortSpec("input", "number", "L/min")}
    output_ports = {"supply_temp": PortSpec("output", "number", "°C")}

    def step(self, dt, inputs):
        # your physics here; read self._controls / self._params, write
        # self._sensors and self._outputs
        ...
```

Register it by importing the Python module that defines it before loading the scenario
(e.g. `import mycomponents.heatpump` in a small launcher, or add the import to
`thermobench/components/__init__.py`), then use `type: heatpump` in the scenario.
Unknown types and bad connections are rejected at load time with clear errors.

## Runtime API (`/rapi/*`, served by the runtime agent on port `TB_RUNTIME_PORT` = 8091)

Reachable on the target host directly, or from the dev machine through the tunnel
as `http://localhost:8091/rapi/...`. All file paths are confined to the service
folder (path traversal is rejected with 403).

| endpoint | description |
|---|---|
| `GET /rapi/health` | agent info, mode, service folder |
| `GET /rapi/status` | stack containers/processes + live simulator `/api/status` |
| `GET /rapi/edge` | the single door: one route per Host name; `?probe=1` asks the edge for each |
| `GET /rapi/logs?service=&tail=` | logs of a service (default simulator) |
| `POST /rapi/install` | build the docker images of the deployed apps; run it before `up` when an app or a dependency appeared |
| `POST /rapi/up` `·` `/rapi/down` `·` `/rapi/restart` | manage the stack: `down` stops the services but keeps the agent alive (`?all=1` tears down everything), `restart` recreates the services with current code/config (the agent excludes its own container) |
| `POST /rapi/exec` `{"service","cmd"}` | run a debug command inside a container |
| `POST /rapi/test?args=-q` | **run the pytest suite on the remote host** (inside the simulator container) |
| `POST /rapi/refresh` | git pull (optional path) + restart |
| `GET /rapi/files?path=` | list a folder in the service folder |
| `GET /rapi/file?path=&download=1` | read / download a file |
| `DELETE /rapi/file?path=` | delete a file inside the service folder (counterpart of `upload`) |
| `POST /rapi/upload?path=` | write one file (raw body) |
| `POST /rapi/upload-tar` | extract a tar/tar.gz of the code into the service folder; `?mirror=a,b` also deletes files of those directories that the archive lacks (used by `tbctl push-api`) |
| `POST /rapi/restart-agent` | bounce the agent container itself (after pushing `runtime/`); answers 202, then the caller polls `/rapi/health` |
| `GET /rapi/screenshot?url=&full=1` | screenshot of a page (needs the `screenshot` app); PNG also saved under `volumes/shots/` |
| `GET /rapi/apps` | available apps, deployed apps, container state, external registry |
| `POST /rapi/deploy` | deploy a set of apps (`{"apps": [...]}`, default `TB_APPS`) |
| `POST /rapi/apps/<name>/deploy` `·` `/up` `·` `/down` | fetch+build+start, start, stop one app |
| `POST /rapi/apps/register` | register/heartbeat an app running elsewhere (TTL 120 s) |
| `POST /rapi/apps/<name>/unregister` | drop it from the registry |
| `GET /rapi/ha` | Home Assistant app status (`?reveal=1` includes the token) |
| `POST /rapi/ha/start` | start the app containers (HA, the bridge, the broker) |
| `POST /rapi/ha/onboard` | create the HA owner user + a long-lived token, store it in `state/homeassistant.json` |
| `POST /rapi/ha/token` | adopt a token you created in the HA UI |
| `GET /rapi/ha/scripts` `·` `POST /rapi/ha/scripts/<name>` | integration scripts: `mqtt`, `bridge`, `heatpumpsn`, `mcp`, `onboard` |
| `GET /rapi/ha/mcp` | MCP endpoint for agents: transport, URL and token (`?reveal=0` hides it) |
| `GET /rapi/openapi.json` `·` `GET /rapi/docs` | this API as OpenAPI 3.0 / Swagger UI |

Dev-side shortcuts (all HTTP through your tunnel): `bin/tbctl rapi <path>`,
`bin/tbctl api <path>`, `bin/tbctl push-api`, `bin/tbctl shot <url> <out.png>`,
`bin/tbctl test`, `bin/tbctl apps`, `bin/tbctl deploy [app...]`,
`bin/tbctl ha <action>`, `bin/tbctl docs`.

## Documentation

Start at [docs/README.md](docs/README.md) — it is the index, with an "I want to …" table.
The guides themselves are served by the running simulator (`GET /api/guides`), so they
travel with the build:

| document | content |
|---|---|
| [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) | install the runtime on a headless host, tunnel in, run the first simulation |
| [docs/SIMULATION.md](docs/SIMULATION.md) | what starting a simulation means, start/stop/restart, live vs stepped, speed, history, logs |
| [docs/SCENARIO.md](docs/SCENARIO.md) | scenario file reference: components, ports, parameters, the `mqtt:` mapping, examples |
| [docs/APPS.md](docs/APPS.md) | apps: what exists, deploy/up/down, ports, volumes, extra repositories, refreshing from GitHub |
| [docs/EDGE.md](docs/EDGE.md) | one door: a single published port routed by Host name (`api.`, `sim.`, `ha.`, `mqtt.`), WebSocket MQTT, adding routes |
| [docs/CONTROLLERS.md](docs/CONTROLLERS.md) | controllers (apps of kind `controller`): lifecycle, HeatpumpsN, local vs remote, writing your own |
| [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md) | the Home Assistant app: onboarding and tokens over the API, the MQTT bridge, integration scripts, MCP, **customizing Home Assistant** |
| [docs/API.md](docs/API.md) | the REST API as a workflow: build a scenario, upload, run, drive it |

The API documents itself, always in sync with the running build:

| endpoint | content |
|---|---|
| `GET /docs` (`/api/docs`) | Swagger UI for the simulator API |
| `GET /api/openapi.json` | OpenAPI 3.0 document, quick start included |
| `GET /api/component-types` | every component type with controls, sensors, params, ports |
| `GET /api/scenario/schema` | JSON Schema for scenario files (+ the same type catalogue) |
| `GET /api/guides` `·` `/api/guides/<name>.md` | the guides above, as markdown |
| `GET /rapi/docs`, `/rapi/openapi.json` | the same for the runtime agent |

`bin/tbctl docs` prints all of these URLs for the current tunnel ports.

## Controller apps

A **controller** is an external brain that drives the plant through the simulator's
controls and sensors — it may run as a container next to the simulator or anywhere
else that can reach the same MQTT broker or REST API. Controllers may come and go,
and there can be several at once.

```bash
bin/tbctl apps                         # list apps: local containers + registered remotes
bin/tbctl app heatpumpsn up            # start it (compose profile "heatpumpsn")
bin/tbctl app heatpumpsn down
```

The first controller app is **HeatpumpsN** ([apps/heatpumpsn](apps/heatpumpsn)), an
emulation of the ESP32 firmware of the same name: it reads three temperatures, drives
the heater relay, three pump relays and the pulsed open/close motor of a three-way
mixer, and speaks the firmware's MQTT contract unchanged
(`heatpumpsn/controller/state/...`, `.../cmd/...`). The demo scenario
[scenarios/heatpumpsn_house.yaml](scenarios/heatpumpsn_house.yaml) has three circuits and
six rooms — three radiators in parallel on `pump1`, two on `pump2`, and a floor loop where
the mixer sits **before** the pump. The living room also has an `ac` air unit heating it
alongside `rad_living`, with its own thermostat and no link to the controller:

```bash
# on the runtime host: deploy the apps the controller needs
bin/tbctl deploy simulator mqtt heatpumpsn
# switch the simulator to the controller-driven scenario
curl -s -X POST "http://localhost:8081/api/scenario?run=1&save=1" \
     -H 'Content-Type: text/yaml' --data-binary @scenarios/heatpumpsn_house.yaml
```

Details, the full topic table and the list of emulated firmware rules:
[docs/CONTROLLERS.md](docs/CONTROLLERS.md).

## Apps (selective containers)

Deploy them on the target, e.g. `bin/tbctl deploy mqtt screenshot`,
then restart (`POST /rapi/restart` or `bin/tbctl restart`).

- **mqtt** — mosquitto broker on host port `TB_MQTT_PORT` (default 1884; 1883 is often
  already taken); the simulator then publishes sensors and subscribes to control
  topics automatically (service name `mosquitto`). If the target already runs an
  MQTT broker on the host (e.g. on 1883), skip this app and set
  `TB_MQTT_HOST=172.17.0.1` (docker bridge gateway = the host) in `config/tb.env`
  instead — the simulator will use the host's broker.
- **edge** — the single door ([docs/EDGE.md](docs/EDGE.md)): Caddy on one published port
  (`TB_EDGE_PORT`, default 8099) that picks the service by Host name — `api.`, `sim.`,
  `ha.` and `mqtt.` (WebSocket) — so one forwarded port serves every browser tab. The
  management port 8091 stays separate: that is what `bin/tbctl` uses. Deployed by
  default; inside the stack containers keep using service names.
- **control** — demo control logic: a thermostat that reads the room sensor and drives
  the boiler setpoint over the REST API.
- **homeassistant** — Home Assistant (latest release image) on host port `TB_HA_PORT`
  (default 8124; 8123 is often already taken by a host-level HA), config in
  `volumes/homeassistant/`, plus a bridge that mirrors every simulated sensor and
  control into HA over MQTT discovery. Onboarding, tokens and the integration scripts
  (MQTT, the HeatpumpsN blueprint, the bridge) are driven through `POST /rapi/ha/...`,
  and the `mcp` script turns the instance into a **Model Context Protocol** server with
  a generated token, so an agent can read and drive the plant —
  see [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md).
- **screenshot** — headless chromium service; powers `GET /rapi/screenshot` and
  `bin/tbctl shot`.

Extra apps can be separate git repos: list them in `TB_EXTRA_REPOS`; the agent
searches them when it needs an app source it does not have, and a folder in
`apps.d/<name>/` behaves like one in `apps/`. Full reference — deploy and lifecycle,
profiles, ports, volumes, writing your own app, refreshing from GitHub:
[docs/APPS.md](docs/APPS.md).

## Running the tests — on the remote host

The test suite is part of the simulator image (`tests/` + `pytest` are installed in
the image and bind-mounted), so tests run on the target, not on the dev machine:

```bash
bin/tbctl test                   # remote mode: POST /rapi/test, pytest in the container
bin/tbctl test "-q -k controller"   # extra args narrow the run
curl -s -X POST "http://localhost:8091/rapi/test?args=-q"   # same thing without tbctl
```

Expected: every test passing (`... passed, 0 failed`) — components, engine, scenario validation, REST API, MQTT mapping
and payloads, the HA bridge discovery contract, Home Assistant manager, controller
emulation, runtime agent (including route/OpenAPI parity), the runtime manager's
dispatch table and help text, and the diagram layout.

The API itself has a smoke test that needs no pytest and no ssh — plain `curl` and `jq`
against the two tunnel ports. Use it to check a runtime you just updated:

```bash
bin/api-smoke.sh            # 48 checks, exits non-zero on the first failure
bin/api-smoke.sh --full     # + down/up of the whole stack
bin/api-smoke.sh --list     # print the curl calls without running them
```

## Configuration reference (`config/tb.env`)

| var | default | meaning |
|---|---|---|
| `TB_RUNTIME_URL` | empty | runtime API base URL, e.g. `http://localhost:8091` through your tunnel. Set = remote mode (HTTP only); empty = manage this machine |
| `TB_SIM_URL` | `http://localhost:$TB_PORT` | where `tbctl api` / `tbctl shot` find the simulator |
| `TB_PORT` | 8081 | published port of the simulator dashboard/API (8080 is often taken — check `ss -tln` on the target) |
| `TB_RUNTIME_PORT` | 8091 | published port of the runtime agent (`/rapi/*`) — only needed if you forward the plain ports |
| `TB_EDGE_PORT` | 8099 | **the single door** (`apps/edge`): one published port for the whole stack — tunnel this one |
| `TB_EDGE_DOMAIN` | `localhost` | name suffix the edge routes on: `api.`, `sim.`, `ha.`, `mqtt.` + this |
| `TB_SCENARIO` | `scenarios/demo_house.yaml` | scenario file inside the folder |
| `TB_APPS` | `simulator` | apps `POST /rapi/deploy` deploys when the body names none |
| `TB_EXTRA_REPOS` | empty | extra app repositories searched for `apps/<name>/app.json` |
| `TB_MQTT_PORT` / `TB_HA_PORT` | 1884 / 8124 | app host ports (host-level services often use 1883/8123) |
| `TB_MQTT_HOST` | empty | broker for the simulator's MQTT bridge; `172.17.0.1` = the host's own broker |
| `TB_HA_IMAGE` | `ghcr.io/home-assistant/home-assistant:stable` | pin a Home Assistant release instead of following `stable` |
| `TZ` | `UTC` | time zone of the Home Assistant container |
| `TB_AUTOSTART` | `0` | `1` starts the live clock together with the container |
| `HPN_HA_STUB` / `HPN_FLOOR_SETPOINT` / `HPN_TICK_S` | 1 / 35 / 2 | HeatpumpsN app: emulate HA keep-alive, floor setpoint, control cycle |
| `TB_HOST_DIR` | set by `install.sh` | absolute path of the service folder; the agent mounts it under that name too, so `docker compose build` can read the sources |
| `TB_STACK_PROJECT` | `thermobench` | compose project of the app stack; containers are `<project>-<service>`. Only a second install on one host needs another value |
| `TB_RUNTIME_PROJECT` / `TB_AGENT_CONTAINER` | `thermobench-runtime` | compose project and container name of the agent itself |
| `TB_REPO` | github URL | used by `install.sh` and `refresh` |

## Safety / confinement

- The service folder is the only place files are read/written (runtime API paths
  are resolved and confined to it; `..` and absolute paths are rejected).
- Nothing is installed on any host OS: docker images contain every dependency, and
  a virtualenv is not used at all.
- The runtime agent manages docker via the mounted `/var/run/docker.sock` (docker
  mode only). Firewall `TB_RUNTIME_PORT` on the target; access it through the
  tunnel from the dev machine.
