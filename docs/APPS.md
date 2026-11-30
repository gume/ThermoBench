# Apps (what the runtime deploys)

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

Everything that runs is an **app**. The runtime agent is the only thing installed
directly on a host; apps are deployed through its API, one by one or as a set:

| app | kind | containers | reachable at | what it is |
|---|---|---|---|---|
| `simulator` | core | `simulator` | `http://localhost:8090/` | the L1 simulation, dashboard and REST API — **deployed by default** |
| `edge` | service | `edge` (Caddy) | `TB_PORT` = 8090 | the one published port: paths and host names in front of every other app — **always deployed** ([EDGE.md](EDGE.md)) |
| `mqtt` | service | `mosquitto` | `ws://localhost:8090/mqtt` | the broker the simulator, controllers and the HA bridge talk through |
| `heatpumpsn` | controller | `heatpumpsn` | – | ESP32 firmware emulation driving the plant over MQTT ([CONTROLLERS.md](CONTROLLERS.md)) |
| `homeassistant` | service | `homeassistant`, `ha-bridge` | `http://ha.localhost:8090/` | Home Assistant + the bridge that mirrors every sensor ([HOME_ASSISTANT.md](HOME_ASSISTANT.md)) |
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

`install.sh` installs every app's **manifest and nothing else**, a few KB per app, so a
fresh host already lists everything it could install (`bin/tbctl apps`, the admin page)
with its version and without its code. Deploying is what brings the code: the agent
sees that the compose file the manifest declares is missing and fetches the source.
Nothing to configure, and no app is half-known.

Deploying does four things, in order:

1. **fetch the source** if the app's code is not in the service folder yet — the agent
   looks for the compose file the manifest declares, so a catalogue-only folder counts
   as absent, downloads `TB_REPO` once, caches it under `.cache/src/<branch>/` and
   copies `apps/<name>/` plus the files listed in its `app.json`;
2. **record it** in `state/apps.json`, the deployed set;
3. **build** the images of the deployed set (`docker compose build`);
4. **start** the app's compose profile.

The same through the API, which is what the CLI does:

```bash
curl -s -X POST localhost:8090/rapi/deploy \
     -H 'Content-Type: application/json' -d '{"apps": ["simulator", "mqtt", "heatpumpsn"]}'
curl -s -X POST localhost:8090/rapi/apps/homeassistant/deploy
curl -s localhost:8090/rapi/apps | jq '.deployed, .apps[] | {name, deployed, state}'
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

## Versions and upgrades

Every app carries a `version` in its `app.json`. Two numbers matter per app: the
version the **code in the service folder** offers, and the version **installed** —
the one recorded when the container was last built. They differ after you updated
the sources, and that difference is what upgrades work on.

```bash
bin/tbctl versions                # runtime + every app: offered, installed, stale?
```

```
runtime 1.2.0  (mode docker, branch main)
  edge          1.1.0  installed 1.1.0  up to date
  heatpumpsn    1.0.0  installed -      not deployed
  simulator     1.2.0  installed 1.0.0  STALE
```

```bash
bin/tbctl upgrade                 # rebuild + restart the stale ones
bin/tbctl upgrade simulator edge  # or name them explicitly
```

| `bin/tbctl …` | API | effect |
|---|---|---|
| `versions` | `GET /rapi/versions` | the report above, plus `runtime` and the `stale` list |
| `upgrade [app...]` | `POST /rapi/upgrade` | rebuild and recreate the apps whose version changed; unknown names are reported in `skipped`, not fatal |
| `admin` | `GET /rapi/admin` | the page, whose *Upgrade stale apps* button is the same call |

`upgrade` deploys; it does not fetch. New code has to arrive first — `push-api` from
your working copy, or `refresh` from `TB_REPO` — otherwise the offered version is the
old one and nothing is stale.

### Bringing another deployment up to date

Two things live on a host and they update differently: the **runtime agent** (plus
`bin/`, `docs/`) comes from the installer, the **apps** come from the repository the
agent fetches. Note that a second `install.sh` run *is* the upgrade path — it replaces
the files it owns (`runtime/`, `bin/`, `docs/`, `docker-compose.runtime.yml`,
`config/tb.env.example`) and leaves `volumes/`, `state/` and your `config/tb.env`
alone.

```bash
# on that host, in the same service folder as the first install (nothing else changes)
curl -fsSL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh

# then, from your machine through that deployment's tunnel
bin/tbctl status                  # the agent answers with the new version
bin/tbctl refresh                 # re-fetch app sources from TB_REPO, rebuild, restart
bin/tbctl versions                # offered vs installed, per app
bin/tbctl upgrade                 # anything still stale (e.g. an app refresh skipped)
```

`TB_BRANCH` decides which branch a deployment tracks (`main` by default), so a host
you want on a development branch installs, refreshes and upgrades with
`TB_BRANCH=dev` in its `config/tb.env`. A deployment that must not move is simply not
refreshed — `upgrade` alone never downloads anything.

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
* write build paths from the **service folder**, not from the app folder: compose
  resolves them against the project directory, so `build: ./apps/ventilation` is
  right and a plain `build: .` builds the simulator's Dockerfile — the app then runs
  the wrong image while looking perfectly healthy (`tests/test_compose_apps.py` fails
  on that);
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
| **the published port** | **8090** | `TB_PORT`, the edge container's 80 — the only port anything publishes ([EDGE.md](EDGE.md)) |
| simulator dashboard/API | – | not published: reached at `http://localhost:8090/` through the edge (container 8080) |
| runtime agent | – | not published: `http://localhost:8090/rapi/*` through the edge (container 8090) |
| MQTT broker | – | not published: `ws://localhost:8090/mqtt` through the edge (container 9001); containers use `mosquitto:1883` |
| Home Assistant | – | not published: `http://ha.localhost:8090/` through the edge (container 8123) |
| app containers | `<TB_STACK_PROJECT>-<service>` | e.g. `thermobench-simulator`; the compose project is `TB_STACK_PROJECT` |
| service folder | `<service folder>` | the only place apps read/write; `volumes/` holds their data |
| docker socket | `/var/run/docker.sock` | mounted into the runtime agent only |

## Troubleshooting

| symptom | cause / fix |
|---|---|
| `unknown app 'x' (known: [...])` | no `apps/x/app.json` locally and the source is not in `TB_REPO` |
| `cannot fetch …` | the host cannot reach GitHub: push the code instead (`bin/tbctl push-api`) |
| an app is deployed but stopped | `bin/tbctl app <n> up`, then `bin/tbctl logs <container>` |
| `Bind for 0.0.0.0:8090 failed: port is already allocated` | the one published port is taken; set `TB_PORT` in `config/tb.env`, then `bin/tbctl restart` |
| a container restarts in a loop | usually a missing broker (`mqtt` not deployed) or a wrong service name — `bin/tbctl logs <container>` |
| `no app is deployed yet` | `bin/tbctl deploy` first; the agent manages what `state/apps.json` lists |
