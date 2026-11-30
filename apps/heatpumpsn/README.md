# HeatpumpsN controller (emulation)

The ESP32 firmware from [gume/HeatpumpsN](https://github.com/gume/HeatpumpsN) ported to
Python and stripped of its hardware: it keeps the control logic and the MQTT contract,
and reads its three temperature probes from the simulator over MQTT instead of DS18B20
sensors.

```bash
bin/tbctl ctl heatpumpsn up
docker compose logs -f heatpumpsn
```

## MQTT contract

Base topic `heatpumpsn/controller` (`HPN_BASE_TOPIC`).

| direction | topic | payload |
|---|---|---|
| out | `state/heater_physical` | `ON`/`OFF` |
| out | `state/pump_1_physical`, `state/pump_2_physical`, `state/floor_pump_physical` | `ON`/`OFF` |
| out | `state/mixer_open`, `state/mixer_close` | `ON`/`OFF` while the motor runs (extension) |
| out | `state/mixer_position` | opening in whole percent |
| out | `state/heating_loop_1`, `state/heating_loop_2`, `state/floor_heating` | effective demand |
| out | `state/temp_boiler`, `state/temp_mix`, `state/temp_return` | °C, 2 decimals |
| out | `state/floor_setpoint`, `state/mixer_pos_age`, `state/integrator`, `state/mix_target_pos`, `state/flush_state`, `state/divergence`, `state/system_error_code` | telemetry |
| out | `status` | `online` (retained, LWT `offline`) |
| in | `sim/temp_boiler`, `sim/temp_mix`, `sim/temp_return` | °C — the probes |
| in | `cmd/heating_loop_1`, `cmd/heating_loop_2`, `cmd/floor_heating` | `ON`/`OFF`; repeat as keep-alive (600 s timeout) |
| in | `cmd/floor_setpoint` | 15…50 °C, snapped to 0.5 K |

## Environment

| variable | default | meaning |
|---|---|---|
| `MQTT_HOST` / `MQTT_PORT` | `mosquitto` / `1883` | broker |
| `HPN_BASE_TOPIC` | `heatpumpsn/controller` | topic prefix |
| `HPN_HA_STUB` | `1` | publish the Home Assistant keep-alive `ON`s itself (no HA in the stack) |
| `HPN_FLOOR_SETPOINT` | `35` | initial floor setpoint |
| `HPN_TICK_S` | `2` | control tick, as in the firmware |
| `HPN_TRAVEL_TIME_MS` | `145000` | valve full stroke |

## Logic

`controller.py` contains the port of `firmware/src/l1_safety.cpp` and
`firmware/src/l2_control.cpp`: demand keep-alive, pump after-run, warm-up flush, ΔT
collapse pause, soft overshoot, the feedforward + PI mixer loop, the dead-reckoned valve
servo and the heater anti-short-cycle. The rules are tabulated in
[docs/CONTROLLERS.md](../../docs/CONTROLLERS.md#emulated-logic); the pure `HeatpumpsN`
class has no MQTT inside, so `tests/test_heatpumpsn.py` drives it directly.

## Scenario

[scenarios/heatpumpsn_house.yaml](../../scenarios/heatpumpsn_house.yaml): three
circuits, two radiator loops and one floor loop with the **mixer before the pump**, plus
the `mqtt:` mapping that connects the topics above to the plant
(`boiler1.on`, `pump1..3.on`, `mixer1.pulse_open/pulse_close` in; `temp_boiler`,
`temp_mix`, `temp_return` out).
