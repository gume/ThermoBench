"""HeatpumpsN controller emulation.

The real controller is ESP32 firmware (``~/Work/HeatpumpsN``): it reads three DS18B20
probes, drives a heater relay, three pump relays and a three-way mixer with an
open/close motor, and talks to Home Assistant over MQTT.

This module keeps the firmware's control logic and MQTT contract, and replaces the
hardware with MQTT:

  temperature probes   <- <base>/sim/temp_boiler | sim/temp_mix | sim/temp_return
  heater/pump relays   -> <base>/state/heater_physical | pump_1_physical |
                          pump_2_physical | floor_pump_physical
  mixer motor relays   -> <base>/state/mixer_open | state/mixer_close   (extension:
                          the firmware has no state topic for the motor relays; its
                          position dead-reckoning is published as state/mixer_position)
  HA commands          <- <base>/cmd/heating_loop_1 | cmd/heating_loop_2 |
                          cmd/floor_heating | cmd/floor_setpoint

Imported firmware rules (see the firmware sources cited in the comments):

* L2 demand keep-alive: a repeated ON refreshes the demand, a demand not refreshed for
  ``demand_timeout_s`` is dropped, the raw intent stays so the next ON re-arms at once.
* L2 pump after-run: when a circuit demand ends while its pump runs, the pump stays
  requested for ``pump_stop_after_heating_s``; the heater never follows the after-run.
* L2 floor warm-up flush: a floor demand that starts while the floor pump is idle opens
  the mixer for ``start_flush_ms`` but caps the position at ``flush_max_pos``.
* L2 delta-T collapse: forward at setpoint, delta-T below ``min_useful_delta_t`` for
  60 s -> pause the floor for ``floor_pause_duration_s``.
* L2 long pause: heater requested with no pump running for ``long_pause_s`` -> off.
* L2 soft overshoot: forward >= setpoint + 3 K -> latch, drive the mixer to 40 %,
  recover at setpoint - 1 K.
* L2 mixer control: feedforward on (boiler, return, radiator coupling) + PI on the
  delay-predicted forward temperature, hold position inside the temperature deadband,
  max 10 % target change per tick, clamp to [mix_min_open_pct, mix_max_open_pct].
* L1 valve servo: dead-reckoned position, full stroke ``travel_time_ms``, stop when the
  target is reached or the position deadband is inside.
* L1 anti-short-cycle: the heater does not restart within ``boiler_min_off_ms``.

Deliberate omissions (hardware supervision without a meaning here): pump current
plausibility, relay-weld detection, encoder resync/homing, MPC path, DHW inference.
"""
from __future__ import annotations

import json
import math
import os
import signal
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Optional

CIRCUITS = ("rad1", "rad2", "floor")

ON_VALUES = {"on", "1", "true"}
OFF_VALUES = {"off", "0", "false"}

ERR_OK = 0
ERR_HA_KEEPALIVE_TIMEOUT = 1101
ERR_MIX_OVERSHOOT = 1310


def parse_on_off(value: str) -> Optional[bool]:
    text = str(value).strip().lower()
    if text in ON_VALUES:
        return True
    if text in OFF_VALUES:
        return False
    return None


def clampf(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


@dataclass
class Config:
    """Firmware defaults (firmware/src/config.cpp)."""

    base_topic: str = "heatpumpsn/controller"
    tick_s: float = 2.0

    # Hardware / actuator
    setpoint_default: float = 35.0
    deadband_pos: float = 0.02
    deadband_temp: float = 2.0
    travel_time_ms: int = 145000
    mix_max_open_pct: int = 85
    mix_min_open_pct: int = 40
    mix_overshoot_delta_c: float = 3.0
    mix_overshoot_recovery_c: float = 1.0
    mix_overshoot_target_pct: int = 40

    # Timing
    boiler_min_off_ms: int = 180000
    demand_timeout_s: int = 600
    pump_stop_after_heating_s: int = 300
    long_pause_s: int = 600
    start_flush_ms: int = 30000
    flush_max_pos: float = 0.20
    min_useful_delta_t: float = 2.0
    floor_pause_duration_s: int = 900

    # Control loop
    delay_s: float = 120.0
    ff_boiler: float = 0.47
    ff_return: float = 0.87
    kp: float = 0.5
    ki: float = 0.02
    rad_coupling_ff: float = -1.5
    mix_ff_offset: float = 6.75
    integrator_limit: float = 0.35
    max_target_step: float = 0.10
    delta_t_debounce_s: float = 60.0
    delta_t_setpoint_band_k: float = 2.0

    # Connectivity
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_user: str = ""
    mqtt_pass: str = ""
    client_id: str = "heatpumpsn-controller"
    ha_stub: bool = True
    ha_stub_interval_s: float = 300.0
    publish_interval_s: float = 1.0


class HeatpumpsN:
    """Pure control logic: feed it temperatures and HA commands, tick it."""

    def __init__(self, cfg: Optional[Config] = None):
        self.cfg = cfg or Config()
        self.now_s = 0.0
        # inputs
        self.t_boiler: Optional[float] = None
        self.t_mix: Optional[float] = None
        self.t_return: Optional[float] = None
        self.gradient_mix = 0.0
        self.floor_setpoint = self.cfg.setpoint_default
        # HA intents + keep-alive
        self.intended: Dict[str, bool] = {c: False for c in CIRCUITS}
        self.demand_age: Dict[str, float] = {c: 0.0 for c in CIRCUITS}
        self.after_run_age: Dict[str, float] = {c: 0.0 for c in CIRCUITS}
        # coordinated requests
        self.demand: Dict[str, bool] = {c: False for c in CIRCUITS}
        self.requested: Dict[str, bool] = {c: False for c in CIRCUITS}
        self.pump_phys: Dict[str, bool] = {c: False for c in CIRCUITS}
        self.heater_requested = False
        self.heater_phys = False
        self.heater_off_s = 0.0
        self.error_code = ERR_OK
        # mixer
        self.pos_est_dr = 0.0
        self.pos_age_s = 0.0
        self.mix_target_pos = 0.0
        self.mix_dir = 0
        self.mix_motion = False
        self.mix_ceiling = self.cfg.mix_max_open_pct / 100.0
        self.integrator = 0.0
        self.overshoot = False
        self.flush_active = False
        self.flush_end_s = 0.0
        self.pause_active = False
        self.pause_end_s = 0.0
        self.delta_low_since_s: Optional[float] = None
        self.long_pause_since_s: Optional[float] = None
        self.floor_req_prev = False
        # diagnostics
        self.flush_state = "idle"
        self.divergence = "none"
        # observers for the transport layer
        self.listeners: list = []
        self.log: list = []

    # ---- inputs -----------------------------------------------------------
    def set_temperature(self, role: str, value: float) -> None:
        if role not in ("boiler", "mix", "return"):
            raise ValueError(f"unknown temperature role '{role}'")
        value = float(value)
        if role == "mix":
            if self.t_mix is not None and value != self.t_mix:
                self.gradient_mix = (value - self.t_mix) / max(self.cfg.tick_s, 1e-6)
            self.t_mix = value
        elif role == "boiler":
            self.t_boiler = value
        else:
            self.t_return = value

    def handle_command(self, suffix: str, payload: str) -> bool:
        """Apply one ``<base>/<suffix>`` command. Returns True when accepted."""
        suffix = suffix.strip("/")
        if suffix in ("cmd/heating_loop_1", "cmd/heating_loop_2", "cmd/floor_heating"):
            on = parse_on_off(payload)
            if on is None:
                self._log(f"command rejected on {suffix}: expected ON/OFF")
                return False
            circuit = {"cmd/heating_loop_1": "rad1", "cmd/heating_loop_2": "rad2",
                       "cmd/floor_heating": "floor"}[suffix]
            self.intended[circuit] = on
            self.demand_age[circuit] = 0.0  # every accepted command refreshes keep-alive
            self._log(f"MQTT {suffix[4:]} = {'ON' if on else 'OFF'}")
            return True
        if suffix == "cmd/floor_setpoint":
            try:
                raw = float(str(payload).strip())
            except ValueError:
                self._log("MQTT setpoint rejected: not a number")
                return False
            if not (15.0 <= raw <= 50.0):
                self._log("MQTT setpoint rejected: out of range")
                return False
            self.floor_setpoint = round(raw / 0.5) * 0.5  # 0.5 K grid, as HA offers
            self._log(f"MQTT floor setpoint = {self.floor_setpoint:.1f} C")
            return True
        self._log(f"unhandled command {suffix}")
        return False

    # ---- derived helpers ---------------------------------------------------
    @property
    def minimum(self) -> float:
        return min(self.cfg.mix_min_open_pct / 100.0, self.ceiling)

    @property
    def ceiling(self) -> float:
        return clampf(self.mix_ceiling or self.cfg.mix_max_open_pct / 100.0, 0.01, 1.0)

    @property
    def radiator_active(self) -> bool:
        return (self.requested["rad1"] or self.requested["rad2"]
                or self.pump_phys["rad1"] or self.pump_phys["rad2"])

    def _log(self, message: str) -> None:
        self.log.append((self.now_s, message))
        del self.log[:-200]

    # ---- one control tick --------------------------------------------------
    def tick(self, dt_s: Optional[float] = None) -> None:
        cfg = self.cfg
        dt = cfg.tick_s if dt_s is None else float(dt_s)
        self.now_s += dt

        self._service_overshoot()

        stale = {c: self._update_demand_age(c, dt) for c in CIRCUITS}
        any_stale = any(stale.values())
        demand = {c: self.intended[c] and not stale[c] for c in CIRCUITS}
        self.demand = demand
        div = "demand_loss" if any_stale else "none"
        if any_stale and self.error_code == ERR_OK:
            self.error_code = ERR_HA_KEEPALIVE_TIMEOUT

        req = dict(demand)

        # delta-T collapse pause (held, restart goes through a fresh flush)
        if self.pause_active:
            if not demand["floor"] or self.now_s >= self.pause_end_s:
                self.pause_active = False
                self.flush_state = "idle"
            else:
                req["floor"] = False
                self.flush_state = "paused_delta_t"
                div = "floor_delta_t_collapsed"

        # warm-up flush when a floor demand starts on an idle pump
        if req["floor"] and not self.floor_req_prev and not self.pump_phys["floor"]:
            self.flush_active = True
            self.flush_end_s = self.now_s + cfg.start_flush_ms / 1000.0
            self.flush_state = "active"
        elif not req["floor"]:
            self.flush_active = False
            if not self.pause_active:
                self.flush_state = "idle"
        if self.flush_active and self.now_s >= self.flush_end_s:
            self.flush_active = False
            self.flush_state = "idle"

        # delta-T collapse detection
        if (not self.pause_active and req["floor"] and not self.flush_active
                and self.t_mix is not None and self.t_return is not None):
            delta = self.t_mix - self.t_return
            at_setpoint = self.t_mix >= self.floor_setpoint - cfg.delta_t_setpoint_band_k
            if at_setpoint and delta < cfg.min_useful_delta_t:
                if self.delta_low_since_s is None:
                    self.delta_low_since_s = self.now_s
                elif self.now_s - self.delta_low_since_s >= cfg.delta_t_debounce_s:
                    req["floor"] = False
                    self.mix_target_pos = 0.0
                    self.flush_state = "paused_delta_t"
                    div = "floor_delta_t_collapsed"
                    self.pause_active = True
                    self.pause_end_s = self.now_s + cfg.floor_pause_duration_s
                    self.delta_low_since_s = None
                    self._log("Floor delta-T collapsed; planned floor pause")
            else:
                self.delta_low_since_s = None
        elif not req["floor"]:
            self.delta_low_since_s = None

        req_heater = req["floor"] or req["rad1"] or req["rad2"]

        # heater on with no pump running for too long -> stop it
        any_pump = self.pump_phys["floor"] or self.pump_phys["rad1"] or self.pump_phys["rad2"]
        if req_heater and not any_pump:
            if self.long_pause_since_s is None:
                self.long_pause_since_s = self.now_s
            elif self.now_s - self.long_pause_since_s >= cfg.long_pause_s:
                req_heater = False
                div = "long_pause"
        else:
            self.long_pause_since_s = None

        # board-managed pump after-run
        after_run = False
        if self.pause_active:
            self.after_run_age["floor"] = cfg.pump_stop_after_heating_s
            self.requested["floor"] = False
        else:
            after_run |= self._service_after_run("floor", req["floor"], dt)
        after_run |= self._service_after_run("rad1", req["rad1"], dt)
        after_run |= self._service_after_run("rad2", req["rad2"], dt)
        if after_run and div == "none" and not any_stale:
            div = "after_run"

        self.heater_requested = req_heater
        self._apply_heater()
        for circuit in CIRCUITS:
            self.pump_phys[circuit] = self.requested[circuit]

        self._service_mixer_control(req["floor"], self.flush_active)
        self._service_valve(dt)

        self.divergence = div
        self.floor_req_prev = req["floor"]
        if not any_stale and self.error_code == ERR_HA_KEEPALIVE_TIMEOUT:
            self.error_code = ERR_OK
        for cb in self.listeners:
            cb(self)

    # ---- firmware rule helpers --------------------------------------------
    def _update_demand_age(self, circuit: str, dt: float) -> bool:
        if not self.intended[circuit]:
            self.demand_age[circuit] = 0.0
            return False
        self.demand_age[circuit] += dt
        return (self.cfg.demand_timeout_s > 0
                and self.demand_age[circuit] >= self.cfg.demand_timeout_s)

    def _service_after_run(self, circuit: str, demand: bool, dt: float) -> bool:
        limit = self.cfg.pump_stop_after_heating_s
        if demand:
            self.after_run_age[circuit] = 0.0
            self.requested[circuit] = True
            return False
        was_running = self.requested[circuit] or self.pump_phys[circuit]
        if not was_running or limit == 0:
            self.after_run_age[circuit] = 0.0
            self.requested[circuit] = False
            return False
        age = self.after_run_age[circuit]
        if age >= limit:
            self.requested[circuit] = False
            return False
        age = min(age + dt, limit)
        self.after_run_age[circuit] = age
        self.requested[circuit] = age < limit
        return True

    def _apply_heater(self) -> None:
        cfg = self.cfg
        want = self.heater_requested
        if (want and not self.heater_phys and cfg.boiler_min_off_ms > 0
                and (self.now_s - self.heater_off_s) * 1000.0 < cfg.boiler_min_off_ms):
            want = False  # anti-short-cycle backstop
            self.divergence = "anti_short_cycle"
        if not want and self.heater_phys:
            self.heater_off_s = self.now_s
        self.heater_phys = want

    def _service_overshoot(self) -> None:
        cfg = self.cfg
        if self.t_mix is None:
            self.overshoot = False
            return
        if not self.overshoot:
            if self.t_mix >= self.floor_setpoint + cfg.mix_overshoot_delta_c:
                self.overshoot = True
                self.error_code = ERR_MIX_OVERSHOOT
                self._log("Mixer forward above setpoint + delta; reducing opening")
        elif self.t_mix <= self.floor_setpoint - cfg.mix_overshoot_recovery_c:
            self.overshoot = False
            if self.error_code == ERR_MIX_OVERSHOOT:
                self.error_code = ERR_OK
            self._log("Mixer forward recovered; normal control resumed")

    def _service_mixer_control(self, floor_demand: bool, flush_active: bool) -> None:
        cfg = self.cfg
        setpoint = self.floor_setpoint
        ceiling = self.ceiling
        minimum = self.minimum

        if self.mix_target_pos > ceiling:
            self.mix_target_pos = ceiling

        if not floor_demand:
            self.mix_target_pos = 0.0  # the minimum never blocks a close
            return

        if self.overshoot:
            self.mix_target_pos = min(cfg.mix_overshoot_target_pct / 100.0, ceiling)
            return

        boiler = self.t_boiler if self.t_boiler is not None else setpoint + 10.0
        ret = self.t_return if self.t_return is not None else setpoint - 5.0
        measured = self.t_mix if self.t_mix is not None else setpoint
        rad = 1.0 if self.radiator_active else 0.0

        hot_span = cfg.ff_boiler * boiler - cfg.ff_return * ret
        pos_ff = 0.0
        if abs(hot_span) > 1.0:
            pos_ff = (setpoint - cfg.mix_ff_offset + cfg.rad_coupling_ff * rad
                      - cfg.ff_return * ret) / hot_span
        pos_ff = clampf(pos_ff, 0.0, 1.0)

        predicted = measured + self.gradient_mix * cfg.delay_s
        error = setpoint - predicted
        supply_ok = boiler >= setpoint + cfg.deadband_temp
        gated = (not supply_ok) or (not self.heater_requested) or flush_active

        if gated:
            self.integrator *= 0.98
        elif abs(error) > cfg.deadband_temp:
            self.integrator += cfg.ki * error
        self.integrator = clampf(self.integrator, -cfg.integrator_limit,
                                 cfg.integrator_limit)

        if not flush_active and abs(error) <= cfg.deadband_temp:
            self.mix_target_pos = max(min(self.pos_est_dr, ceiling), minimum)
            return

        target = pos_ff + cfg.kp * error + self.integrator
        if flush_active:
            target = min(target, cfg.flush_max_pos)
        target = clampf(target, self.pos_est_dr - cfg.max_target_step,
                        self.pos_est_dr + cfg.max_target_step)
        if not flush_active and target < minimum:
            target = minimum
        self.mix_target_pos = clampf(target, 0.0, ceiling)

    def _service_valve(self, dt: float) -> None:
        """L1 motor relay sequence and dead-reckoned position."""
        cfg = self.cfg
        ceiling = self.ceiling
        target = clampf(self.mix_target_pos, 0.0, 1.0)
        if target > ceiling:
            target = ceiling
        travel_s = max(cfg.travel_time_ms, 1) / 1000.0

        if self.mix_motion:
            step = dt / travel_s
            nxt = self.pos_est_dr + (step if self.mix_dir > 0 else -step)
            stop = False
            if nxt <= 0.0:
                nxt, stop = 0.0, True
            elif nxt >= 1.0:
                nxt, stop = 1.0, True
            if self.mix_dir > 0 and nxt >= ceiling:
                nxt, stop = ceiling, True
            elif self.mix_dir > 0 and nxt >= target:
                stop = True
            elif self.mix_dir < 0 and nxt <= target:
                stop = True
            moved = abs(nxt - self.pos_est_dr)
            self.pos_est_dr = nxt
            self.pos_age_s += moved * travel_s
            if stop:
                self.mix_motion = False
                self.mix_dir = 0
            return

        error = target - self.pos_est_dr
        if abs(error) <= cfg.deadband_pos:
            return
        self.mix_motion = True
        self.mix_dir = 1 if error > 0 else -1

    # ---- snapshot ----------------------------------------------------------
    def snapshot(self) -> dict:
        st = self
        return {
            "state/heating_loop_1": st.demand["rad1"],
            "state/heating_loop_2": st.demand["rad2"],
            "state/floor_heating": st.demand["floor"],
            "state/pump_1_physical": st.pump_phys["rad1"],
            "state/pump_2_physical": st.pump_phys["rad2"],
            "state/floor_pump_physical": st.pump_phys["floor"],
            "state/heater_physical": st.heater_phys,
            "state/mixer_open": st.mix_motion and st.mix_dir > 0,
            "state/mixer_close": st.mix_motion and st.mix_dir < 0,
            "state/mixer_position": str(int(round(clampf(st.pos_est_dr, 0.0, 1.0) * 100))),
            "state/mixer_pos_age": st.pos_age_s,
            "state/temp_boiler": st.t_boiler,
            "state/temp_mix": st.t_mix,
            "state/temp_return": st.t_return,
            "state/floor_setpoint": st.floor_setpoint,
            "state/integrator": st.integrator,
            "state/mix_target_pos": st.mix_target_pos,
            "state/flush_state": st.flush_state,
            "state/divergence": st.divergence,
            "state/system_error_code": st.error_code,
        }


class MqttNode:
    """MQTT transport for the emulated controller (paho-mqtt)."""

    def __init__(self, cfg: Config, client=None):
        self.cfg = cfg
        self.ctrl = HeatpumpsN(cfg)
        self.client = client
        self._last: Dict[str, object] = {}
        self._tick_at = 0.0
        self._publish_at = 0.0
        self._stub_at = 0.0

    # ---- paho wiring -------------------------------------------------------
    def connect(self) -> None:
        import paho.mqtt.client as mqtt

        # paho 2.x wants the callback API version; 1.x only knows the old signature
        if hasattr(mqtt, "CallbackAPIVersion"):
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                 client_id=self.cfg.client_id, clean_session=True)
        else:
            client = mqtt.Client(client_id=self.cfg.client_id, clean_session=True)
        if self.cfg.mqtt_user:
            client.username_pw_set(self.cfg.mqtt_user, self.cfg.mqtt_pass)
        will = f"{self.cfg.base_topic}/status"
        client.will_set(will, "offline", retain=True)
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        self.client = client
        # the broker may live in a module container that starts later, or elsewhere
        while True:
            try:
                client.connect(self.cfg.mqtt_host, self.cfg.mqtt_port, keepalive=30)
                client.loop_start()
                return
            except Exception as e:
                print(f"[hpn] mqtt connect to {self.cfg.mqtt_host}:{self.cfg.mqtt_port} "
                      f"failed ({e}); retrying in 5s", flush=True)
                time.sleep(5)

    def _on_connect(self, client, userdata, flags, reason, properties=None):
        failed = getattr(reason, "is_failure", None)
        if failed is None:
            failed = reason != 0
        if failed:
            print(f"[hpn] mqtt connect failed: {reason}", flush=True)
            return
        base = self.cfg.base_topic
        client.subscribe(f"{base}/cmd/#")
        for role in ("boiler", "mix", "return"):
            client.subscribe(f"{base}/sim/temp_{role}")
        client.publish(f"{base}/status", "online", retain=True)
        print(f"[hpn] connected to {self.cfg.mqtt_host}:{self.cfg.mqtt_port} "
              f"base={base}", flush=True)

    def _on_message(self, client, userdata, msg):
        base = self.cfg.base_topic
        payload = msg.payload.decode(errors="replace").strip()
        topic = msg.topic
        if topic.startswith(f"{base}/sim/temp_"):
            role = topic.rsplit("/sim/temp_", 1)[1]
            try:
                self.ctrl.set_temperature(role, float(payload))
            except ValueError:
                print(f"[hpn] bad temperature on {topic}: {payload!r}", flush=True)
            return
        if topic.startswith(f"{base}/cmd/"):
            self.ctrl.handle_command(topic[len(base) + 1:], payload)

    # ---- periodic work -----------------------------------------------------
    def poll(self) -> None:
        now = time.monotonic()
        if self._tick_at == 0.0:
            self._tick_at, self._publish_at, self._stub_at = (now, now,
                                                              now - self.cfg.ha_stub_interval_s)
        while now - self._tick_at >= self.cfg.tick_s:
            self.ctrl.tick(self.cfg.tick_s)
            self._tick_at += self.cfg.tick_s
        if self.cfg.ha_stub and now - self._stub_at >= self.cfg.ha_stub_interval_s:
            self._publish_ha_stub()
            self._stub_at = now
        if now - self._publish_at >= self.cfg.publish_interval_s:
            self.publish()
            self._publish_at = now

    def _publish_ha_stub(self) -> None:
        """Emulate Home Assistant's retained ON keep-alive for all three circuits.

        The firmware only accepts a circuit demand while HA repeats ON inside
        ``demand_timeout_s``; a demo with no HA needs someone to send those.
        """
        if self.client is None:
            return
        base = self.cfg.base_topic
        for suffix in ("heating_loop_1", "heating_loop_2", "floor_heating"):
            self.client.publish(f"{base}/cmd/{suffix}", "ON", retain=True)
        self.client.publish(f"{base}/cmd/floor_setpoint",
                            f"{self.ctrl.floor_setpoint:.1f}", retain=True)

    def publish(self) -> None:
        if self.client is None:
            return
        base = self.cfg.base_topic
        for key, value in self.ctrl.snapshot().items():
            if value is None:
                continue
            if isinstance(value, bool):
                payload = "ON" if value else "OFF"
            elif isinstance(value, float):
                if key.startswith("state/temp_"):
                    payload = f"{value:.2f}"
                else:
                    payload = f"{value:.2f}"
            else:
                payload = str(value)
            if self._last.get(key) == payload:
                continue
            retain = not key.startswith("state/mixer_pos_age")
            if self.client.publish(f"{base}/{key}", payload, retain=retain):
                self._last[key] = payload


def config_from_env() -> Config:
    cfg = Config()
    env = os.environ
    cfg.mqtt_host = env.get("MQTT_HOST", cfg.mqtt_host)
    cfg.mqtt_port = int(env.get("MQTT_PORT", cfg.mqtt_port))
    cfg.mqtt_user = env.get("MQTT_USER", cfg.mqtt_user)
    cfg.mqtt_pass = env.get("MQTT_PASS", cfg.mqtt_pass)
    cfg.base_topic = env.get("HPN_BASE_TOPIC", cfg.base_topic).strip("/")
    cfg.client_id = env.get("HPN_CLIENT_ID", cfg.client_id)
    cfg.ha_stub = env.get("HPN_HA_STUB", "1" if cfg.ha_stub else "0").lower() in ON_VALUES
    cfg.setpoint_default = float(env.get("HPN_FLOOR_SETPOINT", cfg.setpoint_default))
    cfg.travel_time_ms = int(env.get("HPN_TRAVEL_TIME_MS", cfg.travel_time_ms))
    cfg.tick_s = float(env.get("HPN_TICK_S", cfg.tick_s))
    return cfg


def main(argv=None) -> int:
    cfg = config_from_env()
    node = MqttNode(cfg)
    node.ctrl.floor_setpoint = cfg.setpoint_default
    print(f"[hpn] HeatpumpsN emulation: base={cfg.base_topic} tick={cfg.tick_s}s "
          f"travel={cfg.travel_time_ms}ms ha_stub={cfg.ha_stub}", flush=True)

    stopping = {"flag": False}

    def _stop(signum, frame):
        stopping["flag"] = True
        try:
            node.client.publish(f"{cfg.base_topic}/status", "offline", retain=True)
            node.client.loop_stop()
        except Exception:
            pass

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    node.connect()
    while not stopping["flag"]:
        try:
            node.poll()
        except Exception as e:  # keep the pod alive across broker hiccups
            print(f"[hpn] poll error: {e}", flush=True)
        time.sleep(0.2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
