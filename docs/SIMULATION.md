# Running a simulation

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

The simulator is the L1 layer: one Python process per scenario, a web dashboard at `/`,
a REST API at `/api/*`, and (optionally) MQTT topics. Starting it happens at two levels,
and mixing them up is the usual source of confusion:

| level | what starts | how |
|---|---|---|
| **container** | the process that serves dashboard + API | `bin/tbctl up` (docker) — once per host/boot |
| **simulation** | the clock that advances the plant | `POST /api/sim/start` (or the dashboard button) — as often as you like |

The dashboard is `http://sim.localhost:8090/` through the edge app (one tunnel
forward, [EDGE.md](EDGE.md)) or `http://localhost:8090/` on the plain port. The
`curl` examples here use the plain port; add `-H 'Host: sim.localhost'` and switch
the port to reach the same API through the door.

A fresh container loads its scenario from `TB_SCENARIO` and sits at `sim_time = 0` with
`running: false`. Sensors already have their initial values and the dashboard already
works: you can inspect the plant before a single step has run.

## Start, stop, restart

```bash
# is anything running, and what?
curl -s http://localhost:8090/api/status | jq
# {"ok":true,"name":"heatpumpsn_house","running":true,"sim_time":196.0,"dt":2.0,
#  "tick_interval":2.0,"components":18,"connections":37}

curl -X POST http://localhost:8090/api/sim/start          # start / resume live mode
curl -X POST http://localhost:8090/api/sim/stop           # freeze the clock, keep the state
curl -X POST http://localhost:8090/api/sim/restart        # reload the scenario file, reset to t=0
curl -X POST http://localhost:8090/api/sim/restart -H 'Content-Type: application/json' \
     -d '{"run":true}'                                    # ... and start running again
curl -X POST http://localhost:8090/api/sim/step -H 'Content-Type: application/json' \
     -d '{"steps":10}'                                    # advance exactly 10 steps
```

Semantics worth knowing:

* **stop** only stops the clock. Controls, sensor values and the burner state stay where
  they were, so a stopped plant keeps its temperatures; sensors stop updating.
* **restart** throws the state away and reloads the scenario *from its source*: the file
  at `TB_SCENARIO`, or the last scenario uploaded through `POST /api/scenario`. `run`
  decides whether it starts running afterwards (`{"run":true|false}`, omit to keep the
  previous mode).
* **step** runs synchronously and works while stopped. It is what the test suite and the
  `Step x10` / `Step x100` dashboard buttons use.
* The dashboard buttons and the API do exactly the same thing; every button is a `POST`
  you can replay with curl.

Restarting the *container* (`docker restart thermobench-simulator`) resets the simulation
to `t=0` as well, and re-reads `TB_SCENARIO` from disk — that is how a scenario edit on the
runtime host takes effect without an upload.

## Speed and time

Live mode advances `dt` simulated seconds every `tick_interval` wall-clock seconds, so the
speed factor is `dt / tick_interval`. Both come from the scenario's `time:` section:

```yaml
time:
  dt: 2              # simulated seconds per step
  tick_interval: 2.0 # wall clock seconds between steps  -> 1x real time
  max_dt: 10         # internal sub-step ceiling (stability)
  history: 7200      # samples kept for /api/history and the chart
```

| goal | setting |
|---|---|
| controller-in-the-loop demo (HeatpumpsN) | `dt: 2, tick_interval: 2` → 1x, controller timers line up |
| watch a slow thermal plant | `dt: 5, tick_interval: 1.0` → 5x |
| faster iteration | `dt: 2, tick_interval: 0.5` → 4x |
| deterministic tests | stop the clock, `POST /api/sim/step` |

A scenario switch (`POST /api/scenario`) applies the new `time:` section immediately.

## What the API exposes about the run

| endpoint | content |
|---|---|
| `GET /api/status` | name, running, sim_time, dt, tick_interval, component and connection counts |
| `GET /api/state` | status + every component's controls, sensors and params + connections |
| `GET /api/sensors` | every sensor, one flat map (`{"boiler1.tank_temp": 58.7, …}`) |
| `GET /api/components` | the type description of every component: controls, sensors, params, ports |
| `GET /api/components/<id>` | the same description + live state of one component |
| `GET /api/history` | `t` plus one series per sensor, at most `history` samples |
| `GET /api/diagram` `/api/diagram.svg` | the scenario drawing, with its live values |

`/api/history` is what the *Trends* tab draws; it is recorded once per step, so its
resolution is `dt` and its depth is `history` samples (7200 × 2 s = 4 h at the demo
setting).

## The dashboard

`http://localhost:8090/` (through your tunnel) has four tabs:

| tab | content |
|---|---|
| **Plant** | the generated drawing: boiler on top, one column per circuit with forward and return lines, pumps (with their forward/return pipe temperatures), mixers, radiators, floor pipes, rooms, air units, with live values |
| **Components** | one card per component: sensors, editable controls, and a collapsible `params` panel |
| **Trends** | temperature chart from `/api/history` |
| **Connections** | the scenario's wiring, as a list |

The drawing comes from `GET /api/diagram.svg`, so it can be embedded anywhere (that is
also how `bin/tbctl shot` and the screenshot app capture it).

## MQTT (optional)

With the `mqtt` app enabled the simulator publishes `sensors/...` and `controls/...`
every step, announces `<prefix>/<scenario>/status` = `online`/`offline` (retained, with a
last will), and accepts writes on `control/<component>/<control>/set` plus the `pulse`
variant for momentary controls. Topics, payload shapes and examples:
[API.md](API.md#mqtt). Turning a scenario's own topic contract on (`mqtt:` section) is
[SCENARIO.md](SCENARIO.md#mqtt--mapping-an-external-controllers-topics).

## Where the state lives

* Simulation state is **in memory only** — restarting the process or the container resets
  it. Nothing about a run is persisted except scenario files (`scenarios/`) and the
  history of the last `history` samples in that process.
* Scenario files you upload are written to `scenarios/` only when you ask for it
  (`?save=1`); otherwise the upload lives in memory.
* Home Assistant, the broker and controller containers keep their own data under
  `volumes/` inside the service folder.

## Logs and debugging

```bash
bin/tbctl logs simulator          # container log
bin/tbctl logs simulator -f       # follow
bin/tbctl status                  # containers + live /api/status
bin/tbctl rapi 'exec' -X POST -H 'Content-Type: application/json' \
     -d '{"service":"simulator","cmd":"python3 -c \"import thermobench; print(thermobench.__file__)\""}'
```

`POST /rapi/exec` runs a command inside a container, `GET /rapi/files` lists the service
folder, `GET /rapi/file?path=…&download=1` reads a file, and `GET /rapi/screenshot?url=…`
renders a page — all confined to the service folder. Full list:
[GETTING_STARTED.md §6](GETTING_STARTED.md#6-debug-info-files-and-screenshots-via-the-runtime-api)
and [README](../README.md#runtime-api-rapi-served-by-the-runtime-agent-on-port-tb_runtime_port--8090).

## Autostart

`TB_AUTOSTART=1` in `config/tb.env` makes the container start the live clock on boot
(entrypoint flag `--autostart`). Without it the plant is loaded but stopped, which is what
you want when a controller app or Home Assistant should decide when things move.
