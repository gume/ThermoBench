# Home Assistant app

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

The simulator's job is the plant. Home Assistant is where you *use* it: dashboards,
automations, history and the HeatpumpsN blueprint, next to the devices of a real house.
This app runs Home Assistant next to the simulation and connects the two.

| Container | Image | What it does |
|---|---|---|
| `homeassistant` | `ghcr.io/home-assistant/home-assistant:stable` (latest release) | Home Assistant itself, configuration in `volumes/homeassistant` |
| `ha-bridge` | built here | publishes every simulated sensor and control to Home Assistant over MQTT discovery |
| `mosquitto` | `eclipse-mosquitto:2` | the MQTT broker (`mqtt` app) that both talk to |

Everything stays inside the service folder: the HA config is a bind mount under
`volumes/`, the tokens live in `state/homeassistant.json`, both git-ignored. Nothing is
installed on either host.

## Enable and start

```bash
bin/tbctl deploy homeassistant          # mqtt comes along as a dependency
bin/tbctl ha start                      # pulls the HA image on first run, starts the bridge
bin/tbctl ha status                     # reachable? onboarded? token set? version?
```

Home Assistant publishes no port of its own: it is reached through the one door, on
the port you already forwarded (8123 only exists inside the compose network, where
the bridge and the runtime agent talk to `homeassistant:8123`).

| from | URL |
|---|---|
| a browser (forward 8090) | `http://ha.localhost:8090/` |
| `curl` and scripts | `-H 'Host: ha.localhost' http://localhost:8090/...` |

The door is the `edge` app ([EDGE.md](EDGE.md)). Everything below that talks to the
API (`/rapi/ha/*`) goes through `bin/tbctl` or `localhost:8090` as usual.

The app is started *by the runtime manager*: `bin/tbctl up` (or
`POST /rapi/ha/start`) brings up the containers, and the runtime refuses to onboard
until Home Assistant answers.

## What a start wires for you

Starting the app is more than starting containers. Home Assistant accepts MQTT
discovery messages and silently ignores them until the MQTT integration exists, so a
stack could run perfectly and show nothing at all. `start` therefore runs the whole
chain, every step idempotent and reported under `steps`:

| step | what it means |
|---|---|
| onboarding | the owner user exists and the runtime holds a long-lived token (re-minted if HA no longer accepts the stored one) |
| MQTT integration | broker `mosquitto:1883`, discovery on — without this nothing below is visible |
| bridge | the simulator's components become entities (`POST /rapi/ha/scripts/bridge`) |
| HeatpumpsN | the controller contract gets entities, plus the blueprint from its git repo |
`POST /rapi/ha/scripts/wire` runs the same chain again at any time; the individual
steps stay available as their own scripts. `GET /rapi/ha` reports `token_valid`
next to `token_set`, because a token Home Assistant rejects looks configured and
works for nothing.

## Onboarding and tokens through the API

A fresh Home Assistant is unusable until an owner exists and you have a token. The
runtime does both, using Home Assistant's own public API:

```bash
# 1. create the owner + a long-lived token (idempotent: re-running logs in instead)
curl -X POST localhost:8090/rapi/ha/onboard \
     -H 'Content-Type: application/json' \
     -d '{"username":"thermobench","password":"thermobench"}'
# -> {"ok":true,"url":"http://homeassistant:8123","username":"thermobench",
#     "token":"eyJ...","version":"2026.11.0","owner_created":true}

# or, if you already onboarded in the browser (Profile -> Security -> create token):
curl -X POST localhost:8090/rapi/ha/token \
     -H 'Content-Type: application/json' -d '{"token":"eyJ..."}'

# check
curl localhost:8090/rapi/ha?reveal=1
```

What happens under the hood:

| step | call |
|---|---|
| wait until HA answers | `GET /api/onboarding` |
| create the owner | `POST /api/onboarding/users` (returns an auth code) |
| finish the wizard | `POST /api/onboarding/core_config`, `/api/onboarding/analytics` |
| log in (already-onboarded instance) | `POST /auth/login_flow` → `/auth/login_flow/<id>` → `/auth/token` (form encoded) |
| long-lived token | websocket `auth/long_lived_access_token`, run inside the HA container |
| store | `state/homeassistant.json` (`url`, `port`, `username`, token) |

Two details worth knowing, both learned from a real instance:

* `/auth/token` is an OAuth endpoint and takes **form encoding**, not JSON.
* Current Home Assistant issues long-lived tokens **only over its websocket API**; the
  old REST route is gone. The runtime runs a small websocket client inside the
  `homeassistant` container (its own `aiohttp`), so no extra dependency appears in the
  runtime image.

## Scripts (integrations created from the runtime)

`GET /rapi/ha/scripts` lists them, `POST /rapi/ha/scripts/<name>` runs one with a JSON
body as parameters. Same through the CLI: `bin/tbctl ha run <name> ['{"json":...}']`.

| script | what it does | parameters |
|---|---|---|
| `wire` | the whole chain below, idempotent: onboarding, MQTT, bridge, HeatpumpsN | `blueprint` (true), `mqtt` (`{broker, port}`), `username`, `password` |
| `mqtt` | adds the MQTT integration (discovery is always on in current HA) | `broker` (`mosquitto`), `port` (1883), `username`, `password`, `protocol` (3.1.1), `set_ca_cert` (`off`) |
| `bridge` | republishes all simulator entities right now | – |
| `heatpumpsn` | installs the HeatpumpsN blueprint from its git repo and publishes the controller entities | `entities` (true), `blueprint` (true), `base_topic` (`heatpumpsn/controller`), `url`, `lenient` |
| `mcp` | adds Home Assistant's Model Context Protocol server, mints a token for MCP clients and verifies the handshake | `url`, `token_name`, `check` (true) |
| `onboard` | same as `POST /rapi/ha/onboard` | `username`, `password`, `name`, `language`, `lifespan` |

```bash
bin/tbctl ha run wire                       # everything below, if you want it explicit
bin/tbctl ha run mqtt '{"broker":"mosquitto","port":1883}'
bin/tbctl ha run bridge
bin/tbctl ha run heatpumpsn
bin/tbctl ha run mcp
```

`heatpumpsn` fetches
`https://github.com/gume/HeatpumpsN/.../homeassistant/blueprints/automation/heatpumpsn/heating_keepalive.yaml`
and writes it to `volumes/homeassistant/blueprints/automation/heatpumpsn/`, then reloads
automations. The blueprint repeats ON to a HeatpumpsN heating switch while it is on — the
firmware drops a circuit's demand when no ON arrives within `demand_timeout_s` (600 s).
Create one automation per switch from the blueprint (interval 120 s).

The same script publishes entities for the *controller app*'s MQTT contract
(`heatpumpsn/controller/state/*` → `switch.heatpumpsn_controller_heating_loop_1`,
`sensor.heatpumpsn_controller_temp_boiler`, …) so the blueprint has switches to bind.
If you drive a real controller instead of the emulation, skip it (`{"entities":false}`): the
firmware publishes its own discovery and two sources would fight.

While the controller app runs with `HPN_HA_STUB=1` it emulates Home Assistant's keep-alive itself.
Once the blueprint automations exist, set `HPN_HA_STUB=0` so only Home Assistant sends
the ON repetitions.

## The simulator bridge

`ha-bridge` reads the running scenario from the simulator (`GET /api/components`, so it
follows scenario switches on its own) and publishes MQTT discovery configs. Nothing is
copied: the entities point at the simulator's topics, so there is a single source of
truth and no polling.

| simulator | Home Assistant |
|---|---|
| `{prefix}/{sim}/sensors/<comp>/<sensor>` (number) | `sensor.<sim>_<comp>_<sensor>` (`temperature`, `power`, …) |
| `{prefix}/{sim}/sensors/<comp>/<sensor>` (bool) | `binary_sensor.<sim>_<comp>_<sensor>` (`burner_on`, `running`) |
| bool control | `switch.<sim>_<comp>_<control>` → `…/control/<comp>/<control>/set` |
| numeric control | `number.<sim>_<comp>_<control>` (min/max/step from the component spec) |
| momentary control | `button.<sim>_<comp>_<control>` → `…/control/<comp>/<control>/pulse` |
| declared `climate` | `climate.<sim>_<comp>_<climate name>` (mode + target + current temperature) |

A component that declares a `climate` in its catalogue becomes **one** `climate` entity
instead of a bag of switches and numbers. The AC is the only such type today: the entity
carries the mode (`off` / `heat`), the target temperature and the action (`heating` /
`idle`), and — this is the point — its `current_temperature` is the unit's **own**
thermometer (`…/sensors/ac_living/temp_measured`), not the room sensor. It reads a little
off: a fixed bias, the lag of the sensing element and a bit of ADC noise. See
[SCENARIO.md](SCENARIO.md) for the model and how to tune it.

The controls the climate owns (`mode_control`, `temperature_control`) are skipped in the
control loop, so `setpoint` does not also appear as a `number` entity. Everything else the
component has stays its own entity: `switch…_on` and the power/energy sensors.

```bash
TOKEN=…                       # bin/tbctl ha status | jq -r .token
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"entity_id":"climate.thermobench_demo_house_ac_living_air_conditioner","hvac_mode":"off"}' \
  http://ha.localhost:8090/api/services/climate/set_hvac_mode
curl -s localhost:8090/api/components/ac_living/controls   # -> {"on": false, "hvac": "off", …}
```

`set_temperature` on the same entity writes `setpoint`; `hvac_mode: heat` turns `on` back
on. The entity goes `unknown` while the simulator is stopped, because its availability
topics are offline.

Every component of the scenario becomes one HA device (`ThermoBench <scenario>`), so a
dashboard shows the plant as it is described in the scenario file. Availability comes
from `{prefix}/{sim}/status` (`online`/`offline`, retained, with an MQTT last-will), so
the entities go *unavailable* when the simulator stops instead of showing stale values.

The mixer's pulsed controls are the reason the simulator supports a `pulse` topic: a
`button` press publishes `1` to `…/control/mixer1/pulse_open/pulse` and the simulator
opens the valve itself for that many seconds and releases it. No state is kept in HA.

In the scenario `heatpumpsn_house` the bridge creates 82 entities (19 components:
66 sensors, 5 binary sensors, 6 switches, 2 numbers, 2 buttons, 1 climate). Boolean
sensors are
`binary_sensor` entities on purpose — a numeric sensor cannot carry an on/off state.
The simulator publishes those booleans as JSON `true` / `false`, exactly what the
discovery config declares as `payload_on` / `payload_off`.

Every pump reports its circuit's two pipe thermometers as plain sensors —
`sensor.<sim>_pump1_flow_temp` and `…_pump1_return_temp` (plus `…_delta_t`) — so a
dashboard can show the forward and return temperatures at the pump, the same readings the
drawing puts next to each pump symbol.

The boiler exposes two switches, as the real plant has two: `…_boiler1_on` is the master
switch and `…_boiler1_heat_request` is the controller's relay. The HeatpumpsN app drives
the heat request, so the boiler stays on while its burner cycles.

The bridge also reads the retained discovery configs back on startup, so entities an
earlier run (or an older scenario) left behind are retired instead of piling up.

Controls reach the plant within one MQTT round trip:

```bash
# what the switch does under the hood, verified against the running stack
curl -X POST localhost:8090/rapi/exec -H 'Content-Type: application/json' \
  -d '{"service":"homeassistant","cmd":"curl -s -X POST -H \"Authorization: Bearer $TOKEN\" \
      -H \"Content-Type: application/json\" -d {\"entity_id\":\"switch.thermobench_heatpumpsn_house_boiler1_on\"} \
      http://127.0.0.1:8123/api/services/switch/turn_off"}'
curl localhost:8090/api/components/boiler1/controls   # -> {"on": true, "heat_request": ..., "setpoint": 60}
```

## MCP (Model Context Protocol)

Home Assistant ships an MCP server integration, which turns the whole instance — the
simulated plant included — into tools an agent can call. The app installs it and
hands out a token, so an MCP client needs no manual setup:

```bash
bin/tbctl ha run mcp
# {"integration": {"created": true, "state": "loaded", "title": "All LLM APIs"},
#  "transport": "streamable-http",
#  "url": "http://ha.localhost:8090/api/mcp",
#  "token": "eyJ...", "headers": {"Authorization": "Bearer eyJ..."},
#  "check": {"ok": true, "server": "home-assistant", "protocol": "2025-06-18",
#            "tools": 21, "sample_tools": ["homeassistant__GetLiveContext", ...]}}
```

What it does:

1. adds the `mcp_server` integration (idempotent: it detects an existing entry);
2. mints a long-lived token named **ThermoBench MCP**, separate from the runtime's own,
   and keeps it in `state/homeassistant.json` (`mcp_token`) — re-running reuses it,
   because Home Assistant allows one refresh token per client name;
3. speaks MCP once (`initialize`, then `tools/list`) and reports the server name,
   protocol version and tool count, so a failure shows up here and not in your client.

| transport | endpoint | notes |
|---|---|---|
| streamable HTTP | `http://ha.localhost:8090/api/mcp` | stateless, one POST per JSON-RPC message — use this |
| SSE (legacy) | `http://ha.localhost:8090/mcp_server/sse` | only if your client needs SSE |

Through the edge the same endpoints are `http://ha.localhost:8090/api/mcp` and
`http://ha.localhost:8090/mcp_server/sse` — handy for a client on the machine that
browses, since `host.docker.internal`-style URLs never leave your computer.

Both need `Authorization: Bearer <token>`. The integration is created with
`require_admin: true`, so the token must belong to an admin — the onboarded owner is.

Client configuration (Claude Desktop, Vibe, any MCP client):

```json
{
  "mcpServers": {
    "home-assistant": {
      "type": "http",
      "url": "http://ha.localhost:8090/api/mcp",
      "headers": {"Authorization": "Bearer <token from bin/tbctl ha mcp>"}
    }
  }
}
```

`GET /rapi/ha/mcp` returns the same information programmatically (`?reveal=0` hides the
token), so a script can read the endpoint and token instead of copying them:

```bash
curl -s localhost:8090/rapi/ha/mcp | jq '{url, token, transport}'
```

Verified against the running stack: `tools/list` returns 21 tools
(`homeassistant__GetLiveContext`, `intent__HassTurnOn`, `intent__HassTurnOff`, …) and a
`tools/call` of `homeassistant__GetLiveContext` answers with the simulated entities —
`ThermoBench heatpumpsn_house bathroom temperature 13.3 °C`, `HeatpumpsN Controller
Boiler temperature 59.4 °C`. So an agent can read and drive the plant through Home
Assistant, exactly like a person would in the UI.

Options on the integration (Settings → Devices & services → Model Context Protocol):
expose all LLM APIs or only Assist, require admin, read-only. The defaults the app
writes are "all LLM APIs", admin required, not read-only.

## Customizing Home Assistant

The instance is a normal Home Assistant with a normal `/config` folder — you can use it
like any installation. The only rule is that the folder belongs to the app:

```
volumes/homeassistant/            # bind mount -> /config inside the container
  configuration.yaml              # the default set, plus !include of the files below
  automations.yaml  scripts.yaml  scenes.yaml  secrets.yaml
  blueprints/automation/…         # the HeatpumpsN blueprint lands here
  www/                            # files served at /local/<file>
  .storage/                       # everything the UI creates (dashboards, entities, tokens)
  home-assistant_v2.db            # recorder database
```

### Edit files without sudo

`/config` is owned by root inside the container, so from the runtime host you would need
sudo — which is exactly what this project avoids. Three ways in, in order of convenience:

| way | how |
|---|---|
| **the UI** (recommended) | Settings → Devices & services / Automations / Dashboards. The UI writes `.storage/` and `automations.yaml` itself; nothing to restart |
| **through the runtime API** | `POST /rapi/upload?path=volumes/homeassistant/configuration.yaml` with the file as the raw body; `GET /rapi/file?path=…` reads it back |
| **inside the container** | `bin/tbctl logs`-style access: `docker exec -it thermobench-ha vi /config/configuration.yaml` (root inside the container) |

```bash
# push a configuration.yaml from the dev machine, then reload Home Assistant
curl -s -X POST --data-binary @my-home-assistant.yaml \
     'http://localhost:8090/rapi/upload?path=volumes/homeassistant/configuration.yaml'
curl -s -X POST http://localhost:8090/rapi/ha/start      # recreate if the image changed
docker restart thermobench-ha                            # or just restart the process
```

For YAML-only changes Home Assistant can also reload in place: **Developer tools → YAML →
Restart** (or *Reload* for automations/scenes/scripts), which is faster and keeps the
database.

### Dashboards

Create them in the UI (*Settings → Dashboards → Add dashboard*, then *Edit* in the corner
of the page). Nothing in this project manages them, and the bridge adds no cards of its
own: you drag the entities you care about. Useful starting points:

* one card per device (`ThermoBench heatpumpsn_house`) — Home Assistant groups all 69
  entities under it, so a device page already reads like a plant overview;
* an *Entities* card filtered on `thermobench` for a wall-panel style view;
* a *History graph* card on `sensor.…_living_temperature` next to
  `sensor.…_boiler1_supply_temp` to see the plant follow the controller.

Dashboards live in `.storage/lovelace*`; they are part of the volume and survive restarts.
Raw YAML dashboards are possible (`lovelace: mode: yaml` in `configuration.yaml`, file in
`/config`), but the UI mode is what this setup uses.

### Automations, scripts and blueprints

* Automations created in the UI are stored in `automations.yaml` (already `!include`d).
* The HeatpumpsN blueprint is installed by `bin/tbctl ha run heatpumpsn` into
  `blueprints/automation/heatpumpsn/heating_keepalive.yaml`; create one automation per
  heating switch from it (see the MCP section and [CONTROLLERS.md](CONTROLLERS.md)).
* `secrets.yaml` exists and is usable with `!secret` — do not put tokens in
  `configuration.yaml`, the runtime stores its own under `state/homeassistant.json` for the
  same reason.

### Themes and static files

`configuration.yaml` already loads `themes/` (`!include_dir_merge_named themes`), so drop a
theme YAML there and select it in your profile. Files in `www/` are served at
`http://ha.localhost:8090/local/<file>` — handy for a floor-plan image on a dashboard:

```bash
curl -s -X POST --data-binary @floorplan.png \
     'http://localhost:8090/rapi/upload?path=volumes/homeassistant/www/floorplan.png'
docker restart thermobench-ha      # Home Assistant mounts /local when it starts
# then use /local/floorplan.png in a Picture Elements card
```

Verified on the running stack: a file dropped into `www/` while Home Assistant is up
returns 404 until the container restarts, and 200 afterwards. Themes in `themes/` are
re-read on restart as well.

### Integrations

Anything Home Assistant offers works in the container: *Settings → Devices & services →
Add integration*. Two that this project cares about:

| integration | settings inside the stack |
|---|---|
| MQTT | broker `mosquitto`, port `1883`, no credentials (the `mqtt` app is open inside the compose network); the `mqtt` script does this for you |
| Model Context Protocol | installed by the `mcp` script, token in `state/homeassistant.json` |

Two limits worth knowing: the supervisor is not installed (so **add-ons are not
available** — no ESPHome dashboard, no Mosquitto add-on, no File editor; the broker is a
app instead), and custom components must be placed under
`volumes/homeassistant/custom_components/<name>/` and picked up with a restart.

If you want Home Assistant to talk to a *real* MQTT broker or real devices instead of the
simulation, install the integration pointing at that broker and simply stop the
`ha-bridge` container — the simulated entities disappear, everything else keeps working.

### Image version and time zone

```bash
# config/tb.env — pin a release instead of following :stable
TB_HA_IMAGE=ghcr.io/home-assistant/home-assistant:2026.11.0
TZ=Europe/Berlin

bin/tbctl up        # recreates the container with the new image / time zone
```

`bin/tbctl up` pulls the tag if it is not present locally. To go back to the latest
release, delete the `TB_HA_IMAGE` line and run `bin/tbctl up` again.

### Backups, reset, logs

```bash
# backup: everything that matters is one folder
tar czf ha-backup.tgz -C volumes homeassistant

# reset (loses users, tokens, dashboards and history — the app re-onboards cleanly)
docker stop thermobench-ha && rm -rf volumes/homeassistant
bin/tbctl ha onboard          # which wires MQTT, the bridge and HeatpumpsN by itself

# logs: container stdout, or the file Home Assistant writes itself
bin/tbctl logs homeassistant
curl -s 'http://localhost:8090/rapi/file?path=volumes/homeassistant/home-assistant.log' | jq -r .content | tail -50
```

The recorder database (`home-assistant_v2.db`, ~18 MB after a day here) is the only file
that grows: prune it with `recorder: purge_keep_days: 7` in `configuration.yaml`, or
exclude noisy entities with `recorder: exclude: entity_globs:`.

## Endpoints

| endpoint | body | returns |
|---|---|---|
| `GET /rapi/ha` | – | url, port, reachable, onboarded, onboarding steps, username, `token_set`, `token_valid`, version, scripts (`?reveal=1` adds the token) |
| `POST /rapi/ha/start` | same as `onboard` | `docker compose up -d`, the wiring `steps`, `wired`, then status |
| `POST /rapi/ha/onboard` | `username`, `password`, `name`, `language`, `lifespan`, `wait`, `wire` (true) | url, username, token, version, `owner_created`, `wiring` |
| `POST /rapi/ha/token` | `token` | stored token + version |
| `GET /rapi/ha/scripts` | – | name + description per script |
| `POST /rapi/ha/scripts/<name>` | script parameters | script result |
| `GET /rapi/ha/mcp` | – | MCP endpoint, transport, SSE fallback, token (`?reveal=0` hides it), integration state |

Also in the OpenAPI document: <http://localhost:8090/rapi/docs> (tag *homeassistant*).

## Troubleshooting

| symptom | cause |
|---|---|
| `Home Assistant is not reachable at http://homeassistant:8123` | the app is not deployed/started — `bin/tbctl app homeassistant deploy`, then `bin/tbctl apps` |
| `cannot deploy the homeassistant app` | the agent could not fetch its source or start compose — `bin/tbctl logs` and `bin/tbctl rapi logs?service=homeassistant` |
| `creating a long-lived token failed` | HA version without the websocket command, or an exec failure — check `bin/tbctl logs homeassistant` |
| entities stay `unavailable` | simulator stopped (`{prefix}/{sim}/status` = offline) or the bridge cannot reach the broker: `bin/tbctl logs ha-bridge` |
| the HeatpumpsN device is missing | the controller app is not running (`bin/tbctl apps`, `bin/tbctl logs heatpumpsn`); the bridge only publishes its entities once `heatpumpsn/controller/status` says `online`. With the real ESP32 on the network set `HPN_ENTITIES=0` on `ha-bridge`, because the firmware publishes its own |
| nothing at all shows up, HA looks empty | the MQTT integration is missing: Home Assistant silently drops discovery without it. `GET /rapi/ha` shows the scripts, `POST /rapi/ha/scripts/wire` adds it |
| `token_valid: false` | the stored token was revoked (HA reset or profile change); `POST /rapi/ha/scripts/wire` logs in with the stored credentials and mints a new one |
| entities of an old scenario linger | the bridge retires them on the next sync (it reads the retained configs back); if not, `docker restart thermobench-ha-bridge` and check `bin/tbctl logs ha-bridge` |
| `MQTT config flow failed … not a valid option` | HA changed the MQTT flow schema again; the payload is in `runtime/ha.py` (`script_mqtt`) |

Logs: `bin/tbctl logs homeassistant`, `bin/tbctl logs ha-bridge`. Both containers keep
their data under `volumes/` and can be reset by deleting `volumes/homeassistant` and
re-running onboarding.
