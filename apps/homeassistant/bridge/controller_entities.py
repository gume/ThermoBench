"""Publish the simulated HeatpumpsN controller to Home Assistant (MQTT discovery).

The controller app (``apps/heatpumpsn``) speaks the same MQTT contract as the
firmware: it consumes ``{base}/cmd/...`` and publishes ``{base}/state/...``. This
publisher gives Home Assistant entities for that contract, so the HeatpumpsN
blueprint (heating keep-alive) has switches to bind and the controller state is
visible in HA.

It runs inside the bridge container, which already has an MQTT client, and the
bridge calls it by itself: once the controller answers on ``{base}/status`` its
entities are published (retained, so they survive Home Assistant restarts).

    docker exec thermobench-ha-bridge python3 /app/controller_entities.py

``publish(if_present=False)`` publishes them without waiting for a controller, which
is what ``POST /rapi/ha/scripts/heatpumpsn`` does. If you run the real firmware
instead of the pod, it publishes its own discovery entries — set ``HPN_ENTITIES=0``
on the bridge, or two sources fight over the same entities.
"""
from __future__ import annotations

import json
import os
import sys
import time

import paho.mqtt.client as mqtt

MQTT_HOST = os.environ.get("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
BASE = os.environ.get("HPN_BASE_TOPIC", "heatpumpsn/controller").strip("/")
DISCOVERY = os.environ.get("HA_DISCOVERY_PREFIX", "homeassistant").strip("/")

_stop = False

DEVICE = {
    "identifiers": ["heatpumpsn_controller"],
    "name": "HeatpumpsN Controller",
    "manufacturer": "HeatpumpsN",
    "model": "ESP32 controller (simulated)",
    "configuration_url": "https://github.com/gume/HeatpumpsN",
}

CIRCUITS = [
    ("heating_loop_1", "Heating loop 1"),
    ("heating_loop_2", "Heating loop 2"),
    ("floor_heating", "Floor heating"),
]

SENSORS = [
    ("temp_boiler", "Boiler temperature", "°C", "temperature"),
    ("temp_mix", "Mixed temperature", "°C", "temperature"),
    ("temp_return", "Return temperature", "°C", "temperature"),
    ("floor_setpoint", "Floor setpoint", "°C", "temperature"),
    ("mix_target_pos", "Mixer target position", "%", None),
    ("integrator", "Mixer integrator", "", None),
    ("divergence", "Control divergence", "", None),
    ("mixer_pos_age", "Mixer position age", "s", None),
    ("flush_state", "Warm-up flush state", "", None),
    ("system_error_code", "Error code", "", None),
]

BINARY = [
    ("pump_1_physical", "Pump 1 running"),
    ("pump_2_physical", "Pump 2 running"),
    ("floor_pump_physical", "Floor pump running"),
    ("heater_physical", "Heater running"),
]


def entity(kind: str, object_id: str, payload: dict) -> tuple[str, str]:
    topic = f"{DISCOVERY}/{kind}/heatpumpsn/{object_id}/config"
    return topic, json.dumps({"device": DEVICE, "unique_id": f"heatpumpsn_{object_id}",
                              **payload}, sort_keys=True)


def entities() -> dict[str, str]:
    out: dict[str, str] = {}
    for suffix, name in CIRCUITS:
        out.update([entity("switch", suffix, {
            "name": name,
            "state_topic": f"{BASE}/state/{suffix}",
            "command_topic": f"{BASE}/cmd/{suffix}",
            "payload_on": "ON", "payload_off": "OFF",
            "state_on": "ON", "state_off": "OFF",
            "icon": "mdi:radiator",
        })])
    for suffix, name, unit, device_class in SENSORS:
        payload = {
            "name": name,
            "state_topic": f"{BASE}/state/{suffix}",
            "icon": "mdi:thermometer" if device_class == "temperature" else "mdi:tune",
        }
        if unit:
            payload["unit_of_measurement"] = unit
        if device_class:
            payload["device_class"] = device_class
        # only the values the controller always publishes as numbers get a
        # state_class; the diagnostics can be text ("none") and HA would reject them
        if device_class == "temperature":
            payload["state_class"] = "measurement"
        out.update([entity("sensor", suffix, payload)])
    for suffix, name in BINARY:
        out.update([entity("binary_sensor", suffix, {
            "name": name,
            "state_topic": f"{BASE}/state/{suffix}",
            "payload_on": "ON", "payload_off": "OFF",
            "device_class": "running" if "pump" in suffix else "heat",
        })])
    out.update([entity("sensor", "mixer_position", {
        "name": "Mixer position",
        "state_topic": f"{BASE}/state/mixer_position",
        "unit_of_measurement": "%",
        "state_class": "measurement",
        "icon": "mdi:valve",
    })])
    out.update([entity("number", "floor_setpoint_cmd", {
        "name": "Floor setpoint (set)",
        "state_topic": f"{BASE}/state/floor_setpoint",
        "command_topic": f"{BASE}/cmd/floor_setpoint",
        "unit_of_measurement": "°C",
        "min": 15, "max": 55, "step": 0.5, "mode": "box",
        "icon": "mdi:thermometer-lines",
    })])
    return out


def mqtt_client(client_id: str):
    """paho 2.x wants an explicit callback API version; 1.x has no such choice."""
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                           clean_session=True)
    except AttributeError:
        return mqtt.Client(client_id=client_id, clean_session=True)


def controller_online(client, timeout: float = 3.0) -> bool:
    """True when the controller answers on ``{base}/status`` (retained LWT)."""
    seen: dict[str, str] = {}

    def on_message(_client, _userdata, msg):
        seen["status"] = (msg.payload or b"").decode(errors="replace").strip()

    client.on_message = on_message
    client.subscribe(f"{BASE}/status")
    deadline = time.time() + timeout
    while not _stop and "status" not in seen and time.time() < deadline:
        time.sleep(0.1)
    client.unsubscribe(f"{BASE}/status")
    client.on_message = None
    return seen.get("status", "").lower() == "online"


def publish(if_present: bool = True, connect_timeout: float = 20.0,
            log=print) -> dict:
    """Publish the controller entities; idempotent and retained.

    ``if_present`` waits for the controller to announce itself first, so a stack
    without the heatpumpsn app never shows a dead HeatpumpsN device in Home
    Assistant.
    """
    client = mqtt_client("thermobench-hpn-entities")
    deadline = time.time() + connect_timeout
    while True:
        try:
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
            break
        except Exception as e:
            if time.time() > deadline:
                raise RuntimeError(f"MQTT unreachable at {MQTT_HOST}:{MQTT_PORT}: {e}")
            log(f"[hpn-entities] retrying MQTT ({e})")
            time.sleep(2)
    client.loop_start()
    try:
        if if_present and not controller_online(client):
            return {"published": 0, "reason": f"no controller online on {BASE}/status"}
        topics = entities()
        for topic, payload in topics.items():
            client.publish(topic, payload, retain=True)
        time.sleep(0.5)
    finally:
        client.loop_stop()
        client.disconnect()
    return {"published": len(topics), "base_topic": BASE}


def main() -> int:
    if_present = (os.environ.get("HPN_ENTITIES_IF_PRESENT", "1").lower()
                  not in ("0", "false", "no"))
    try:
        info = publish(if_present=if_present,
                       log=lambda m: print(m, flush=True))
    except RuntimeError as e:
        print(f"[hpn-entities] {e}", flush=True)
        return 1
    if info.get("published"):
        print(f"[hpn-entities] published {info['published']} entities "
              f"from {info['base_topic']}", flush=True)
    else:
        print(f"[hpn-entities] nothing published: {info.get('reason')}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
