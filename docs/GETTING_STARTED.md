# Getting started: install the remote runtime, connect, run features

This walkthrough takes you from an empty headless host to a running simulation you
control from your dev machine (browser included), using only the HTTP tunnel —
no git and no scp required (both remain available as options).

You need:

- a headless target host with **docker** installed and reachable from your dev
  machine (you provide an IP and can make tunnels),
- this repo cloned on your dev machine (`git clone https://github.com/gume/ThermoBench.git`).

All commands from the dev machine run inside the repo folder unless noted.

---

## 1. Install the runtime on the target host

First check which ports are free on the target (its 8080, 8090, 1883, 8123, 8088,
8089, 8443 etc. may already be taken — the defaults below avoid them):

```bash
ssh user@<target-ip> 'ss -tln'
```

Then create a **dedicated folder** on the target, cd into it, and run the one-liner.
The installer installs into the actual folder it runs from (it refuses to install
into the user home root `~`):

```bash
ssh user@<target-ip> 'mkdir -p /opt/thermobench && cd /opt/thermobench && curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh'
```

(Use any folder you like, e.g. `/srv/thermobench`; if it is not writable without
root, prefix with `sudo`. To override explicitly: `TB_HOME=/some/folder curl ... | sh`.)

What it does:

1. clones the repo into that service folder,
2. creates `config/tb.env` from the example (edit if you want other ports/modules),
3. `bin/tbctl install` — builds the docker images (simulator + runtime agent),
4. `bin/tbctl up` — starts the stack:
   - simulator (dashboard + REST API) published on host port **8081** (`TB_PORT`),
   - runtime agent (`/rapi/*` management API) on host port **8091** (`TB_RUNTIME_PORT`).

If the host has no docker, `tbctl` automatically falls back to a python virtualenv
inside the same folder — still nothing installed on the host OS.

> If a default port is taken on the target, set `TB_PORT` / `TB_RUNTIME_PORT` in
> `<service-folder>/config/tb.env` and run `bin/tbctl restart` there.
> Remember the folder: on your dev machine set `TB_REMOTE_HOME` to the same path in
> `config/tb.env` (used by the ssh-based commands).

## 2. Connect: open the tunnel

```bash
ssh -N -L 8081:localhost:8081 -L 8091:localhost:8091 user@<target-ip>
```

(or your own tunnel to the given IP:ports). Keep it running in a terminal.
Verify both endpoints through `localhost`:

```bash
curl -s http://localhost:8091/rapi/health        # runtime agent
curl -s http://localhost:8081/api/status         # simulator
bin/tbctl rapi status                            # combined stack + simulator status
```

## 3. Push your code to the runtime (no git needed)

```bash
bin/tbctl push-api
```

This tars the repo (excluding `.git`, `.venv`, runtime state) and POSTs it over
HTTP through the tunnel to `/rapi/upload-tar`, which extracts it into the service
folder on the target, then restarts the stack. Watch the response:
`{"files_written": 47, "ok": true}`.

Alternatives (all optional):

```bash
git push origin <branch>                        # then through the tunnel:
curl -s -X POST http://localhost:8091/rapi/refresh   # git pull + restart on the target
# or, with TB_HOST=user@ip and TB_REMOTE_HOME set in config/tb.env:
bin/tbctl sync                                   # rsync over ssh
bin/tbctl deploy                                 # sync + restart
```

## 4. Run the simulation

Open the dashboard in your Windows browser through the tunnel:

```
http://localhost:8081/
```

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

- toggle `boiler1.on`, change `boiler1.setpoint` (e.g. 70 °C) — watch
  `boiler1.supply_temp` and room temperatures on the chart,
- hold the mixer `pulse_open` / `pulse_close` buttons — `mixer1.position` moves
  and `mixer1.supply_temp` follows (API: `POST /api/components/mixer1/controls/pulse_open {"value":true,"duration":2}`),
- turn `pump1.on` off — flow ramps to 0 and radiators stop emitting heat,
- `POST /api/sim/restart {"run":true}` — reloads the scenario file from disk and resets,
- read internal params: `GET /api/components/living/params`; change one:
  `PUT /api/components/living/params/ua_w_per_k {"value": 40}`.

## 5. Enable extra containers (modules) selectively

On the target, edit `<service-folder>/config/tb.env`:

```bash
TB_MODULES="mqtt control screenshot"     # add homeassistant if wanted
```

then restart the stack (through the tunnel):

```bash
curl -s -X POST http://localhost:8091/rapi/restart
bin/tbctl rapi status                    # see the containers
```

- **mqtt**: our mosquitto broker on host port **1884** (`TB_MQTT_PORT`; 1883 is often
  taken). The simulator publishes `thermobench/demo_house/sensors/<comp>/<sensor>`
  every tick and accepts `thermobench/demo_house/control/<comp>/<ctrl>/set`. Try:
  `mosquitto_sub -h <target-ip> -p 1884 -t 'thermobench/demo_house/sensors/#' -v`
  - If the target already runs an MQTT broker on the host (yours listens on 1883),
    skip this module and instead set `TB_MQTT_HOST=172.17.0.1` in `config/tb.env`
    (docker bridge gateway = the host) — the simulator then uses the host's broker.
- **control**: demo thermostat — watches `living.temperature` and drives the boiler
  setpoint via the REST API.
- **screenshot**: enables screenshots (next step).
- **homeassistant**: our HA on host port **8124** (`TB_HA_PORT`; 8123 is often taken
  by a host-level HA — if yours already runs there, skip this module and use that one).

## 6. Debug info, files and screenshots via the runtime API

```bash
bin/tbctl rapi status                                   # containers + sim status
bin/tbctl rapi "logs?service=simulator&tail=100"        # container logs
bin/tbctl rapi "files?path="                           # list service folder
bin/tbctl rapi "files?path=scenarios"
bin/tbctl rapi "file?path=scenarios/demo_house.yaml"    # read a file
bin/tbctl rapi "file?path=.run/simulator.log&download=1" -o sim.log   # download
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
bin/tbctl ratest                 # POST /rapi/test  -> pytest in the simulator container
# with args: bin/tbctl ratest "-q -x tests/test_engine.py"
```

Expected tail of the output: `66 passed`.

## 8. Stop / clean up

```bash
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
