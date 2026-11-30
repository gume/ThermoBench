# Getting started: install the remote runtime, connect, run features

This walkthrough takes you from an empty headless host to a running simulation you
control from your dev machine (browser included), using only the HTTP tunnel —
no git and no scp required (both remain available as options).

You need:

- a headless target host with **docker** installed and reachable from your dev
  machine (you said you will provide an IP:port and can make tunnels),
- this repo cloned on your dev machine (`git clone https://github.com/gume/ThermoBench.git`).

All commands from the dev machine run inside the repo folder unless noted.

---

## 1. Install the runtime on the target host

SSH to the target once and run the one-liner (it only uses what is already there —
git/curl — and docker; nothing is installed on the host OS):

```bash
ssh user@<target-ip> 'curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh'
```

What it does:

1. clones the repo into the service folder `~/thermobench` (override with `TB_HOME`),
2. creates `config/tb.env` from the example (edit later if you want other ports/modules),
3. `bin/tbctl install` — builds the docker images (simulator + runtime agent),
4. `bin/tbctl up` — starts the stack:
   - simulator (dashboard + REST API) published on port **8080**,
   - runtime agent (`/rapi/*` management API) published on port **8090**.

If the host has no docker, `tbctl` automatically falls back to a python virtualenv
inside the same folder — still nothing installed on the host.

> If your tunnel gives you a specific port mapping instead, set `TB_PORT` /
> `TB_RUNTIME_PORT` in `~/thermobench/config/tb.env` on the target and restart
> (`bin/tbctl restart` on the target, or step 5's restart call below).

## 2. Connect: open the tunnel

```bash
ssh -N -L 8080:localhost:8080 -L 8090:localhost:8090 user@<target-ip>
```

(or your own tunnel to the given IP:port). Keep it running in a terminal.
Verify both endpoints through `localhost`:

```bash
curl -s http://localhost:8090/rapi/health        # runtime agent
curl -s http://localhost:8080/api/status         # simulator
bin/tbctl rapi status                            # combined stack + simulator status
```

## 3. Push your code to the runtime (no git needed)

```bash
bin/tbctl push-api
```

This tars the repo (excluding `.git`, `.venv`, runtime state) and POSTs it over
HTTP through the tunnel to `/rapi/upload-tar`, which extracts it into
`~/thermobench` on the target, then restarts the stack. Watch the response:
`{"files_written": 47, "ok": true}`.

Alternatives (all optional):

```bash
git push origin <branch>                        # then on the remote:
curl -s -X POST http://localhost:8090/rapi/refresh   # git pull + restart
# or, with TB_HOST=user@ip in config/tb.env:
bin/tbctl sync                                   # rsync over ssh
bin/tbctl deploy                                 # sync + restart
```

## 4. Run the simulation

Open the dashboard in your Windows browser through the tunnel:

```
http://localhost:8080/
```

Or drive it via the REST API:

```bash
curl -s -X POST http://localhost:8080/api/sim/start                 # live mode
curl -s http://localhost:8080/api/sensors                           # all sensor values
curl -s -X POST http://localhost:8080/api/sim/step -H 'Content-Type: application/json' -d '{"steps":720}'
curl -s http://localhost:8080/api/components/living/sensors
```

Things to try on the dashboard / API:

- toggle `boiler1.on`, change `boiler1.setpoint` (e.g. 70 °C) — watch
  `boiler1.supply_temp` and room temperatures on the chart,
- hold the mixer `pulse_open` / `pulse_close` buttons — `mixer1.position` moves
  and `mixer1.supply_temp` follows (API: `POST /api/components/mixer1/controls/pulse_open {"value":true,"duration":2}`),
- turn `pump1.on` off — flow ramps to 0 and radiators stop emitting heat,
- `POST /api/sim/restart {"run":true}` — reloads the scenario file from disk and resets,
- read internal params: `GET /api/components/living/params`; change one:
  `PUT /api/components/living/params/ua_w_per_k {"value": 40}`.

## 5. Enable extra containers (modules) selectively

On the target, edit `~/thermobench/config/tb.env`:

```bash
TB_MODULES="mqtt control screenshot"     # add homeassistant if wanted
```

then restart the stack (through the tunnel):

```bash
curl -s -X POST http://localhost:8090/rapi/restart
# or from dev: bin/tbctl rapi status  to see containers
```

- **mqtt**: broker on 1883; the simulator publishes
  `thermobench/demo_house/sensors/<comp>/<sensor>` every tick and accepts
  `thermobench/demo_house/control/<comp>/<ctrl>/set`. Try:
  `mosquitto_sub -h <target-ip> -t 'thermobench/demo_house/sensors/#' -v`
- **control**: demo thermostat — watches `living.temperature` and drives the boiler
  setpoint via the REST API.
- **screenshot**: enables screenshots (next step).
- **homeassistant**: UI on port 8123.

## 6. Debug info, files and screenshots via the runtime API

```bash
bin/tbctl rapi status                                   # containers + sim status
bin/tbctl rapi "logs?service=simulator&tail=100"        # container logs
bin/tbctl rapi "files?path="                           # list service folder
bin/tbctl rapi "files?path=scenarios"
bin/tbctl rapi "file?path=scenarios/demo_house.yaml"    # read a file
bin/tbctl rapi "file?path=.run/simulator.log&download=1" -o sim.log   # download
curl -s -X POST http://localhost:8090/rapi/exec \
  -H 'Content-Type: application/json' \
  -d '{"service":"simulator","cmd":"python3 -c \"import thermobench; print(thermobench.__version__)\""}'
bin/tbctl shot http://localhost:8080/ dashboard.png    # screenshot via headless chromium
# (PNG is also stored on the target under ~/thermobench/volumes/shots/)
```

## 7. Run the test suite on the remote host

Tests are built into the simulator image and run inside the remote container —
not on your dev machine:

```bash
bin/tbctl ratest                 # POST /rapi/test  -> pytest in the simulator container
# with args: bin/tbctl ratest "-q -x tests/test_engine.py"
```

Expected tail of the output: `65 passed`.

## 8. Stop / clean up

```bash
curl -s -X POST http://localhost:8090/rapi/down      # stop the stack (containers removed)
# start again later:
curl -s -X POST http://localhost:8090/rapi/up
```

On the target you can also use `cd ~/thermobench && bin/tbctl {status|logs|restart|down}`.

---

### Troubleshooting

- `curl localhost:8090` fails → tunnel not up, or `TB_RUNTIME_PORT` differs; check
  `~/thermobench/config/tb.env` on the target.
- simulator unhealthy → `bin/tbctl rapi "logs?service=simulator&tail=50"` and
  `bin/tbctl rapi status`.
- code push didn't take effect → `push-api` restarts the stack; verify with
  `bin/tbctl rapi "file?path=thermobench/__init__.py"` or `bin/tbctl rapi status`.
- scenario errors → they are reported at container start; read them via
  `bin/tbctl rapi "logs?service=simulator&tail=50"`, fix the YAML in
  `scenarios/`, then `bin/tbctl push-api` again (the scenario is bind-mounted, so
  `POST /api/sim/restart` alone also reloads it without a stack restart).
