"""Simulator -> Home Assistant bridge (MQTT discovery).

Every component of the running scenario becomes a Home Assistant device, and every
sensor and control becomes an entity. Nothing is copied: the entities point at the
simulator's own MQTT topics, so there is one source of truth and no polling.

  sensor    {prefix}/{sim}/sensors/{component}/{sensor}
  switch    {prefix}/{sim}/controls/{component}/{control}   (bool controls)
  number    {prefix}/{sim}/controls/{component}/{control}   (numeric controls)
  button    {prefix}/{sim}/control/{component}/{control}/pulse  (momentary controls)

The component metadata (which sensors and controls exist, their units and ranges)
comes from the simulator's REST API, so the bridge follows scenario switches: it
republishes the discovery configs and retires the entities of the old scenario.

Home Assistant must have the MQTT integration set up with discovery enabled; the
runtime API does that for you (POST /rapi/ha/scripts/mqtt).
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import urllib.request

import paho.mqtt.client as mqtt

SIM_URL = os.environ.get("SIM_URL", "http://simulator:8080").rstrip("/")
MQTT_HOST = os.environ.get("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
PREFIX = os.environ.get("TB_MQTT_PREFIX", "thermobench").strip("/")
DISCOVERY = os.environ.get("HA_DISCOVERY_PREFIX", "homeassistant").strip("/")
INTERVAL = float(os.environ.get("BRIDGE_INTERVAL", "10"))
ONESHOT = os.environ.get("BRIDGE_ONESHOT", "").lower() in ("1", "true", "yes")
# the HeatpumpsN controller contract gets entities too; 0 when the real firmware is
# on the network, because that publishes its own discovery entries
HPN_ENTITIES = os.environ.get("HPN_ENTITIES", "1").lower() not in ("0", "false", "no")

# unit -> (device_class, state_class) for the entities that have one
UNITS = {
    "°C": ("temperature", "measurement"),
    "kW": ("power", "measurement"),
    "W": ("power", "measurement"),
    "kWh": ("energy", "total_increasing"),
    "L/min": ("volume_flow_rate", "measurement"),
    "m3/h": ("volume_flow_rate", "measurement"),
    "%": (None, "measurement"),
}

# Home Assistant wants a bare C or F on a climate entity, not the display unit
TEMP_UNITS = {"°C": "C", "C": "C", "°F": "F", "F": "F"}

_stop = False


def log(msg: str) -> None:
    print(f"[ha-bridge] {msg}", flush=True)


def slug(text: str) -> str:
    out = "".join(c if c.isalnum() else "_" for c in str(text)).strip("_").lower()
    return out or "x"


def label(text: str) -> str:
    return str(text).replace("_", " ").strip()


def api(path: str) -> dict:
    with urllib.request.urlopen(SIM_URL + path, timeout=5) as r:
        return json.load(r)


def availability_for(sim: str, component: str | None = None) -> list[dict]:
    """The availability topics an entity declares.

    Always the scenario flag (is the simulator there at all?) and, when the entity
    belongs to a component, that component's own flag: an entity whose component was
    dropped by a scenario switch goes unavailable on its own, while the rest of the
    plant keeps reporting. `availability_mode: all` in the discovery payload is what
    combines them.
    """
    topics = [{"topic": f"{PREFIX}/{sim}/status",
               "payload_available": "online",
               "payload_not_available": "offline"}]
    if component:
        topics.append({"topic": f"{PREFIX}/{sim}/components/{component}/status",
                       "payload_available": "online",
                       "payload_not_available": "offline"})
    return topics


def field_meta(spec: dict, control: bool = False) -> dict:
    """MQTT entity payload fragment for a sensor or control spec."""
    unit = (spec.get("unit") or "").strip()
    cls, state_class = UNITS.get(unit, (None, "measurement"))
    meta = {}
    if unit and unit not in ("0..1", "1/s", "s"):
        meta["unit_of_measurement"] = unit
    if cls:
        meta["device_class"] = cls
    # a number entity takes no state_class: it is an input, not statistics
    if state_class and not control:
        meta["state_class"] = state_class
    return meta


def mqtt_client(client_id: str):
    """paho 2.x wants an explicit callback API version; 1.x has no such choice."""
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                           clean_session=True)
    except AttributeError:
        return mqtt.Client(client_id=client_id, clean_session=True)


class Bridge:
    def __init__(self):
        self.sim = ""
        self.sim_time = None
        self.published: dict[str, str] = {}      # discovery topic -> payload
        self.existing: set[str] = set()          # discovery topics found on the broker
        self.controller_done = not HPN_ENTITIES  # HeatpumpsN entities published?
        self.client = mqtt_client("thermobench-ha-bridge")
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.on_disconnect = lambda *a, **k: log("MQTT disconnected")

    # ---- broker ---------------------------------------------------------------
    def connect(self) -> None:
        while not _stop:
            try:
                self.client.connect(MQTT_HOST, MQTT_PORT, keepalive=60)
                self.client.loop_start()
                return
            except Exception as e:
                log(f"MQTT connect to {MQTT_HOST}:{MQTT_PORT} failed ({e}); retrying in 5s")
                time.sleep(5)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        code = getattr(reason_code, "value", reason_code)
        if code != 0:
            log(f"MQTT connect rc={code}")
            return
        log(f"MQTT connected to {MQTT_HOST}:{MQTT_PORT}")
        # discovery configs are retained: reading them back tells the bridge which
        # entities an earlier run (or an older scenario) left behind
        client.subscribe(f"{DISCOVERY}/+/thermobench/+/config")

    def _on_message(self, client, userdata, msg):
        try:
            payload = msg.payload.decode(errors="replace").strip()
        except Exception:
            return
        if payload:
            self.existing.add(msg.topic)
        else:
            self.existing.discard(msg.topic)

    # ---- discovery ------------------------------------------------------------
    def device(self, sim: str) -> dict:
        return {
            "identifiers": [f"thermobench_{slug(sim)}"],
            "name": f"ThermoBench {sim}",
            "manufacturer": "ThermoBench",
            "model": "L1 simulation",
            "sw_version": "1.0",
            "configuration_url": SIM_URL,
        }

    def common(self, sim: str, unique: str, name: str, component: str | None = None) -> dict:
        """Discovery fields every entity shares.

        Availability is declared twice: the scenario flag (the simulator is alive at
        all, kept current by an MQTT last-will) and the entry flag of the component
        the entity belongs to. `all` means an entity is available only when both are
        online, so a component that a scenario switch removed goes *unavailable* on
        its own instead of showing its last value forever.
        """
        return {
            "unique_id": f"thermobench_{slug(sim)}_{unique}",
            "name": name,
            "availability": availability_for(sim, component),
            "availability_mode": "all",
            "device": self.device(sim),
        }

    def climate_entity(self, sim: str, cid: str, desc: dict, spec: dict,
                       controls: dict) -> tuple[str, dict] | None:
        """One `climate` entity for a component that declares itself as a thermostat.

        The component tells us which control is the mode, which is the target and
        which *sensor* is its own thermometer — the reading it regulates on, which is
        not the room temperature. Two template fields are needed because control
        values travel as JSON (`"heat"`, `22.0`) while sensor values do not.
        """
        current = spec.get("current_temperature") or ""
        if current not in desc.get("sensors", {}):
            return None
        mode_control = spec.get("mode_control") or ""
        temp_control = spec.get("temperature_control") or ""
        cfg = {
            "component": "climate",
            **self.common(sim, f"{cid}_climate",
                          f"{label(cid)} {spec.get('name') or 'thermostat'}",
                          component=cid),
            "modes": list(spec.get("modes") or ["off", "heat"]),
            "current_temperature_topic":
                f"{PREFIX}/{sim}/sensors/{cid}/{current}",
        }
        if mode_control:
            cfg.update({
                "mode_state_topic": f"{PREFIX}/{sim}/controls/{cid}/{mode_control}",
                "mode_state_template": "{{ value_json }}",
                "mode_command_topic": f"{PREFIX}/{sim}/control/{cid}/{mode_control}/set",
            })
        if temp_control and temp_control in controls:
            target = controls[temp_control]
            cfg.update({
                "temperature_state_topic": f"{PREFIX}/{sim}/controls/{cid}/{temp_control}",
                "temperature_state_template": "{{ value_json }}",
                "temperature_command_topic":
                    f"{PREFIX}/{sim}/control/{cid}/{temp_control}/set",
                "min_temp": target.get("min", 5.0),
                "max_temp": target.get("max", 30.0),
                "temp_step": 0.5,
            })
            if TEMP_UNITS.get((target.get("unit") or "").strip()):
                cfg["temperature_unit"] = TEMP_UNITS[target["unit"].strip()]
        action = spec.get("action_sensor") or ""
        if action in desc.get("sensors", {}):
            cfg.update({
                "action_topic": f"{PREFIX}/{sim}/sensors/{cid}/{action}",
                "action_template": "{{ 'heating' if value_json else 'idle' }}",
            })
        return (f"{DISCOVERY}/climate/thermobench/{slug(sim)}_{cid}/config", cfg)

    def entities(self, components: dict, sim: str) -> dict[str, dict]:
        """component id -> discovery configs keyed by their MQTT topic."""
        out: dict[str, dict] = {}
        for cid, desc in components.items():
            ctype = desc.get("type", "component")
            spec = desc.get("climate") or {}
            # the controls the climate entity already owns must not appear twice
            covered = {spec.get("temperature_control"), spec.get("mode_control")}
            if spec:
                made = self.climate_entity(sim, cid, desc, spec,
                                           desc.get("controls") or {})
                if made is not None:
                    topic, cfg = made
                    out[topic] = cfg
            for sname, spec in desc.get("sensors", {}).items():
                kind = spec.get("kind", "number")
                if kind == "bool":
                    # an on/off sensor is a binary_sensor: as a numeric sensor Home
                    # Assistant rejects the payload ("non-numeric value: True")
                    topic = (f"{DISCOVERY}/binary_sensor/thermobench/"
                             f"{slug(sim)}_{cid}_{sname}/config")
                    out[topic] = {
                        "component": "binary_sensor",
                        **self.common(sim, f"{cid}_{sname}",
                                      f"{label(cid)} {label(sname)}", component=cid),
                        "state_topic": f"{PREFIX}/{sim}/sensors/{cid}/{sname}",
                        "payload_on": "true", "payload_off": "false",
                    }
                    continue
                cfg = {
                    "component": "sensor",
                    **self.common(sim, f"{cid}_{sname}", f"{label(cid)} {label(sname)}",
                                  component=cid),
                    "state_topic": f"{PREFIX}/{sim}/sensors/{cid}/{sname}",
                    **field_meta(spec),
                }
                if kind == "string":
                    cfg.pop("state_class", None)
                    cfg.pop("unit_of_measurement", None)
                    cfg.pop("device_class", None)
                topic = f"{DISCOVERY}/sensor/thermobench/{slug(sim)}_{cid}_{sname}/config"
                out[topic] = cfg
            for cname, spec in desc.get("controls", {}).items():
                if cname in covered:
                    continue                     # the climate entity owns this one
                state = f"{PREFIX}/{sim}/controls/{cid}/{cname}"
                base = {**self.common(sim, f"{cid}_{cname}",
                                      f"{label(cid)} {label(cname)}", component=cid)}
                kind = spec.get("kind", "number")
                if spec.get("momentary"):
                    cfg = {
                        "component": "button", **base,
                        "command_topic": f"{PREFIX}/{sim}/control/{cid}/{cname}/pulse",
                        # the simulator releases the control itself after N seconds
                        "payload_press": "1",
                    }
                    entity = "button"
                elif kind == "bool":
                    cfg = {
                        "component": "switch", **base,
                        "state_topic": state,
                        "command_topic": f"{PREFIX}/{sim}/control/{cid}/{cname}/set",
                        "payload_on": "true", "payload_off": "false",
                        "state_on": "true", "state_off": "false",
                        "device_class": "switch",
                    }
                    entity = "switch"
                elif kind in ("number", "int", "float"):
                    cfg = {
                        "component": "number", **base,
                        "state_topic": state,
                        "command_topic": f"{PREFIX}/{sim}/control/{cid}/{cname}/set",
                        "mode": "box",
                        **field_meta(spec, control=True),
                    }
                    if spec.get("min") is not None:
                        cfg["min"] = spec["min"]
                    if spec.get("max") is not None:
                        cfg["max"] = spec["max"]
                    entity = "number"
                else:
                    continue
                topic = (f"{DISCOVERY}/{entity}/thermobench/"
                         f"{slug(sim)}_{cid}_{cname}/config")
                out[topic] = cfg
        return out

    def publish_controller(self) -> dict:
        """Give the HeatpumpsN controller entities, once it is there.

        The controller app publishes its own contract, but nothing in Home Assistant
        knows about it until someone publishes discovery configs. Doing it here means
        a fresh stack shows the controller without any extra step, and a stack
        without it shows nothing at all.
        """
        if self.controller_done:
            return {"skipped": True}
        try:
            import controller_entities
        except Exception as e:                  # pragma: no cover - packaging error
            self.controller_done = True
            log(f"controller entities unavailable: {e}")
            return {"error": str(e)}
        try:
            info = controller_entities.publish(if_present=True, log=log)
        except Exception as e:
            # the broker may be there while MQTT is still settling; try next cycle
            log(f"controller entities failed: {e}")
            return {"error": str(e)}
        if info.get("published"):
            self.controller_done = True
            log(f"heatpumpsn: {info['published']} entities from {info['base_topic']}")
        return info

    def sync(self) -> dict:
        """Publish what changed; retire the entities that disappeared."""
        status = api("/api/status")
        components = api("/api/components").get("components", {})
        sim = status.get("name") or "scenario"
        wanted = self.entities(components, sim)
        changed = 0
        for topic, cfg in wanted.items():
            payload = json.dumps(cfg, sort_keys=True)
            if self.published.get(topic) != payload:
                self.client.publish(topic, payload, retain=True)
                self.published[topic] = payload
                changed += 1
        for topic in sorted(set(self.published) | self.existing):
            if topic in wanted:
                continue
            self.client.publish(topic, "", retain=True)
            self.published.pop(topic, None)
            self.existing.discard(topic)
            changed += 1
        if sim != self.sim:
            log(f"scenario '{sim}': {len(wanted)} entities ({changed} updated)")
            self.sim = sim
        return {"scenario": sim, "entities": len(wanted), "published": changed,
                "components": len(components)}

    def run(self) -> int:
        self.connect()
        time.sleep(1.5)      # let the retained discovery configs arrive
        while not _stop:
            try:
                info = self.sync()
                info["controller"] = self.publish_controller()
                if ONESHOT:
                    time.sleep(0.5)
                    log(f"done: {info}")
                    self.client.loop_stop()
                    return 0
            except Exception as e:
                log(f"sync failed: {e}")
                if ONESHOT:
                    return 1
            time.sleep(INTERVAL)
        self.client.loop_stop()
        return 0


def main() -> int:
    def _term(*_a):
        global _stop
        _stop = True
    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    log(f"simulator={SIM_URL} broker={MQTT_HOST}:{MQTT_PORT} discovery={DISCOVERY}/")
    try:
        return Bridge().run()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
