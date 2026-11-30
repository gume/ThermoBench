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
2. downloads the repository tarball and copies **only** what the agent needs into
   the folder: `runtime/`, `bin/tbctl`, `docker-compose.runtime.yml` and `docs/`.
   No simulator, no app source, no git;
3. creates `config/tb.env`: `TB_HOST_DIR` (the absolute path of this folder —
   the agent mounts it under the same name so `docker compose build` can read the
   sources), the ports and `TB_APPS` (edit them there);
4. starts the agent — its own compose project, `thermobench-runtime`:
   - runtime API (`/rapi/*`) on host port **8091** (`TB_RUNTIME_PORT`).

Nothing else runs yet. The simulator and the other apps are deployed through that
API in §5, so the host only ever carries what you asked for.

> This is the only step that needs a shell on the target. From then on the runtime
> API is the whole interface — the tools never need ssh.

One install per host, by default. The installer refuses to run when the agent
container already belongs to another folder, instead of silently re-pointing it.
To really run a second, independent stack next to the first, give it its own
names and ports:

```bash
TB_RUNTIME_PROJECT=thermobench-runtime-2 TB_AGENT_CONTAINER=thermobench-runtime-2 \
TB_STACK_PROJECT=thermobench2 TB_RUNTIME_PORT=8092 TB_PORT=8082 sh -s < install.sh
```

Each value names one thing: the agent's compose project and container, the app
stack's compose project (containers become `thermobench2-simulator`, ...) and the
two published ports. `bin/tbctl` picks the stack up through `TB_RUNTIME_URL`, so
point it at `http://localhost:8092` for that one.

> If a default port is taken on the target, set `TB_PORT` / `TB_RUNTIME_PORT` in
> `<service-folder>/config/tb.env` and run `bin/tbctl restart` there.

## 2. Connect: open the tunnel

Two published ports matter, and they have different jobs:

| port | who uses it | what it is |
|---|---|---|
| **8091** (`TB_RUNTIME_PORT`) | `bin/tbctl`, `curl` | the runtime API (`/rapi/*`): deploy, logs, tests, code push. The only way in before anything is deployed |
| **8099** (`TB_EDGE_PORT`) | your browser | the `edge` app: one port in front of dashboard, runtime API, Home Assistant and MQTT-over-WebSocket, picked by Host name |

The agent listens on **8090** and Caddy on **80** *inside* their containers; those
are never forwarded. So forward two ports, not one per service:

```bash
ssh -N -L 8091:localhost:8091 -L 8099:localhost:8099 user@<target-ip>
```

If you only want to *look* at the stack, 8099 alone is enough — but only after the
apps are deployed (§5): before that nothing answers there, and `bin/tbctl deploy`
itself needs 8091. That is why the management port stays in the picture even
though the browser never needs it.

Through the door:

```
http://sim.localhost:8099/            dashboard
http://api.localhost:8099/rapi/docs   runtime API (Swagger) — the same API as 8091
http://ha.localhost:8099/             Home Assistant
ws://mqtt.localhost:8099/mqtt         MQTT over WebSocket
```

`*.localhost` resolves to `127.0.0.1` in Chrome, Edge and Firefox; other browsers
need the four names in their hosts file (see [EDGE.md](EDGE.md)). The edge routes
only to apps that are deployed — a `502` means "that app is not up".

The per-app ports (`8081` simulator, `8124` Home Assistant) are still published and
are what the `curl` examples of these guides use:

```bash
ssh -N -L 8081:localhost:8081 -L 8124:localhost:8124 user@<target-ip>
```

Which one to use depends on the client, and this holds for every page here:

| from | use | why |
|---|---|---|
| a browser | `http://sim.localhost:8099` (and the other names) | browsers resolve `*.localhost` to `127.0.0.1` on their own |
| `curl`, scripts, `bin/tbctl` | `http://localhost:8091` (API) or `:8081` (simulator) | `curl`/`getent` on Linux and WSL do **not** resolve `*.localhost` |

With only the door forwarded, `curl` still works — pass the Host header:

```bash
curl -s -H 'Host: sim.localhost' http://localhost:8099/api/status
curl -s -H 'Host: api.localhost' http://localhost:8099/rapi/health
```

Port 8081 answers once the simulator app is deployed (§5); the runtime API on 8091
is there from the start. Both are unauthenticated — keep the tunnel on localhost.

You create this tunnel yourself; tbctl does not. The runtime API is
unauthenticated, so keep the tunnel bound to localhost and never publish the agent
port. Keep the tunnel running in a terminal, then point tbctl at it:

```bash
echo 'TB_RUNTIME_URL=http://localhost:8091' >> config/tb.env   # once, on the dev machine
```

Verify both endpoints through `localhost`:

```bash
curl -s http://localhost:8091/rapi/health        # runtime agent
curl -s http://localhost:8081/api/status         # simulator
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
curl -s -X POST http://localhost:8091/rapi/refresh  # git pull + restart on the target
```

## 4. Run the simulation

Open the dashboard in your Windows browser through the tunnel:

```
http://sim.localhost:8099/
```

(If you forwarded the plain ports instead: `http://localhost:8081/` — same page.)

Or drive it via the REST API:

```bash
curl -s -X POST http://localhost:8081/api/sim/start                 # live mode
curl -s http://localhost:8081/api/sensors                           # all sensor values
curl -s -X POST http://localhost:8081/api/sim/step -H 'Content-Type: application/json' -d '{"steps":720}'
curl -s http://localhost:8081/api/components/living/sensors
```

Things to try on the dashboard / API:

- look at the **Scenario** panel: the diagram is generated from the scenario file —
  boiler on top, one column per hydraulic circuit (forward + return lines), with
  pump, mixer, radiators/floor pipes and the room boxes, all showing live values.
  Raw SVG: `curl -s http://localhost:8081/api/diagram.svg`; layout JSON:
  `curl -s http://localhost:8081/api/diagram`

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

The installer only puts the runtime agent on the host. Everything else is an app
you deploy through that same API — the simulator first, then whatever you need:

```bash
bin/tbctl deploy                      # the default set: simulator + edge (the door)
bin/tbctl deploy mqtt heatpumpsn      # a broker and the HeatpumpsN controller
bin/tbctl deploy homeassistant        # Home Assistant + its bridge (mqtt comes along)
bin/tbctl apps                        # what exists, what is deployed, what runs
bin/tbctl logs simulator 50           # container logs
```

`edge` comes first: from then on one forwarded port (8099) reaches everything you
click on — the dashboard (`http://sim.localhost:8099/`), the runtime API
(`http://api.localhost:8099/rapi/docs`) and whatever you add later. `bin/tbctl`
keeps using 8091; `bin/tbctl routes` shows the names and asks the door for each of
them.

Deploying fetches the app's source from GitHub into the service folder, builds its
image and starts it. Same thing with `curl`:

```bash
curl -s -X POST http://localhost:8091/rapi/deploy \
     -H 'Content-Type: application/json' -d '{"apps": ["simulator", "mqtt"]}'
curl -s http://localhost:8091/rapi/apps | jq '.deployed'
```

Which apps and how they lean on each other: [APPS.md](APPS.md).

- **`mqtt`**: our mosquitto broker on host port **1884** (`TB_MQTT_PORT`; 1883 is
  often taken). The simulator publishes `thermobench/demo_house/sensors/<comp>/<sensor>`
  every tick and accepts `thermobench/demo_house/control/<comp>/<ctrl>/set`. Try:
  `mosquitto_sub -h <target-ip> -p 1884 -t 'thermobench/demo_house/sensors/#' -v`,
  or from a browser/JS client `ws://mqtt.localhost:8099/mqtt` ([EDGE.md](EDGE.md))
  - If the target already runs an MQTT broker on the host, skip this app and set
    `TB_MQTT_HOST=172.17.0.1` in `config/tb.env` (docker bridge gateway = the host) —
    the simulator then uses the host's broker.
- **`screenshot`**: enables `bin/tbctl shot` (next step).
- **`homeassistant`**: Home Assistant on host port **8124** (`TB_HA_PORT`; 8123 is
  often taken by a host-level HA — if yours already runs there, skip this app).

## 6. Debug info, files and screenshots via the runtime API

```bash
bin/tbctl rapi status                                   # containers + sim status
bin/tbctl rapi "logs?service=simulator&tail=100"        # container logs
bin/tbctl rapi "files?path="                           # list service folder
bin/tbctl rapi "files?path=scenarios"
bin/tbctl rapi "file?path=scenarios/demo_house.yaml"    # read a file
bin/tbctl rapi "file?path=state/apps.json"              # deployed app set
curl -s -X DELETE "http://localhost:8091/rapi/file?path=scenarios/scratch.yaml"   # delete
curl -s -X POST http://localhost:8091/rapi/exec \
  -H 'Content-Type: application/json' \
  -d '{"service":"simulator","cmd":"python3 -c \"import thermobench; print(thermobench.__version__)\""}'
bin/tbctl shot http://localhost:8081/ dashboard.png    # screenshot via headless chromium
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
open http://sim.localhost:8099/docs        # Swagger UI, in the browser, through the door
open http://api.localhost:8099/rapi/docs   # the runtime API's Swagger UI
curl -s http://localhost:8081/api/openapi.json | jq '.info.description'
curl -s http://localhost:8081/api/component-types | jq '.types'
curl -s http://localhost:8081/api/scenario/schema | jq '.properties | keys'
curl -s http://localhost:8091/rapi/openapi.json | jq '.paths | keys'
```

The written guides ship with the build too, so the runtime answers with them before you
open the repository:

```bash
curl -s http://localhost:8081/api/guides | jq '.docs[] | {name, title}'
curl -s http://localhost:8081/api/guides/README.md       # the index ("I want to …")
```

Build a scenario of your own from the component catalogue, upload it and run it — the
whole loop in three calls:

```bash
curl -s -X POST "http://localhost:8081/api/scenario?run=1" \
     -H 'Content-Type: text/yaml' --data-binary @scenarios/demo_house.yaml | jq .components
curl -s http://localhost:8081/api/sensors | jq '.sensors | keys[0:5]'
curl -s -X POST http://localhost:8081/api/components/boiler1/controls/setpoint \
     -H 'Content-Type: application/json' -d '{"value": 62}'
```

More: [API.md](API.md) (the workflow as curl calls), [SCENARIO.md](SCENARIO.md) (the file
format), [SIMULATION.md](SIMULATION.md) (start/stop/speed/history) and
[APPS.md](APPS.md) (what runs where). The full index is
[docs/README.md](README.md).

## 9. Run a controller app against the simulation

The HeatpumpsN controller drives the boiler, three pumps and a pulsed mixer over MQTT.
It needs the `mqtt` and `heatpumpsn` apps and the three-circuit scenario:

```bash
# from the dev machine, through the tunnel: deploy the broker and the controller
bin/tbctl deploy mqtt heatpumpsn           # builds mosquitto + the controller image
curl -s -X POST "http://localhost:8081/api/scenario?run=1&save=1" \
     -H 'Content-Type: text/yaml' --data-binary @scenarios/heatpumpsn_house.yaml | jq .name
bin/tbctl apps                             # heatpumpsn: deployed, running
bin/tbctl app heatpumpsn up                # if you stopped it
bin/tbctl rapi "logs?service=heatpumpsn&tail=20"
curl -s http://localhost:8081/api/sensors | jq '.sensors | with_entries(select(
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
bin/tbctl ha start

bin/tbctl ha status                         # reachable, not onboarded
bin/tbctl ha onboard                        # owner "thermobench" + a long-lived token
bin/tbctl ha run mqtt '{"broker":"mosquitto","port":1883}'   # add the MQTT integration
bin/tbctl ha run bridge                     # push the entities now (it also does this every 10 s)
```

Open <http://ha.localhost:8099/> — you already have that forward, the door routes it
(plain port alternative: `-L 8124:localhost:8124` and <http://localhost:8124/>). The
device **ThermoBench heatpumpsn_house** has 18
components (69 entities): room temperatures, boiler/radiator/floor/AC values as sensors,
the boiler, pump, mixer and AC controls as `switch`/`number`/`button` entities. The
boiler has two switches: `switch.thermobench_heatpumpsn_house_boiler1_on` (master, on the
whole run) and `…_boiler1_heat_request` (the one the controller's relay drives, so only
the burner cycles).
`binary_sensor.thermobench_heatpumpsn_house_ac_living_running` shows the living room air
unit cutting in and out on its own thermostat:

```bash
curl -s http://localhost:8081/api/components/boiler1/controls   # -> {"on": true, "heat_request": ..., "setpoint": 60}
curl -s http://localhost:8081/api/components/ac_living/sensors  # -> {"heat_kw": 3.1, ...}
```

Finally the HeatpumpsN Home Assistant files (blueprint from
<https://github.com/gume/HeatpumpsN> + entities for the controller's own topics):

```bash
bin/tbctl ha run heatpumpsn
```

then Settings → Automations → Blueprints → *HeatpumpsN heating keep-alive* → create one
automation per heating switch (interval 120 s). From now on Home Assistant is what keeps
the demand alive, so set `HPN_HA_STUB=0` for the controller app and restart it.

Last, turn the instance into an **MCP server** so an agent can read and drive the plant:

```bash
bin/tbctl ha run mcp
# -> {"url": "http://localhost:8124/api/mcp", "transport": "streamable-http",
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
bin/tbctl app heatpumpsn down                        # stop the controller first (optional)
curl -s -X POST http://localhost:8091/rapi/down      # stop the services (agent keeps running)
curl -s -X POST "http://localhost:8091/rapi/down?all=1"   # tear down everything, incl. the agent
# start again later:
curl -s -X POST http://localhost:8091/rapi/up
```

On the target you can also use `cd <service-folder> && bin/tbctl {status|logs|restart|down}`.

---

### Troubleshooting

- `curl localhost:8091` fails → tunnel not up, or `TB_RUNTIME_PORT` differs; check
  `<service-folder>/config/tb.env` on the target (`ss -tln` shows the real ports).
- port conflict on the target → `tbctl up` warns; set the port in `config/tb.env`
  and `bin/tbctl restart`.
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
