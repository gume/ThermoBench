# Home Assistant module

The simulator's job is the plant. Home Assistant is where you *use* it: dashboards,
automations, history and the HeatpumpsN blueprint, next to the devices of a real house.
This module runs Home Assistant next to the simulation and connects the two.

| Container | Image | What it does |
|---|---|---|
| `homeassistant` | `ghcr.io/home-assistant/home-assistant:stable` (latest release) | Home Assistant itself, configuration in `volumes/homeassistant` |
| `ha-bridge` | built here | publishes every simulated sensor and control to Home Assistant over MQTT discovery |
| `mosquitto` | `eclipse-mosquitto:2` | the MQTT broker (`mqtt` module) that both talk to |

Everything stays inside the service folder: the HA config is a bind mount under
`volumes/`, the tokens live in `state/homeassistant.json`, both git-ignored. Nothing is
installed on either host.

## Enable and start

```bash
# config/tb.env on the runtime host
TB_MODULES="mqtt homeassistant controllers screenshot"
TB_HA_PORT=8124          # host port; 8123 is often already taken
TB_MQTT_PORT=1884        # 1883 is often already taken

bin/tbctl up             # starts everything (pulls the HA image on first run)
bin/tbctl ha status      # reachable? onboarded? token set? version?
```

Home Assistant is then on `http://<host>:8124/`. Through a tunnel add one forward:

```bash
ssh -N -L 8081:localhost:8081 -L 8091:localhost:8091 -L 8124:localhost:8124 \
    -p 6622 gume@<host>
```

The module is started *by the runtime manager*: `bin/tbctl up` (or
`POST /rapi/ha/start`) brings up the containers, and the runtime refuses to onboard
until Home Assistant answers.

## Onboarding and tokens through the API

A fresh Home Assistant is unusable until an owner exists and you have a token. The
runtime does both, using Home Assistant's own public API:

```bash
# 1. create the owner + a long-lived token (idempotent: re-running logs in instead)
curl -X POST localhost:8091/rapi/ha/onboard \
     -H 'Content-Type: application/json' \
     -d '{"username":"thermobench","password":"thermobench"}'
# -> {"ok":true,"url":"http://homeassistant:8123","username":"thermobench",
#     "token":"eyJ...","version":"2026.11.0","owner_created":true}

# or, if you already onboarded in the browser (Profile -> Security -> create token):
curl -X POST localhost:8091/rapi/ha/token \
     -H 'Content-Type: application/json' -d '{"token":"eyJ..."}'

# check
curl localhost:8091/rapi/ha?reveal=1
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
| `mqtt` | adds the MQTT integration (discovery is always on in current HA) | `broker` (`mosquitto`), `port` (1883), `username`, `password`, `protocol` (3.1.1), `set_ca_cert` (`off`) |
| `bridge` | republishes all simulator entities right now | – |
| `heatpumpsn` | installs the HeatpumpsN blueprint from its git repo and publishes the controller entities | `entities` (true), `base_topic` (`heatpumpsn/controller`), `url` |
| `onboard` | same as `POST /rapi/ha/onboard` | `username`, `password`, `name`, `language`, `lifespan` |

```bash
bin/tbctl ha run mqtt '{"broker":"mosquitto","port":1883}'
bin/tbctl ha run bridge
bin/tbctl ha run heatpumpsn
```

`heatpumpsn` fetches
`https://github.com/gume/HeatpumpsN/.../homeassistant/blueprints/automation/heatpumpsn/heating_keepalive.yaml`
and writes it to `volumes/homeassistant/blueprints/automation/heatpumpsn/`, then reloads
automations. The blueprint repeats ON to a HeatpumpsN heating switch while it is on — the
firmware drops a circuit's demand when no ON arrives within `demand_timeout_s` (600 s).
Create one automation per switch from the blueprint (interval 120 s).

The same script publishes entities for the *pod*'s MQTT contract
(`heatpumpsn/controller/state/*` → `switch.heatpumpsn_controller_heating_loop_1`,
`sensor.heatpumpsn_controller_temp_boiler`, …) so the blueprint has switches to bind.
If you drive a real controller instead of the pod, skip it (`{"entities":false}`): the
firmware publishes its own discovery and two sources would fight.

While the pod runs with `HPN_HA_STUB=1` it emulates Home Assistant's keep-alive itself.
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

Every component of the scenario becomes one HA device (`ThermoBench <scenario>`), so a
dashboard shows the plant as it is described in the scenario file. Availability comes
from `{prefix}/{sim}/status` (`online`/`offline`, retained, with an MQTT last-will), so
the entities go *unavailable* when the simulator stops instead of showing stale values.

The mixer's pulsed controls are the reason the simulator supports a `pulse` topic: a
`button` press publishes `1` to `…/control/mixer1/pulse_open/pulse` and the simulator
opens the valve itself for that many seconds and releases it. No state is kept in HA.

In the scenario `heatpumpsn_house` the bridge creates 62 entities (17 components:
51 sensors, 4 binary sensors, 4 switches, 1 number, 2 buttons). Boolean sensors are
`binary_sensor` entities on purpose: as a numeric sensor Home Assistant rejects the
payload (`non-numeric value: True`).

The bridge also reads the retained discovery configs back on startup, so entities an
earlier run (or an older scenario) left behind are retired instead of piling up.

Controls reach the plant within one MQTT round trip:

```bash
# what the switch does under the hood, verified against the running stack
curl -X POST localhost:8091/rapi/exec -H 'Content-Type: application/json' \
  -d '{"service":"homeassistant","cmd":"curl -s -X POST -H \"Authorization: Bearer $TOKEN\" \
      -H \"Content-Type: application/json\" -d {\"entity_id\":\"switch.thermobench_heatpumpsn_house_boiler1_on\"} \
      http://127.0.0.1:8123/api/services/switch/turn_off"}'
curl localhost:8081/api/components/boiler1/controls      # -> {"on": false, "setpoint": 60}
```

## Endpoints

| endpoint | body | returns |
|---|---|---|
| `GET /rapi/ha` | – | url, port, reachable, onboarded, onboarding steps, username, `token_set`, version, scripts (`?reveal=1` adds the token) |
| `POST /rapi/ha/start` | – | `docker compose up -d` for the module, then status |
| `POST /rapi/ha/onboard` | `username`, `password`, `name`, `language`, `lifespan`, `wait` | url, username, token, version, `owner_created` |
| `POST /rapi/ha/token` | `token` | stored token + version |
| `GET /rapi/ha/scripts` | – | name + description per script |
| `POST /rapi/ha/scripts/<name>` | script parameters | script result |

Also in the OpenAPI document: <http://localhost:8091/rapi/docs> (tag *homeassistant*).

## Troubleshooting

| symptom | cause |
|---|---|
| `Home Assistant is not reachable at http://homeassistant:8123` | containers not up, or the module is not in `TB_MODULES` — `bin/tbctl up`, then `bin/tbctl status` |
| `the homeassistant module is not enabled: add it to TB_MODULES` | `bin/tbctl ha start` while the module is disabled in `config/tb.env` |
| `creating a long-lived token failed` | HA version without the websocket command, or an exec failure — check `bin/tbctl logs homeassistant` |
| entities stay `unavailable` | simulator stopped (`{prefix}/{sim}/status` = offline) or the bridge cannot reach the broker: `bin/tbctl logs ha-bridge` |
| entities of an old scenario linger | the bridge retires them on the next sync (it reads the retained configs back); if not, `docker restart thermobench-ha-bridge` and check `bin/tbctl logs ha-bridge` |
| `MQTT config flow failed … not a valid option` | HA changed the MQTT flow schema again; the payload is in `runtime/ha.py` (`script_mqtt`) |

Logs: `bin/tbctl logs homeassistant`, `bin/tbctl logs ha-bridge`. Both containers keep
their data under `volumes/` and can be reset by deleting `volumes/homeassistant` and
re-running onboarding.
