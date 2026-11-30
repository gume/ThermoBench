# Controllers (a kind of app)

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

The simulator only models the plant. The **brains** that drive it are separate: a
controller reads sensors, decides, and writes controls. In ThermoBench those are called
**apps** of kind `controller` — a container here, or a process on another
machine that reaches the same broker or API.

They are deliberately loosely coupled:

| | |
|---|---|
| **may come and go** | start and stop one without touching the simulator; the plant keeps running with whatever control values were last written |
| **there can be several** | e.g. a heating controller and a ventilation controller on the same scenario |
| **local or remote** | a container in this compose project, or a process on another machine that reaches the same MQTT broker or REST API |
| **transport agnostic** | MQTT (recommended for control loops) or REST (fine for slow setpoints) |

Two pieces make that work:

1. **The control contract of the scenario** — every component exposes controls and
   sensors (`GET /api/components/<id>`), so a controller can be written against the
   plant description rather than the plant code.
2. **The scenario `mqtt:` mapping** — it translates between the simulator's generic
   topics and the controller's own topic contract, so the controller speaks what its
   firmware always spoke ([SCENARIO.md](SCENARIO.md#mqtt--mapping-an-external-controllers-topics)).

## Lifecycle

```bash
bin/tbctl apps                         # every app with its kind and state
bin/tbctl app heatpumpsn deploy        # fetch, build and start it (mqtt comes along)
bin/tbctl app heatpumpsn up            # docker compose --profile heatpumpsn up -d
bin/tbctl app heatpumpsn down          # docker compose stop heatpumpsn
```

Under the hood:

| endpoint | effect |
|---|---|
| `GET /rapi/apps` | local entries from `apps/<name>/app.json` + container state, plus the remote registry |
| `POST /rapi/apps/<name>/up` | `docker compose --profile <profile> up -d --no-deps <service>` |
| `POST /rapi/apps/<name>/down` | `docker compose stop <service>` |
| `POST /rapi/apps/register` | add/refresh an external controller (heartbeat, TTL 120 s) |
| `POST /rapi/apps/<name>/unregister` | remove it from the registry |

A local controller is an app like any other: a folder with an `app.json`, its code
and a compose fragment (see [APPS.md](APPS.md#writing-your-own-app)).

```
apps/heatpumpsn/
  app.json            # name, kind: controller, services, depends_on, description
  docker-compose.yml  # the service, profile "heatpumpsn"
  controller.py       # the controller
  Dockerfile
```

```json
{"name": "heatpumpsn", "kind": "controller", "profile": "heatpumpsn",
 "compose": "apps/heatpumpsn/docker-compose.yml",
 "services": ["heatpumpsn"], "depends_on": ["mqtt"],
 "description": "heater, pump and mixer relays over MQTT",
 "scenario": "scenarios/heatpumpsn_house.yaml"}
```

`kind: controller` is a label, not a mechanism: it says this app is a brain, which is
what `bin/tbctl apps` prints. It gets its own compose profile, so `bin/tbctl app
heatpumpsn up` starts just that container.

## A controller that runs elsewhere

Any machine that can reach the broker (or the API) can host a controller:

```bash
# on the controller host: speak MQTT — mosquitto:1883 inside the stack, or
# ws://mqtt.<domain>:8090/mqtt from outside (EDGE.md) — or REST against the API
# through the tunnel: http://localhost:8090/api, or the door with a Host header
# register it so the stack knows it is there, and refresh the heartbeat every minute
curl -s -X POST http://localhost:8090/rapi/apps/register \
     -H 'Content-Type: application/json' \
     -d '{"name": "heatpumpsn-remote", "kind": "mqtt",
          "url": "http://10.0.0.20:8080", "mqtt_prefix": "heatpumpsn/controller"}'
```

Entries disappear from `/rapi/apps` once their heartbeat is older than 120 s; no
cleanup job is needed and a controller can leave and come back freely.

## Writing a controller

Minimal REST controller — poll one sensor, write one control:

```python
import time, urllib.request, json

API = "http://localhost:8090/api"

def get(path):
    with urllib.request.urlopen(API + path, timeout=5) as r:
        return json.load(r)

def post(path, body):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)

while True:
    room = get("/components/bathroom/sensors")["sensors"]["temperature"]
    # heat_request, not `on`: the boiler stays on and this only lets its burner fire
    post("/components/boiler1/controls/heat_request", {"value": room < 21.5})
    time.sleep(10)
```

Rules of thumb:

* use MQTT for anything faster than a few seconds — REST polling at 1 Hz over a tunnel
  is wasteful, MQTT is push;
* write *controls* (`on`, `setpoint`, `pulse_open`), never *params*: params are tuning,
  not a contract, and they are not mapped over MQTT by the scenario;
* momentary controls (the mixer's pulses) are meant to be held true while the actuator
  should move and false otherwise; over REST `duration` auto-releases them;
* re-read the sensor topic / endpoint after a scenario switch — component ids come from
  the scenario.

## HeatpumpsN

`apps/heatpumpsn` emulates the ESP32 firmware in `~/Work/HeatpumpsN`
([github.com/gume/HeatpumpsN](https://github.com/gume/HeatpumpsN)). The point is to run
the real control logic against the simulated plant: same MQTT contract, same rules,
mocked hardware.

### What it controls

Rooms in the simulator have no thermostats: nothing in the plant reacts to a room
temperature on its own. The controller is what turns a temperature reading into heating, and the
floor temperature it chases is its own `floor_setpoint` (35 °C), not a room setpoint.

| output | topic (retained) | meaning |
|---|---|---|
| heater relay | `state/heater_physical` | boiler heat request (`boiler1.heat_request`) |
| pump rad1 | `state/pump_1_physical` | radiator loop 1 |
| pump rad2 | `state/pump_2_physical` | radiator loop 2 |
| pump floor | `state/floor_pump_physical` | floor loop |
| mixer motor | `state/mixer_open` / `state/mixer_close` | pulsed open/close (*extension topic*, see below) |
| position | `state/mixer_position` | dead-reckoned opening in % |

The heater relay is the boiler's **heat request**, not its master switch: the boiler stays
on the whole run and cycles its own burner inside the hysteresis band around `setpoint`,
while the relay decides whether the burner may fire at all. The pump relays behave the same
way the firmware means them — the plant's pumps follow them directly.

Inputs (in the real device: three DS18B20 probes; here MQTT):

| input | topic | meaning |
|---|---|---|
| before the mixer | `sim/temp_boiler` | boiler flow temperature |
| after the mixer | `sim/temp_mix` | mixed floor forward temperature |
| floor return | `sim/temp_return` | floor loop return |

Commands from Home Assistant (unchanged from the firmware):

| topic | payload |
|---|---|
| `cmd/heating_loop_1`, `cmd/heating_loop_2`, `cmd/floor_heating` | `ON`/`OFF`/`1`/`0`/`true`/`false`, repeated as keep-alive |
| `cmd/floor_setpoint` | 15…50 °C, snapped to 0.5 K |

Plus the firmware's read-only state topics (`state/heating_loop_*`,
`state/floor_heating`, `state/temp_*`, `state/floor_setpoint`,
`state/system_error_code`, `state/mixer_pos_age`, `state/integrator`, `state/flush_state`,
`state/divergence`, `status` = `online`/`offline` via LWT).

### Emulated logic

Ported 1:1 from `firmware/src/l1_safety.cpp` and `l2_control.cpp`:

| rule | behaviour |
|---|---|
| demand keep-alive | a repeated ON refreshes the demand; unrefreshed for 600 s → demand dropped (error 1101), raw intent kept so the next ON re-arms instantly |
| pump after-run | a circuit whose demand ends keeps its pump for 300 s; the heater never follows the after-run |
| warm-up flush | floor demand starting on an idle pump → 30 s flush with the mixer capped at 20 % |
| delta-T collapse | forward at setpoint, ΔT < 2 K for 60 s → floor paused 900 s |
| long pause | heater requested but no pump running for 600 s → heater off |
| soft overshoot | forward ≥ setpoint + 3 K → latch, mixer to 40 %; recover at setpoint − 1 K |
| mixer loop | feedforward `(sp − 6.75 + rad_coupling·rad − 0.87·ret) / (0.47·boiler − 0.87·ret)` + PI (`kp 0.5`, `ki 0.02`, integrator clamped ±0.35, decayed ×0.98 while gated) on the 120 s-predicted forward temperature |
| deadband hold | error within 2 K → hold the current position instead of chasing the model |
| rate limit | target moves at most 10 % per tick; opening clamped to [40 %, 85 %] during normal control |
| valve servo | dead-reckoned position, 145 s full stroke, position deadband 0.02, motor stops at the target/limits |
| anti-short-cycle | heater does not restart within 180 s of stopping |

Not emulated (hardware supervision that has no meaning here): pump current
plausibility, relay-weld detection, encoder resync/homing, the MPC path, DHW inference.

Two deliberate deviations, both documented:

* **sensor inputs arrive on MQTT** (`sim/temp_*`) because there are no probes;
* **`state/mixer_open` / `state/mixer_close` exist** so the pulsed motor is visible to
  the plant. The firmware has no such state topic (the relays are internal); it
  publishes `state/mixer_position` only.

The emulation also has an optional **HA stub** (`HPN_HA_STUB=1`, default on): Home
Assistant normally publishes retained `ON` commands every ~5 minutes to keep the
circuits alive, so with no HA in the stack the stub sends those keep-alives itself. Set
`HPN_HA_STUB=0` when a real HA (or your own publisher) drives the controller.

### Start the HeatpumpsN controller

Four commands, from the runtime host's service folder (or through the tunnel with the
`curl` equivalents):

```bash
# 1. once per host: deploy the apps (mqtt comes along as a dependency)
bin/tbctl deploy simulator mqtt heatpumpsn

# 2. load the scenario it is written for
curl -s -X POST "http://localhost:8090/api/scenario?run=1&save=1" \
     -H 'Content-Type: text/yaml' --data-binary @scenarios/heatpumpsn_house.yaml

# 3. (re)start it after the scenario switch; it retries until the broker answers
bin/tbctl app heatpumpsn up

# 4. check that it is alive and driving the plant
bin/tbctl apps | jq '.apps[] | {name, deployed, state}'
curl -s http://localhost:8090/api/components/boiler1/controls | jq '.controls'
curl -s http://localhost:8090/api/sensors | jq '.sensors["boiler1.burner_on"]'
```

`POST /rapi/apps/heatpumpsn/deploy` is the same thing over HTTP, and
`bin/tbctl app heatpumpsn down` (`POST …/down`) stops it — the plant keeps running with
the last control values, which is exactly what "apps may come and go" means.

Settings, all optional, in `config/tb.env` on the runtime host:

| variable | default | meaning |
|---|---|---|
| `HPN_HA_STUB` | `1` | emulate Home Assistant's keep-alive ON repetitions; set `0` once real HA automations do it |
| `HPN_FLOOR_SETPOINT` | `35` | floor forward temperature the controller chases (°C) |
| `HPN_TICK_S` | `2` | wall-clock seconds per control cycle |
| `MQTT_HOST` / `MQTT_PORT` | `mosquitto` / `1883` | broker, by compose service name |

The controller has no host port and no dependency on the broker container: it retries until it
can connect, so it also works against a broker on another machine.

### Seeing it in Home Assistant

The controller only speaks its MQTT contract; Home Assistant needs discovery configs to
show anything. The bridge publishes them by itself: once `heatpumpsn/controller/status`
says `online`, nineteen entities appear on one **HeatpumpsN Controller** device —
three circuit switches (`cmd/heating_loop_1|2`, `cmd/floor_heating`), the three probes,
mixer position/target/integrator/divergence, floor setpoint (also writable), the
warm-up flush state, error code, and running flags for the three pumps and the heater.
They are retained, so they survive a Home Assistant restart.

| where | what |
|---|---|
| bridge | publishes the entities; `HPN_ENTITIES=0` turns that off (when the real firmware publishes its own) |
| runtime | `POST /rapi/ha/scripts/heatpumpsn` does the same on demand and installs the keep-alive blueprint |
| Home Assistant | the device is only created while the controller is online, so a stack without it shows no dead device |

The keep-alive blueprint (`heating_keepalive.yaml`) is what repeats the circuit `ON`
commands every few minutes; with it in place set `HPN_HA_STUB=0` so the controller stops
emulating Home Assistant itself.

### Running the demo

The demo scenario `scenarios/heatpumpsn_house.yaml` is built for it — six rooms on three
circuits, with the radiators of a circuit in parallel on that circuit's pump:

```
boiler1 ──┬─ pump1 → radiator → living room          (circuit rad1)
          │        → radiator → kitchen               + ac_living (air)
          │        → radiator → hall
          ├─ pump2 → radiator → bedroom              (circuit rad2)
          │        → radiator → office
          └─ mixer1 → pump3 → floor pipes → bathroom (circuit floor, mixer before pump)
```

`ac_living` is a reverse-cycle air unit that heats the living room in parallel with
`rad_living`: it is not on the water side, HeatpumpsN never sees it, and it runs its own
thermostat (`on`, `mode`, `setpoint`). Its heat adds to the radiator's, which is why the
living room ends up warmer than the rooms the controller regulates — useful when you want
to see that the controller is not the only source of heat.

```bash
# on the runtime host
bin/tbctl deploy simulator mqtt heatpumpsn
curl -s -X POST "http://localhost:8090/api/scenario?run=1&save=1" \
     -H 'Content-Type: text/yaml' --data-binary @scenarios/heatpumpsn_house.yaml
bin/tbctl app heatpumpsn up

# watch the plant follow the controller
curl -s http://localhost:8090/api/sensors | jq '{boiler: .sensors["boiler1.burner_on"],
       pos: .sensors["mixer1.position"], fwd: .sensors["mixer1.supply_temp"],
       bath: .sensors["bathroom.temperature"]}'
docker compose logs -f heatpumpsn
docker compose exec mosquitto mosquitto_sub -t 'heatpumpsn/#' -v
```

What you should see: the heater stays off for the first ~180 s (anti-short-cycle), then
the pumps run and the floor circuit opens through a 30 s flush, the mixer tracks the
35 °C floor setpoint, and the rooms warm up. Turn a circuit off
(`mosquitto_pub -t heatpumpsn/controller/cmd/heating_loop_1 -m OFF`) and its pump keeps
running for 300 s while the heater follows the remaining demands.

Timing note: the demo runs at 1x (`dt 2` / `tick_interval 2`), so the controller's
wall-clock timers and the simulated valve/plant share one clock. If you accelerate the
scenario (e.g. `tick_interval 0.5` = 4x), the controller keeps thinking in real seconds
and its valve dead-reckoning drifts from the simulated valve; the closed loop keeps
working because it controls on measured temperature, but positions and the flush/after-run
windows no longer line up.

### Porting another controller

1. create `apps/<name>/` with an `app.json` (`kind: controller`), your code and a
   `Dockerfile`;
2. add a compose fragment with its own profile (and the `thermobench.app` label if you
   want it in `docker ps` filters);
3. describe its topics in the scenario `mqtt:` section (or use the generic topics);
4. `bin/tbctl app <name> up`.
