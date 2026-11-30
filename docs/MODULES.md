# Modules (the container layer)

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

ThermoBench is a set of containers inside one folder. Two of them are the core, the rest
are **modules**: optional services you enable on demand, so a small host does not run a
Home Assistant it never uses.

| always on | what it is |
|---|---|
| `simulator` | the L1 simulation, dashboard and REST API (`TB_PORT`, default 8081) |
| `runtime` | the management/debug agent (`TB_RUNTIME_PORT`, default 8091) — code push, logs, files, tests, screenshots, module lifecycle |

Everything else is a docker **compose profile**. A module is enabled by name, and the name
is also the profile:

| module | containers | published port | where it is defined |
|---|---|---|---|
| `mqtt` | `mosquitto` | `TB_MQTT_PORT` = 1884 | `modules/mqtt/docker-compose.yml` |
| `controllers` | one per pod, e.g. `heatpumpsn` | – (no host port) | root `docker-compose.yml`, per-pod folders in `controllers/` |
| `screenshot` | `screenshot` (headless chromium) | – (reached as `screenshot:8080`) | `modules/screenshot/docker-compose.yml` |
| `homeassistant` | `homeassistant`, `ha-bridge` | `TB_HA_PORT` = 8124 | `modules/homeassistant/docker-compose.yml` |
| `control` | `control` (example thermostat) | – | `modules/control/docker-compose.yml` |

Details per module:

* `mqtt` — mosquitto broker; the simulator then publishes sensors/controls and accepts
  writes on the documented topics ([API.md](API.md#mqtt)). If the target host already runs
  a broker on 1883, skip the module and set `TB_MQTT_HOST=172.17.0.1` (the docker bridge
  gateway is the host).
* `controllers` — the brain(s). Each pod is a folder in `controllers/<name>/` with a
  `controller.json`; lifecycle, the HeatpumpsN emulation and writing your own:
  [CONTROLLERS.md](CONTROLLERS.md).
* `screenshot` — powers `GET /rapi/screenshot` and `bin/tbctl shot`, used to look at the
  dashboard from a headless dev machine.
* `homeassistant` — Home Assistant plus the MQTT bridge that mirrors every simulated
  sensor and control into it ([HOME_ASSISTANT.md](HOME_ASSISTANT.md)).
* `control` — a 40-line example controller (a thermostat writing a boiler setpoint over
  REST); the smallest thing that shows the REST contract.

## Enabling and disabling

The list lives in `config/tb.env` on the runtime host (git-ignored, so each host has its
own):

```bash
# /home/gume/Work/ThermoBench/config/tb.env
TB_MODULES="mqtt controllers screenshot homeassistant"
TB_MQTT_PORT=1884
TB_HA_PORT=8124
```

Then recreate the stack **with `bin/tbctl`** — it is what reads `config/tb.env` and passes
the profiles through:

```bash
bin/tbctl up          # recreate: starts the newly enabled modules, drops removed ones
bin/tbctl ps          # what is running now
bin/tbctl status      # containers + live simulator status
```

```bash
# disabling works the same way: remove the name and run `bin/tbctl up` again
TB_MODULES="mqtt" bin/tbctl up      # an env var set like this wins over config/tb.env
```

Plain `docker compose up -d` does **not** see `config/tb.env`, so it starts the core only
(or the wrong module set). Use `bin/tbctl`, or export the variables yourself:

```bash
set -a; . config/tb.env; set +a
docker compose -f docker-compose.yml -f modules/mqtt/docker-compose.yml \
               --profile mqtt up -d
```

The runtime agent reads `TB_MODULES` as well — that is how `POST /rapi/ha/start`,
`/rapi/controllers/<name>/up` and `/rapi/restart` know which compose files and profiles
belong to the stack. Because the agent's own environment is baked into its container at
creation time, **a change to `TB_MODULES` needs `bin/tbctl up` (recreate)**, not just a
restart.

`bin/tbctl install` builds images for every module you have enabled; `bin/tbctl up` pulls
or builds what is missing (the Home Assistant image is pulled on first start, ~1 GB).

## Writing your own module

A module is a folder plus a compose file with a profile. It is picked up automatically
once its name is in `TB_MODULES`:

```
modules/ventilation/
  docker-compose.yml     # services, profile "ventilation"
  ...                    # your code, Dockerfile, config
```

```yaml
# modules/ventilation/docker-compose.yml
services:
  ventilation:
    build: ./modules/ventilation
    image: thermobench/ventilation:latest
    container_name: thermobench-ventilation
    profiles: ["ventilation"]
    restart: unless-stopped
    environment:
      SIM_URL: http://simulator:8080        # the simulator, by compose service name
      MQTT_HOST: mosquitto                  # the broker, when the mqtt module is on
```

Rules that keep it working with the manager:

* the profile name must equal the folder name in `TB_MODULES`;
* talk to the simulator as `http://simulator:8080` and to the broker as
  `mosquitto:1883` — service names, not host ports, and no `depends_on` is needed
  (retry on connect, like the controller pods do);
* keep data under `./volumes/<module>/` so it stays inside the service folder;
* publish a host port only if a person or another machine must reach it (add the port to
  `config/tb.env` so the default does not collide), and mention it in this table.

Then:

```bash
# config/tb.env: TB_MODULES="mqtt ventilation"
bin/tbctl install     # builds the image
bin/tbctl up
bin/tbctl logs ventilation
```

## Modules from another repository

Keep modules in their own repositories and let the runtime fetch them:

```bash
# config/tb.env
TB_EXTRA_REPOS="https://github.com/you/thermobench-modules.git"
TB_MODULES="mqtt ventilation"
```

`bin/tbctl install` (and therefore `bin/tbctl refresh`) clones each URL into
`modules.d/<repo-name>/` the first time and runs `git pull --ff-only` afterwards. A folder
in `modules.d/` behaves exactly like one in `modules/`, so the module is enabled by its
folder name in `TB_MODULES`.

`modules.d/` is excluded from `push-api`/`sync`: the code on the runtime host comes from
those repositories, not from your dev folder. Volumes are excluded for the same reason.

## Refreshing from GitHub

Three paths, pick one:

```bash
# 1. the runtime host is a git clone (install.sh does that): pull + rebuild + restart
bin/tbctl refresh                 # over ssh, needs TB_HOST
curl -X POST localhost:8091/rapi/refresh   # over the tunnel (same thing)

# 2. it is not a git clone (you installed with a tarball): push your working copy
bin/tbctl push-api               # tar.gz -> POST /rapi/upload-tar + restart

# 3. only the guides / scenarios / docs changed
bin/tbctl push-api --no-restart  # code is mounted, no reboot of the stack needed
```

`POST /rapi/refresh` refuses with 409 when the service folder has no `.git`, and tells you
to use `/rapi/upload-tar` instead. `bin/tbctl deploy` (rsync + restart) is the ssh
alternative when the runtime API is not reachable.

## Ports and volumes at a glance

| what | default | note |
|---|---|---|
| simulator dashboard/API | 8081 | `TB_PORT`, container 8080 |
| runtime agent | 8091 | `TB_RUNTIME_PORT`, container 8090 |
| MQTT broker | 1884 | `TB_MQTT_PORT`, container 1883 (1883 is often taken on the host) |
| Home Assistant | 8124 | `TB_HA_PORT`, container 8123 |
| service folder | `<service folder>` | the only place modules read/write; `volumes/` holds their data |
| docker socket | `/var/run/docker.sock` | mounted into the runtime agent only |

## Troubleshooting

| symptom | cause / fix |
|---|---|
| a module is missing after `up` | its name is not in `TB_MODULES`, or it has no profile with that name — `bin/tbctl ps`, `bin/tbctl logs` |
| `Bind for 0.0.0.0:8123 failed: port is already allocated` | host port taken; set `TB_HA_PORT` (or `TB_MQTT_PORT`, `TB_PORT`) in `config/tb.env` and `bin/tbctl up` |
| `the homeassistant module is not enabled: add it to TB_MODULES` | the agent's environment predates your edit — `bin/tbctl up` to recreate it |
| module container restarts in a loop | `bin/tbctl logs <container>`; usually a missing broker (`mqtt` module off) or a wrong service name |
| images rebuilt on every `install` | that is by design: sources are mounted, images only carry dependencies |
