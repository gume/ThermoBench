# ThermoBench documentation

Seven guides, all of them shipped with the build and readable from the running
simulator (`GET /api/guides` lists them, `GET /api/guides/<name>.md` returns one).

| guide | what it answers |
|---|---|
| [GETTING_STARTED.md](GETTING_STARTED.md) | install the runtime on a headless host with one command, tunnel in, run the first simulation, put it in Home Assistant, tear it down |
| [SIMULATION.md](SIMULATION.md) | what "starting a simulation" means, start/stop/restart, live vs stepped, speed, history, where the state lives, logs |
| [SCENARIO.md](SCENARIO.md) | the scenario file: components, ports, connections, parameters, the `mqtt:` mapping, writing a component type |
| [CONTROLLERS.md](CONTROLLERS.md) | controller pods: what they are, lifecycle, writing one, starting the HeatpumpsN pod, running a controller on another machine |
| [HOME_ASSISTANT.md](HOME_ASSISTANT.md) | the Home Assistant module: start, onboard, tokens, the MQTT bridge, integration scripts, MCP, **customizing Home Assistant** |
| [MODULES.md](MODULES.md) | the container layer: which modules exist, how to enable/disable them, ports, volumes, extra module repositories, refreshing from GitHub |
| [API.md](API.md) | the REST/MQTT surface as a workflow: build a scenario, upload it, run it, find controls and sensors |

Nothing above duplicates the machine-readable side: the API documents itself
(`/docs` Swagger UI, `/api/openapi.json`, `/api/component-types`,
`/api/scenario/schema`, and `/rapi/docs` for the runtime agent). `bin/tbctl docs`
prints the URLs for your current tunnel ports.

## I want to …

| task | where |
|---|---|
| install the runtime on the headless host | [GETTING_STARTED.md §1](GETTING_STARTED.md#1-install-the-runtime-on-the-target-host) |
| open a tunnel and reach the dashboard | [GETTING_STARTED.md §2](GETTING_STARTED.md#2-connect-open-the-tunnel) |
| push code to the runtime without git | [GETTING_STARTED.md §3](GETTING_STARTED.md#3-push-your-code-to-the-runtime-no-git-needed) |
| start / stop / restart the simulation | [SIMULATION.md](SIMULATION.md#start-stop-restart) |
| run it faster or slower than real time | [SIMULATION.md](SIMULATION.md#speed-and-time) and [SCENARIO.md](SCENARIO.md#time-and-speed) |
| write my own scenario | [SCENARIO.md](SCENARIO.md#document-structure) |
| upload a scenario and run it | [API.md §2–§4](API.md#2-build-a-scenario) |
| see what a component offers (controls, sensors, params) | [API.md §5](API.md#5-find-controls-and-sensors) and `GET /api/components` |
| start the HeatpumpsN pod | [CONTROLLERS.md](CONTROLLERS.md#start-the-heatpumpsn-pod) |
| write my own controller | [CONTROLLERS.md](CONTROLLERS.md#writing-a-controller) |
| run a controller on another machine | [CONTROLLERS.md](CONTROLLERS.md#a-controller-that-runs-elsewhere) |
| start Home Assistant | [HOME_ASSISTANT.md](HOME_ASSISTANT.md#enable-and-start) |
| get a Home Assistant token without the browser | [HOME_ASSISTANT.md](HOME_ASSISTANT.md#onboarding-and-tokens-through-the-api) |
| customize Home Assistant (dashboards, automations, config, theme) | [HOME_ASSISTANT.md](HOME_ASSISTANT.md#customizing-home-assistant) |
| let an agent drive Home Assistant (MCP) | [HOME_ASSISTANT.md](HOME_ASSISTANT.md#mcp-model-context-protocol) |
| enable only some containers | [MODULES.md](MODULES.md#enabling-and-disabling) |
| add a module from another repository | [MODULES.md](MODULES.md#modules-from-another-repository) |
| update the runtime from GitHub | [MODULES.md](MODULES.md#refreshing-from-github) |
| do everything `bin/tbctl` does, over the API | [API.md](API.md#everything-binctl-does-over-the-api) |
| check a runtime is healthy after an update | [API.md](API.md#the-smoke-script) — `bin/api-smoke.sh` |
| run the tests (on the remote host, never here) | [GETTING_STARTED.md §7](GETTING_STARTED.md#7-run-the-test-suite-on-the-remote-host) |
| debug: logs, files, screenshots, exec | [GETTING_STARTED.md §6](GETTING_STARTED.md#6-debug-info-files-and-screenshots-via-the-runtime-api) |

## Reading the guides from the API

```bash
curl -s http://localhost:8081/api/guides | jq '.docs[].name'
curl -s http://localhost:8081/api/guides/SCENARIO.md        # text/markdown
```

The same files are in this folder, so an editor or the repository works just as well.
`GET /api/guides` is part of the simulator's OpenAPI document under the *docs* tag.

## Conventions in these guides

* Ports: `8081` = simulator (dashboard + REST), `8091` = runtime agent (`/rapi/*`),
  `8124` = Home Assistant, `1884` = MQTT. All of them are configurable in
  `config/tb.env`; the commands below assume the defaults.
* `bin/tbctl …` runs inside the service folder and talks only to the runtime API named
  by `TB_RUNTIME_URL` (your tunnel, e.g. `http://localhost:8091`); with that variable
  empty it manages the machine it runs on instead.
* Anything the runtime does to the plant goes through the simulator's API; anything it
  does to containers goes through docker inside the service folder. Nothing is
  installed on a host.
