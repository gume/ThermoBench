# Scenario reference

> Part of the ThermoBench guides — index and task map: [docs/README.md](README.md).

A scenario is one YAML (or JSON) document that describes the plant: its components and
the connections between their ports. The simulator loads it, steps it, and exposes
everything over the API. Two scenarios ship with the repo:

| file | what it shows |
|---|---|
| [scenarios/demo_house.yaml](../scenarios/demo_house.yaml) | two circuits, mixer + radiator + floor + AC, all controls on the dashboard |
| [scenarios/heatpumpsn_house.yaml](../scenarios/heatpumpsn_house.yaml) | three circuits driven by the HeatpumpsN controller app, mixer before the pump, plus an air unit in the living room |

Machine-readable companion: `GET /api/scenario/schema` (JSON Schema, with the full
component catalogue under `x-component-types`) and `GET /api/component-types`.

## From a file to a running plant

A scenario is just a file; three calls take it live, and nothing is written to disk unless
you ask for it:

```bash
# 1. validate without touching the running simulation (rejected scenarios change nothing)
curl -s -X POST "http://localhost:8090/api/scenario?run=0" \
     -H 'Content-Type: text/yaml' --data-binary @my_house.yaml | jq

# 2. make it the active scenario, start the clock, and keep the file for later
curl -s -X POST "http://localhost:8090/api/scenario?run=1&save=1" \
     -H 'Content-Type: text/yaml' --data-binary @my_house.yaml | jq '.components'

# 3. drive it
curl -s http://localhost:8090/api/status | jq '{name, running, sim_time}'
curl -s http://localhost:8090/api/components/boiler1/controls | jq .controls
```

`?save=1` writes the upload into `scenarios/` (that is what makes it survive a container
restart, and what `TB_SCENARIO` can point at); without it the scenario only lives in
memory. Uploading is also how you switch scenarios at runtime — the MQTT mapping and the
Home Assistant bridge re-bind on their own. Lifecycle details (start/stop/restart, speed,
history): [SIMULATION.md](SIMULATION.md).

## Document structure

```yaml
name: my_house                 # drives MQTT topic names and the dashboard title
time:
  dt: 5                        # simulated seconds per step (default 1)
  tick_interval: 1.0           # wall-clock seconds between steps in live mode (default 1)
                               # time scale = dt / tick_interval
  max_dt: 10                   # internal sub-step limit for stability (default 10)
  history: 7200                # recorded points kept for /api/history and the chart
weather:
  outdoor_temp: -6.0           # default ambient for rooms that do not set their own
components: [...]              # see below
connections: [...]             # 'component.output_port' -> 'component.input_port'
mqtt:                          # optional: map external controller topics
  subscribe: [...]
  publish: [...]
```

Everything is validated before the scenario replaces the running one: unknown component
types, duplicate ids, unknown ports, wrong port direction and bad `mqtt` entries are
rejected with a message naming the offending component and port.

## Components

```yaml
- id: mixer1                   # unique id; used in connections and in the API paths
  type: mixer                  # registered component type
  params: {pulse_rate: 0.0069} # internal tunables: get/set/monitor, not the control contract
  controls: {pulse_open: false} # initial control values (optional)
```

Three groups of fields, all visible in the API:

* **controls** — writable from the dashboard, `POST /api/components/<id>/controls/<name>`
  and MQTT. Some are *momentary* (`momentary: true`): they auto-release after a
  `duration` instead of latching.
* **sensors** — read-only measurements, published every tick.
* **params** — internal tuning; readable and writable, but never part of the control
  contract a controller relies on.

### Starter kit

| type | controls | sensors | ports (in → / out →) |
|---|---|---|---|
| `boiler` | `on`, `heat_request`, `setpoint` | `supply_temp`, `tank_temp`, `burner_on`, `power_kw`, `energy_kwh` | `return_temp` (avg), `flow` (sum) / `supply_temp` |
| `pump` | `on` | `flow`, `running`, `power_w`, `energy_kwh` | — / `flow` |
| `mixer` | `pulse_open`, `pulse_close` (momentary) | `position`, `supply_temp` | `hot_temp`, `cold_temp` (avg) / `supply_temp` |
| `radiator` | — | `heat_kw`, `return_temp`, `mean_temp` | `supply_temp`, `flow`, `room_temp` / `return_temp`, `heat_kw` |
| `floor` | — | `heat_kw`, `slab_temp`, `return_temp` | `supply_temp`, `flow`, `room_temp` / `return_temp`, `heat_kw` |
| `ac` | `on`, `mode`, `setpoint` | `heat_kw`, `elec_kw`, `running`, `energy_kwh` | `room_temp` / `heat_kw` |
| `room` | — (no thermostat, no controls) | `temperature`, `heat_in_kw`, `loss_kw` | `heat_kw` (sum), `outdoor_temp` / `temperature` |

**The boiler has two switches.** `on` is the master switch: while it is on the boiler runs
and regulates its own burner inside the hysteresis band around `setpoint`, so the burner
cycles and the boiler stays on. `heat_request` is the contact an external thermostat or
controller closes: clearing it only stops the burner, the boiler keeps running and picks
the burner up again when the demand returns. With `on` off the burner is off and
unregulated, whatever `heat_request` says.

**Rooms are passive.** A room has no controls at all — no thermostat, nothing to switch: it
sums the heat its emitters deliver, loses heat through its envelope and publishes
`temperature`. What decides whether heating runs is a controller app (see
[CONTROLLERS.md](CONTROLLERS.md)) or, inside a room, the AC unit, which is the only
component with a room thermostat (`on`, `mode`, `hvac`, `setpoint`, `hysteresis_c`).

**The AC has its own thermometer.** `temp_measured` is what the unit believes the room
temperature is, and it is deliberately not `room.temperature`: the sensor model applies a
fixed bias (`sensor_offset_c`, default `0.6 K`), a first-order lag from the mass of the
sensing element (`sensor_tau_s`, default `120 s`) and gaussian noise from the ADC
(`sensor_noise_c`, default `0.15 K`). The noise is seeded from `sensor_seed` and the
component id, so a run repeats exactly. The thermostat regulates on the measured value,
not on the room, which is why an AC with a correct setpoint still cycles a little early or
late. Set `sensor_noise_c: 0` and `sensor_offset_c: 0` for an ideal sensor.

`hvac` is the mode as a thermostat sees it — `off` or `heat`. Writing it sets `on` and
`mode` together, and it follows them when they change, so a client can drive the unit
through the one control that matches the physical front panel. It is the control that
becomes the `climate` entity in Home Assistant (see [HOME_ASSISTANT.md](HOME_ASSISTANT.md)).

Scenarios that set `controls: {setpoint: …}` on a room are rejected — the room never had a
thermostat, so the loader refuses rather than silently ignoring it.

**Every pump carries its circuit's two pipe thermometers.** A pump moves water, it does not
make temperature, so both readings arrive over connections: `flow_temp` is the forward pipe
the pump pushes (the boiler outlet, or the mixer outlet when the mixer sits in front of the
pump), `return_temp` is the return pipe next to it, back from that circuit's emitters.
`delta_t` is the difference — what the circuit gave up.

```yaml
  # forward after the mixer, return from the manifold of that circuit's emitters
  - {from: mixer1.supply_temp, to: pump3.flow_temp}
  - {from: floor_bath.return_temp, to: pump3.return_temp}
```

`return_temp` combines with `average`, so several emitters coming back through one pipe read
as the mix; `flow_temp` takes a single source (`last`). Wire only one of them and the other
follows it, with no drop reported; wire neither and both keep their last reading — which is
what a pipe with no thermometer on it shows. The meters appear as ordinary sensors, in Home
Assistant as `sensor.<sim>_pump1_flow_temp` / `…_return_temp` / `…_delta_t`, and on the
drawing under each pump symbol.

Key parameters (full list and ranges: `GET /api/component-types`):

| type | parameters worth knowing |
|---|---|
| `boiler` | `rated_power_kw`, `tank_l`, `hysteresis_c`, `max_temp_c`, `standby_loss_kw`, `initial_tank_temp` |
| `pump` | `rated_flow_lpm`, `ramp_s`, `power_w`; its sensors are `flow`, `running`, `power_w`, `energy_kwh` and the two pipe thermometers `flow_temp` / `return_temp` / `delta_t` |
| `mixer` | `pulse_rate` (position per second while a pulse is active), `lag_s`, `initial_position`, `before_pump` (layout hint for the diagram) |
| `radiator` | `rated_power_kw`, `nominal_delta_t`, `exponent`, `circuit` (column in the diagram) |
| `floor` | `rated_power_kw`, `slab_capacity_kj_per_k`, `pipe_ua_w_per_k`, `floor_ua_w_per_k`, `circuit` |
| `ac` | `rated_heat_kw`, `cop`, `hysteresis_c`, `lag_s`, `sensor_offset_c`, `sensor_tau_s`, `sensor_noise_c`, `sensor_seed` |
| `room` | `volume_m3`, `ua_w_per_k`, `internal_capacity_kj_per_k`, `outdoor_temp`, `solar_gain_kw`, `initial_temp` |

## Connections

```yaml
connections:
  - {from: boiler1.supply_temp, to: mixer1.hot_temp}   # mapping form
  - [pump1.flow, rad_living.flow]                      # list form
```

An output port may feed several inputs (a boiler supplying three circuits); an input
port may take several connections, merged by the port's `combine` rule:

* `sum` — the boiler's `flow` (all pumps) or a room's `heat_kw` (all emitters)
* `average` — the boiler's `return_temp`, the mixer's `cold_temp`
* `last` — plain single-source values

Each tick the engine feeds every input from the previous tick's output snapshot and
then steps all components, so feedback loops have exactly one tick of delay.

### A complete circuit

```yaml
# forward: boiler -> mixer (hot port) -> pump -> floor pipes -> room
# return:  floor pipes -> boiler, and floor pipes -> mixer (cold port), the
#          recirculation the mixer blends in
- {from: boiler1.supply_temp, to: mixer1.hot_temp}
- {from: mixer1.supply_temp, to: floor_bath.supply_temp}
- {from: pump3.flow, to: floor_bath.flow}
- {from: pump3.flow, to: boiler1.flow}
- {from: floor_bath.return_temp, to: mixer1.cold_temp}
- {from: floor_bath.return_temp, to: boiler1.return_temp}
- {from: bathroom.temperature, to: floor_bath.room_temp}
- {from: floor_bath.heat_kw, to: bathroom.heat_kw}
```

The pump only carries flow; the temperature path goes through the mixer into the
emitter. That models both plumbing orders. The order drawn on the dashboard comes from
the mixer's `before_pump` parameter (`true` = boiler → mixer → pump → emitter).

## `mqtt:` — mapping an external controller's topics

The simulator always publishes its own generic topics
(`<prefix>/<scenario>/sensors/...`, see [API.md](API.md#mqtt)). Controllers usually
speak a contract of their own, so the scenario can translate:

```yaml
mqtt:
  subscribe:                     # external topic -> simulator control
    - topic: "heatpumpsn/controller/state/heater_physical"
      component: boiler1
      control: heat_request       # the controller's relay is the boiler's heat demand,
                                  # not its master switch (`on`)
      kind: bool                 # bool: ON/OFF/1/0/true/false; number: plain text; string
      on: "ON"                   # optional: payload words for true/false
      off: "OFF"
    - topic: "plant/setpoint/+"
      component: boiler1
      control: setpoint
      kind: number
      scale: 0.5                 # value = payload * scale + offset
      offset: 0
  publish:                       # simulator sensor -> external topic
    - topic: "heatpumpsn/controller/sim/temp_boiler"
      component: boiler1
      sensor: supply_temp
      decimals: 2
      retain: false
```

* Topics support MQTT wildcards `+` and `#`.
* `subscribe` rules are applied before the generic simulator topics, so a mapping may
  reuse a topic the generic scheme also uses.
* The mapping is rebuilt when a scenario is uploaded or restarted; the bridge drops the
  old subscriptions and subscribes the new ones.
* Both sides are optional: a scenario with no `mqtt:` section simply has no mapping.

The full, working example is the HeatpumpsN mapping in
[scenarios/heatpumpsn_house.yaml](../scenarios/heatpumpsn_house.yaml) — documented in
[CONTROLLERS.md](CONTROLLERS.md).

## Time and speed

`dt` is simulated seconds per step, `tick_interval` the wall clock between steps:

| goal | setting |
|---|---|
| watch a slow thermal plant | `dt: 5, tick_interval: 1.0` → 5x |
| controller-in-the-loop demo | `dt: 2, tick_interval: 2` → 1x (external controller timers line up) |
| faster plant response | `dt: 2, tick_interval: 0.5` → 4x (a real-time controller then runs in a different clock) |
| manual stepping / tests | stop the clock, `POST /api/sim/step {"steps": N}` |

Valve travel and controller timers are configured in seconds; keep `dt` small enough
that a full stroke stays smooth (`pulse_rate = 1 / travel_seconds`).

## Writing your own component type

```python
from thermobench.component import Component, FieldSpec, PortSpec, register

@register
class HeatPump(Component):
    type_name = "heatpump"
    controls = {"on": FieldSpec("bool", True),
                "setpoint": FieldSpec("number", 55.0, 5, 90, "°C")}
    sensors = {"supply_temp": FieldSpec("number", 20.0, unit="°C"),
               "cop": FieldSpec("number", 4.0)}
    params = {"rated_heat_kw": FieldSpec("number", 8.0, 0, 100, "kW")}
    input_ports = {"return_temp": PortSpec("input", "number", "°C", combine="average"),
                   "flow": PortSpec("input", "number", "L/min")}
    output_ports = {"supply_temp": PortSpec("output", "number", "°C")}

    def step(self, dt, inputs):
        ...  # read self._controls / self._params, write self._sensors / self._outputs
```

Import the Python module that defines it before the scenario is loaded (e.g. from
`thermobench/components/__init__.py`), then use `type: heatpump`. The new type shows up
in `/api/component-types`, in the scenario schema and on the dashboard automatically.
