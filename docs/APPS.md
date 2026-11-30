# Apps (what the runtime deploys)

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

Everything that runs is an **app**. The runtime agent is the only thing installed
directly on a host; apps are deployed through its API, one by one or as a set:

| app | kind | containers | published port | what it is |
|---|---|---|---|---|
| `simulator` | core | `simulator` | `TB_PORT` = 8081 | the L1 simulation, dashboard and REST API — **deployed by default** |
| `edge` | service | `edge` (Caddy) | `TB_EDGE_PORT` = 8099 | the single door: one port, one name per service (`api.`, `sim.`, `ha.`, `mqtt.`) — **deployed by default** ([EDGE.md](EDGE.md)) |
| `mqtt` | service | `mosquitto` | `TB_MQTT_PORT` = 1884 | the broker the simulator, controllers and the HA bridge talk through |
| `heatpumpsn` | controller | `heatpumpsn` | – | ESP32 firmware emulation driving the plant over MQTT ([CONTROLLERS.md](CONTROLLERS.md)) |
| `homeassistant` | service | `homeassistant`, `ha-bridge` | `TB_HA_PORT` = 8124 | Home Assistant + the bridge that mirrors every sensor ([HOME_ASSISTANT.md](HOME_ASSISTANT.md)) |
| `screenshot` | service | `screenshot` | – | headless chromium behind `GET /rapi/screenshot` |
| `control` | service | `control` | – | a 40-line example controller over REST |

A **controller** is not a different mechanism: it is an app whose `kind` is
`controller`, i.e. a brain that reads the simulator's sensors and writes its
controls. It can run as a container here or anywhere else, in which case it
registers itself and shows up in the same list.

## Deploying

```bash
bin/tbctl deploy                    # the default set: simulator + edge
bin/tbctl deploy simulator mqtt heatpumpsn     # or a specific set, dependencies first
bin/tbctl app homeassistant deploy  # one app
bin/tbctl apps                      # what is available, what is deployed, what runs
```

Deploying does four things, in order:

1. **fetch the source** if the app is not in the service folder yet — the agent
   downloads `TB_REPO` once, caches it under `.cache/src/<branch>/` and copies
   `apps/<name>/` plus the files listed in its `app.json`;
2. **record it** in `state/apps.json`, the deployed set;
3. **build** the images of the deployed set (`docker compose build`);
4. **start** the app's compose profile.

The same through the API, which is what the CLI does:

```bash
curl -s -X POST localhost:8091/rapi/deploy \
     -H 'Content-Type: application/json' -d '{"apps": ["simulator", "mqtt", "heatpumpsn"]}'
curl -s -X POST localhost:8091/rapi/apps/homeassistant/deploy
curl -s localhost:8091/rapi/apps | jq '.deployed, .apps[] | {name, deployed, state}'
```

`POST /rapi/deploy` with no body deploys `TB_APPS` (from `config/tb.env`, default
`simulator`). Deploying an app that is already there is not an error: sources are
kept, the missing ones are copied, the image is rebuilt if it changed.

## Lifecycle

| command | API | effect |
|---|---|---|
| `bin/tbctl up` / `start` | `POST /rapi/up` | start every deployed app |
| `bin/tbctl down` / `stop` | `POST /rapi/down` | stop every deployed app |
| `bin/tbctl app <n> up` | `POST /rapi/apps/<n>/up` | start one (it must be deployed) |
| `bin/tbctl app <n> down` | `POST /rapi/apps/<n>/down` | stop one, it stays deployed |
| `bin/tbctl restart` | `POST /rapi/restart` | recreate the deployed set |
| `bin/tbctl restart-agent` | `POST /rapi/restart-agent` | bounce the agent container |
| `bin/tbctl refresh` | `POST /rapi/refresh` | re-fetch sources, rebuild, restart |
| `bin/tbctl logs [svc] [n]` | `GET /rapi/logs?service=&tail=` | container logs |

The agent lives in its own compose project (`thermobench-runtime`), so `down`
never takes the management API with it and there is nothing to exclude. The
consequence is two docker networks: after every `deploy`/`up`/`restart` the agent
attaches itself to the app stack network (`thermobench_default`), which is what
makes `http://simulator:8080` resolvable from the API. `bin/tbctl up` reports
that step under `"network"`.

## Updating the code on the host

```bash
bin/tbctl refresh                  # re-fetch from GitHub, rebuild, restart
bin/tbctl push-api                 # or push this working copy (no git needed)
bin/tbctl push-api --no-restart    # only docs/scenarios changed
bin/tbctl push-api --restart-agent # also reload the runtime agent itself
bin/tbctl restart-agent            # just bounce the agent (after runtime/ edits)
```

`refresh` is the "update from GitHub" button: the agent downloads `TB_REPO`
again, overwrites the sources each deployed app declares, rebuilds and restarts.
`push-api` is for your uncommitted work: it tars the repo through the tunnel into
the service folder and restarts. There is no rsync/scp path.

A tar upload can only add and overwrite, so `push-api` also sends
`?mirror=thermobench,tests,docs,scenarios,runtime,bin,apps`: inside those
directories the host ends up with exactly what you pushed, deleted files
included. `TB_MIRROR` changes the list, `--no-mirror` disables it. Volumes,
`state/` and `apps.d/` are never touched.

Changes under `runtime/` are the exception: the agent is a running process, so it
needs `--restart-agent` (or `bin/tbctl restart-agent`) to load them. Those calls
answer before the restart and then wait for `/rapi/health` to come back.

## Writing your own app

An app is a folder with an `app.json` and, if it runs containers, a compose
fragment. Both extra repositories and local folders work: any directory under
`apps/` (or `apps.d/`) with an `app.json` is picked up.

```
apps/ventilation/
  app.json
  docker-compose.yml
  ...                     # your code, Dockerfile, config
```

```json
{
  "name": "ventilation",
  "description": "balanced ventilation with heat recovery",
  "kind": "service",
  "profile": "ventilation",
  "compose": "apps/ventilation/docker-compose.yml",
  "services": ["ventilation"],
  "files": [],
  "depends_on": ["mqtt"]
}
```

```yaml
# apps/ventilation/docker-compose.yml
services:
  ventilation:
    build: ./apps/ventilation
    image: thermobench/ventilation:latest
    container_name: thermobench-ventilation
    profiles: ["ventilation"]
    restart: unless-stopped
    environment:
      SIM_URL: http://simulator:8080        # the simulator, by compose service name
      MQTT_HOST: mosquitto                  # the broker, when the mqtt app is deployed
```

Rules that keep it working with the agent:

* `name` equals the folder name, and `profile` matches the profile in the compose
  fragment (default: the app name);
* talk to the simulator as `http://simulator:8080` and to the broker as
  `mosquitto:1883` — service names, not host ports. Retry on connect instead of
  relying on `depends_on`, so the app survives being started in any order;
* keep data under `./volumes/<app>/` so it stays inside the service folder;
* list `depends_on` for apps that must be deployed first (`"mqtt"` for anything
  that publishes);
* publish a host port only if a person or another machine must reach it, add it
  to `config/tb.env` (so the default cannot collide) and to the table above.

Then:

```bash
bin/tbctl app ventilation deploy
bin/tbctl logs ventilation
```

### Apps from another repository

Point the agent at a second repository whose `apps/` folder holds your app:

```bash
# config/tb.env on the runtime host
TB_EXTRA_REPOS="https://github.com/you/thermobench-apps"
```

The agent searches `TB_REPO` first, then each extra repository, when it needs an
app source it does not have. A folder in `apps.d/<name>/` behaves like one in
`apps/`, so the app is deployed by name as usual.

`apps.d/` and `volumes/` are excluded from `push-api`: their content comes from
those repositories and from the running containers, not from your dev folder.

## Ports and volumes at a glance

| what | default | note |
|---|---|---|
| the edge (one door for every service) | 8099 | `TB_EDGE_PORT`, container 80 — the only port a **browser** needs ([EDGE.md](EDGE.md)) |
| simulator dashboard/API | 8081 | `TB_PORT`, container 8080 |
| runtime agent | 8091 | `TB_RUNTIME_PORT`, container 8090 — the management port `bin/tbctl` and `curl` use; also reachable as `api.<domain>` on the edge |
| MQTT broker | 1884 | `TB_MQTT_PORT`, container 1883 (1883 is often taken on the host); the edge reaches the broker's WebSocket listener on 9001 |
| Home Assistant | 8124 | `TB_HA_PORT`, container 8123 |
| app containers | `<TB_STACK_PROJECT>-<service>` | e.g. `thermobench-simulator`; the compose project is `TB_STACK_PROJECT` |
| service folder | `<service folder>` | the only place apps read/write; `volumes/` holds their data |
| docker socket | `/var/run/docker.sock` | mounted into the runtime agent only |

## Troubleshooting

| symptom | cause / fix |
|---|---|
| `unknown app 'x' (known: [...])` | no `apps/x/app.json` locally and the source is not in `TB_REPO` |
| `cannot fetch …` | the host cannot reach GitHub: push the code instead (`bin/tbctl push-api`) |
| an app is deployed but stopped | `bin/tbctl app <n> up`, then `bin/tbctl logs <container>` |
| `Bind for 0.0.0.0:8123 failed: port is already allocated` | host port taken; set `TB_HA_PORT` (or `TB_MQTT_PORT`, `TB_PORT`) in `config/tb.env`, then `bin/tbctl restart` |
| a container restarts in a loop | usually a missing broker (`mqtt` not deployed) or a wrong service name — `bin/tbctl logs <container>` |
| `no app is deployed yet` | `bin/tbctl deploy` first; the agent manages what `state/apps.json` lists |
