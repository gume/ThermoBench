# Getting started: install the remote runtime, connect, run features

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

This walkthrough takes you from an empty headless host to a running simulation you
control from your dev machine (browser included), using only the HTTP tunnel —
no git, no scp, no ssh access from the tools.

You need:

- a headless target host with **docker** installed (you install the runtime there
  yourself, once, and you provide an IP plus a tunnel to it),
- this repo cloned on your dev machine (`git clone https://github.com/gume/ThermoBench.git`).

All commands from the dev machine run inside the repo folder unless noted.

---

## 1. Install the runtime on the target host

First check which ports are free on the target (its 8080, 8090, 1883, 8123, 8088,
8089, 8443 etc. may already be taken — the defaults below avoid them):

```bash
ss -tln                          # on the target, in whatever console you have there
```

Then create a **dedicated folder** there, cd into it, and run the one-liner. The
installer installs into the actual folder it runs from (it refuses to install into
the user home root `~`):

```bash
mkdir -p /opt/thermobench && cd /opt/thermobench
curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh
```

(Use any folder you like, e.g. `/srv/thermobench`. If it is not writable without
root, prefix with `sudo`. The folder is always the one the installer runs in —
there is no option to point it somewhere else, which is why you `cd` first.)

It is deliberately small. What it does:

1. **checks docker** — the daemon must be reachable and the compose plugin present.
   There is no python/venv fallback: the isolation comes from containers, so the
   installer stops here instead of improvising;
2. downloads the repository tarball and copies what the runtime needs into the
   folder: `runtime/`, `bin/tbctl`, `docker-compose.runtime.yml` and `docs/`. No
   simulator source, no git. Running it again is an upgrade: these paths are
   refreshed, `config/tb.env` is kept;
3. creates `config/tb.env`: `TB_HOST_DIR` (the absolute path of this folder),
   `TB_PORT` (the one published port, **8090** by default) and `TB_APPS`;
4. starts the agent — its own compose project, `thermobench-runtime`. The agent
   publishes **no** port; it listens on 8090 inside its container;
5. deploys `TB_APPS` (`simulator edge` by default) through that agent. The `edge`
   app is what publishes the port and routes the traffic, which is why it is part
   of every install: without it nothing outside could reach the API.

Nothing else runs yet. The other apps are deployed through that API in §5, so the
host only ever carries what you asked for.

> This is the only step that needs a shell on the target. From then on the runtime
> API is the whole interface — the tools never need ssh.

One install per host, by default. The installer refuses to run when the agent
container already belongs to another folder, instead of silently re-pointing it.
To run a second, independent stack next to the first, give it its own names and a
different port:

```bash
TB_RUNTIME_PROJECT=thermobench-runtime-2 TB_AGENT_CONTAINER=thermobench-runtime-2 \
TB_STACK_PROJECT=thermobench2 TB_PORT=8091 sh -s < install.sh
```

`bin/tbctl` picks that stack up through `TB_RUNTIME_URL`, so point it at
`http://localhost:8091` for that one.

> If 8090 is taken on the target, set `TB_PORT` in `<service-folder>/config/tb.env`
> and run the installer again (or `bin/tbctl restart` through the existing tunnel).

## 2. Connect: open the tunnel

One published port, so one forward:

```bash
ssh -N -L 8090:localhost:8090 user@<target-ip>
```

Then, on your machine:

```
http://localhost:8090/                dashboard and simulator REST API
http://localhost:8090/rapi/docs       runtime API (Swagger)
http://localhost:8090/api/docs        simulator API documentation
http://localhost:8090/mqtt            MQTT over WebSocket
http://ha.localhost:8090/             Home Assistant (once deployed)
```

Plain `localhost` is the whole door: `/rapi/*` is the runtime API, `/mqtt` the
broker's WebSocket, every other path is the simulator. No hosts file, no second
port, no per-app port — that is the entire access model.

The named routes are on the same port and exist for the services that cannot share
the path space (Home Assistant has its own root):

| route | what |
|---|---|
| `ha.<domain>:8090` | Home Assistant |
| `mqtt.<domain>:8090` | MQTT over WebSocket |
| `sim.<domain>:8090`, `api.<domain>:8090` | the simulator and the API under their own names |

`*.localhost` resolves to `127.0.0.1` in Chrome, Edge and Firefox. `curl` and
`getent` on Linux and WSL do **not** resolve it, so scripts use the plain port and
send the Host header only when they need a named route:

```bash
curl -s http://localhost:8090/rapi/health                        # the API
curl -s http://localhost:8090/api/status                         # the simulator
curl -s -H 'Host: ha.localhost' http://localhost:8090/manifest.json
```

A `502` means "that app is not deployed yet" (§5). Nothing on that port is
authenticated: keep the tunnel bound to localhost and never publish it.

You create the tunnel yourself; `bin/tbctl` never does. Point it at the tunnel once:

```bash
echo 'TB_RUNTIME_URL=http://localhost:8090' >> config/tb.env
```

Verify it through `localhost`:

```bash
curl -s http://localhost:8090/rapi/health        # runtime agent
curl -s http://localhost:8090/api/status         # simulator
bin/tbctl status                                 # combined stack + simulator status
```

## 3. Push your code to the runtime (no git needed)

```bash
bin/tbctl push-api
```

This tars the repo (excluding `.git`, `.venv`, runtime state) and POSTs it over
HTTP through the tunnel to `/rapi/upload-tar?mirror=...`, which extracts it into
the service folder on the target, deletes the files that exist only there inside
the mirrored directories, then restarts the stack. Watch the response:
`{"files_written": 80, "files_removed": [], "ok": true}`. Files deleted on your
side disappear on the target too, so a stale app cannot keep running.

Only `runtime/` needs more: it is a running process, so

```bash
bin/tbctl push-api --restart-agent     # push, restart the stack and the agent
bin/tbctl restart-agent                # just bounce the agent
```

That is the only way code travels. The one alternative is git, if the target has a
clone of its own:

```bash
git push origin <branch>                            # then through the tunnel:
curl -s -X POST http://localhost:8090/rapi/refresh  # git pull + restart on the target
```

## 4. Run the simulation

Open the dashboard in your Windows browser through the tunnel:

```
http://localhost:8090/
```

That is the simulator; the same page, no hosts file, no second port. Everything
below is the same port too.

Or drive it via the REST API:

```bash
curl -s -X POST http://localhost:8090/api/sim/start                 # live mode
curl -s http://localhost:8090/api/sensors                           # all sensor values
curl -s -X POST http://localhost:8090/api/sim/step -H 'Content-Type: application/json' -d '{"steps":720}'
curl -s http://localhost:8090/api/components/living/sensors
```

Things to try on the dashboard / API:

- look at the **Scenario** panel: the diagram is generated from the scenario file —
  boiler on top, one column per hydraulic circuit (forward + return lines), with
  pump, mixer, radiators/floor pipes and the room boxes, all showing live values.
  Raw SVG: `curl -s http://localhost:8090/api/diagram.svg`; layout JSON:
  `curl -s http://localhost:8090/api/diagram`

- toggle `boiler1.on` (master switch) or `boiler1.heat_request` (the burner's permission)
  and change `boiler1.setpoint` (e.g. 70 °C) — watch
  `boiler1.supply_temp` and room temperatures on the chart,
- hold the mixer `pulse_open` / `pulse_close` buttons — `mixer1.position` moves
  and `mixer1.supply_temp` follows (API: `POST /api/components/mixer1/controls/pulse_open {"value":true,"duration":2}`),
- turn `pump1.on` off — flow ramps to 0 and radiators stop emitting heat,
- `POST /api/sim/restart {"run":true}` — reloads the scenario file from disk and resets,
- read internal params: `GET /api/components/living/params`; change one:
  `PUT /api/components/living/params/ua_w_per_k {"value": 40}`.

## 5. Deploy the apps you need

The installer puts the agent and the edge (the door, so the one port has an owner)
on the host. Everything else is an app you deploy through that same API:

```bash
bin/tbctl deploy                      # the default set: simulator + edge (the door)
bin/tbctl deploy mqtt heatpumpsn      # a broker and the HeatpumpsN controller
bin/tbctl deploy homeassistant        # Home Assistant + its bridge (mqtt comes along)
bin/tbctl apps                        # what exists, what is deployed, what runs
bin/tbctl logs simulator 50           # container logs
```

Everything you deploy shows up on the same port, no extra forward: the dashboard
(`http://localhost:8090/`), the runtime API (`http://localhost:8090/rapi/docs`),
Home Assistant (`http://ha.localhost:8090/`) and so on. `bin/tbctl` keeps using the
one port; `bin/tbctl routes` shows the map and asks the door for each route. The
agent will not let you drop `edge` from the deployed set, and `down` leaves it
running — it is the door you would need to get back in.

Deploying fetches the app's source from GitHub into the service folder, builds its
image and starts it. Same thing with `curl`:

```bash
curl -s -X POST http://localhost:8090/rapi/deploy \
     -H 'Content-Type: application/json' -d '{"apps": ["simulator", "mqtt"]}'
curl -s http://localhost:8090/rapi/apps | jq '.deployed'
```

Which apps and how they lean on each other: [APPS.md](APPS.md).

- **`mqtt`**: our mosquitto broker. It publishes no port: containers use
  `mosquitto:1883` on the compose network, and a client uses the broker's WebSocket
  on the door — `ws://localhost:8090/mqtt` (or `mqtt.localhost:8090`). The
  simulator publishes `thermobench/demo_house/sensors/<comp>/<sensor>` every tick
  and accepts `thermobench/demo_house/control/<comp>/<ctrl>/set`. Try:
  `mosquitto_sub -L ws://localhost:8090/mqtt -t 'thermobench/demo_house/sensors/#' -v`
  - If the target already runs an MQTT broker of its own, skip this app and point
    the simulator at it with `TB_MQTT_HOST` in `config/tb.env`.
- **`screenshot`**: enables `bin/tbctl shot` (next step).
- **`homeassistant`**: Home Assistant, reached at `http://ha.localhost:8090/`
  through the door. It does not publish a port of its own.

## 6. Debug info, files and screenshots via the runtime API

```bash
bin/tbctl rapi status                                   # containers + sim status
bin/tbctl rapi "logs?service=simulator&tail=100"        # container logs
bin/tbctl rapi "files?path="                           # list service folder
bin/tbctl rapi "files?path=scenarios"
bin/tbctl rapi "file?path=scenarios/demo_house.yaml"    # read a file
bin/tbctl rapi "file?path=state/apps.json"              # deployed app set
curl -s -X DELETE "http://localhost:8090/rapi/file?path=scenarios/scratch.yaml"   # delete
curl -s -X POST http://localhost:8090/rapi/exec \
  -H 'Content-Type: application/json' \
  -d '{"service":"simulator","cmd":"python3 -c \"import thermobench; print(thermobench.__version__)\""}'
bin/tbctl shot http://localhost:8090/ dashboard.png    # screenshot via headless chromium
# (PNG is also stored on the target under <service-folder>/volumes/shots/)
```

## 7. Run the test suite on the remote host

Tests are built into the simulator image and run inside the remote container —
not on your dev machine:

```bash
bin/tbctl test                   # in remote mode: POST /rapi/test -> pytest in the container
# extra pytest arguments are appended (they narrow, they do not replace the suite):
bin/tbctl test "-q -k room_passive"
```

Expected tail of the output: `... passed, 0 failed` (the suite grows; what matters
is that nothing fails).

After an update, `bin/api-smoke.sh` is the faster health check: `curl` calls against
both APIs (stack, scenario build + upload, simulation control, MQTT, controller apps,
screenshots, Home Assistant, the single door), no pytest and no ssh. It cleans up after itself and exits
non-zero on the first failure — see [API.md](API.md#the-smoke-script).

## 8. Explore the self-documenting API

Everything the API knows about itself is served by the running build, so it can never go
stale:

```bash
bin/tbctl docs                    # prints every documentation URL for your tunnel ports
open http://localhost:8090/docs        # simulator Swagger UI, in the browser
open http://localhost:8090/rapi/docs   # the runtime API's Swagger UI
curl -s http://localhost:8090/api/openapi.json | jq '.info.description'
curl -s http://localhost:8090/api/component-types | jq '.types'
curl -s http://localhost:8090/api/scenario/schema | jq '.properties | keys'
curl -s http://localhost:8090/rapi/openapi.json | jq '.paths | keys'
```

The written guides ship with the build too, so the runtime answers with them before you
open the repository:

```bash
curl -s http://localhost:8090/api/guides | jq '.docs[] | {name, title}'
curl -s http://localhost:8090/api/guides/README.md       # the index ("I want to …")
```

Build a scenario of your own from the component catalogue, upload it and run it — the
whole loop in three calls:

```bash
curl -s -X POST "http://localhost:8090/api/scenario?run=1" \
     -H 'Content-Type: text/yaml' --data-binary @scenarios/demo_house.yaml | jq .components
curl -s http://localhost:8090/api/sensors | jq '.sensors | keys[0:5]'
curl -s -X POST http://localhost:8090/api/components/boiler1/controls/setpoint \
     -H 'Content-Type: application/json' -d '{"value": 62}'
```

More: [API.md](API.md) (the workflow as curl calls), [SCENARIO.md](SCENARIO.md) (the file
format), [SIMULATION.md](SIMULATION.md) (start/speed/history), [APPS.md](APPS.md) (what
runs where, and how versions work). The full index is [docs/README.md](README.md).

### The admin page

`bin/tbctl admin` prints the URL; it is one HTML page served by the runtime itself, on
the same port as everything else:

```bash
bin/tbctl admin                    # -> http://localhost:8090/rapi/admin
open http://localhost:8090/rapi/admin
```

| panel | shows |
|---|---|
| Runtime | the runtime's own version and branch, and for every app the version the code offers, the version installed, and whether it is stale |
| Apps | every app the host knows: running, installed but stopped, and **not installed** with an *install* button that fetches and builds it |
| Simulation | the live parameters of the running simulation |
| Containers | what is running in the stack right now |
| Events | what happened, with wall-clock and simulation time (`/api/history`) |
| Commands | every control and parameter write: component, target, previous value, new value, source (`rest`, `mqtt`, …), duration (`/api/commands`) |
| *Upgrade stale apps* | the button that runs `POST /rapi/upgrade` |

It polls every few seconds, needs no build step and no CDN, so it also works behind your
tunnel with no network from the host. Same data over the API when you want it in a
script: `GET /rapi/versions`, `GET /rapi/apps`, `GET /rapi/status`, `GET /api/history`,
`GET /api/commands`.

## 9. Run a controller app against the simulation

The HeatpumpsN controller drives the boiler, three pumps and a pulsed mixer over MQTT.
It needs the `mqtt` and `heatpumpsn` apps and the three-circuit scenario:

```bash
# from the dev machine, through the tunnel: deploy the broker and the controller
bin/tbctl deploy mqtt heatpumpsn           # builds mosquitto + the controller image
curl -s -X POST "http://localhost:8090/api/scenario?run=1&save=1" \
     -H 'Content-Type: text/yaml' --data-binary @scenarios/heatpumpsn_house.yaml | jq .name
bin/tbctl apps                             # heatpumpsn: deployed, running
bin/tbctl app heatpumpsn up                # if you stopped it
bin/tbctl rapi "logs?service=heatpumpsn&tail=20"
curl -s http://localhost:8090/api/sensors | jq '.sensors | with_entries(select(
       .key | test("burner_on|mixer1.position|mixer1.supply_temp|bathroom.temperature")))'
```

Expect: heater off for the first ~180 s (anti-short-cycle), then pumps on, the mixer
opens through a 30 s flush and tracks the 35 °C floor setpoint, the rooms warm up.

## 10. Put it in Home Assistant

Home Assistant is an app too. It runs next to the simulator, and a bridge turns every
simulated sensor and control into an HA entity.

```bash
# from the dev machine: the app comes with mqtt (the bridge and discovery need it),
# the latest HA image is pulled on the first start
bin/tbctl ha start                          # deploy + start + wire (owner, MQTT, entities)
bin/tbctl ha status                         # reachable, onboarded, token_valid
```

`ha start` is the whole setup: it creates the owner `thermobench` with a long-lived
token, adds the MQTT integration (without it Home Assistant silently drops every
discovery message), pushes the simulator entities and publishes the HeatpumpsN
controller entities. The steps are idempotent and reported in its answer; re-run them
explicitly only if you want to:

```bash
bin/tbctl ha run wire                       # the same chain again
bin/tbctl ha run mqtt '{"broker":"mosquitto","port":1883}'
bin/tbctl ha run bridge                     # also runs every 10 s on its own
```

Open <http://ha.localhost:8090/> — same tunnel, the door routes it. The
device **ThermoBench heatpumpsn_house** has 19
components (72 entities): room temperatures, boiler/radiator/floor/AC values as sensors,
the boiler, pump, mixer and AC controls as `switch`/`number`/`button` entities. The
boiler has two switches: `switch.thermobench_heatpumpsn_house_boiler1_on` (master, on the
whole run) and `…_boiler1_heat_request` (the one the controller's relay drives, so only
the burner cycles).
`binary_sensor.thermobench_heatpumpsn_house_ac_living_running` shows the living room air
unit cutting in and out on its own thermostat:

```bash
curl -s http://localhost:8090/api/components/boiler1/controls   # -> {"on": true, "heat_request": ..., "setpoint": 60}
curl -s http://localhost:8090/api/components/ac_living/sensors  # -> {"heat_kw": 3.1, ...}
```

Finally the HeatpumpsN Home Assistant files (blueprint from
<https://github.com/gume/HeatpumpsN> + entities for the controller's own topics). The
entities are already there — the bridge publishes the controller's nineteen entities
(three circuits, the probes, the mixer, the setpoint, the diagnostics) as soon as the
controller answers on `heatpumpsn/controller/status`:

```bash
bin/tbctl ha run heatpumpsn                 # only the blueprint + a republish, if you want it by hand
```

then Settings → Automations → Blueprints → *HeatpumpsN heating keep-alive* → create one
automation per heating switch (interval 120 s). From now on Home Assistant is what keeps
the demand alive, so set `HPN_HA_STUB=0` for the controller app and restart it.

Last, turn the instance into an **MCP server** so an agent can read and drive the plant:

```bash
bin/tbctl ha run mcp
# -> {"url": "http://ha.localhost:8090/api/mcp", "transport": "streamable-http",
#     "token": "eyJ...", "check": {"ok": true, "tools": 21, ...}}
```

Add that URL and token to your MCP client (header `Authorization: Bearer <token>`), or
fetch them again any time with `bin/tbctl ha mcp`.

Details, the token model and every script: [HOME_ASSISTANT.md](HOME_ASSISTANT.md).
Making the instance yours — dashboards, automations, editing `configuration.yaml` without
sudo, themes, `/local/` files, pinning the image:
[HOME_ASSISTANT.md § Customizing Home Assistant](HOME_ASSISTANT.md#customizing-home-assistant).

## 11. Stop / clean up

```bash
bin/tbctl app heatpumpsn down                   # stop one app (the door stays up)
curl -s -X POST http://localhost:8090/rapi/down # stop the stack; agent and edge keep running
# start again later:
curl -s -X POST http://localhost:8090/rapi/up
```

`down` deliberately leaves the `edge` running: it is the only way back in. To stop
everything, use the host (the agent and the edge are two compose projects):
`docker compose -p thermobench down` and `docker compose -p thermobench-runtime down`.

On the target you can also use `cd <service-folder> && bin/tbctl {status|logs|restart|down}`.

---

### Troubleshooting

- `curl localhost:8090` fails → the tunnel is not up, or `TB_PORT` on the target is
  not 8090 (check `<service-folder>/config/tb.env`, `ss -tln` shows the real port).
- port conflict on the target → set `TB_PORT` in `config/tb.env` and run
  `bin/tbctl restart`; the door is the only container that publishes a port.
- simulator unhealthy → `bin/tbctl rapi "logs?service=simulator&tail=50"` and
  `bin/tbctl rapi status`.
- code push didn't take effect → `push-api` restarts the stack; verify with
  `bin/tbctl rapi "file?path=thermobench/__init__.py"` or `bin/tbctl rapi status`.
- scenario errors → reported at container start; read them via
  `bin/tbctl rapi "logs?service=simulator&tail=50"`, fix the YAML in `scenarios/`,
  then `bin/tbctl push-api` again (the scenario is bind-mounted, so
  `POST /api/sim/restart` alone also reloads it without a stack restart).
- installer refuses to run → you ran it from the user home root; `cd` to a dedicated
  folder first or set `TB_HOME`.
