"""Scenario-driven MQTT mapping.

The simulator publishes its sensors and accepts control writes on its own generic
topics (``<prefix>/<sim>/sensors/<comp>/<sensor>`` and
``<prefix>/<sim>/control/<comp>/<ctrl>/set``). External controllers (pods) usually
speak their own topic contract, so a scenario may declare a mapping:

    mqtt:
      subscribe:
        - topic: "heatpumpsn/controller/state/heater_physical"
          component: boiler1
          control: on
          kind: bool              # bool -> ON/OFF payloads; number -> plain text
      publish:
        - topic: "heatpumpsn/controller/sim/temp_boiler"
          component: boiler1
          sensor: supply_temp
          decimals: 1
          retain: false

This module is transport-free: it parses the config, decides which topics to
subscribe to, converts payloads to control values, and formats sensor values into
external payloads. ``MqttBridge`` does the actual paho calls.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

TRUE_TOKENS = {"on", "1", "true", "yes"}
FALSE_TOKENS = {"off", "0", "false", "no"}


class MqttMapError(Exception):
    """Invalid mqtt mapping in a scenario."""


@dataclass
class SubscribeRule:
    topic: str
    component: str
    control: str
    kind: str = "bool"           # bool | number | string
    on_payload: str = "ON"
    off_payload: str = "OFF"
    scale: float = 1.0
    drift: float = 0.0


@dataclass
class PublishRule:
    topic: str
    component: str
    sensor: str
    decimals: int = 1
    retain: bool = False


def parse_bool_payload(payload: Any) -> Optional[bool]:
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode(errors="replace")
    text = str(payload).strip().lower()
    if text in TRUE_TOKENS:
        return True
    if text in FALSE_TOKENS:
        return False
    return None


def _topic_matches(pattern: str, topic: str) -> bool:
    """MQTT wildcard match ('+' one level, '#' rest)."""
    if pattern == topic:
        return True
    p_parts = pattern.split("/")
    t_parts = topic.split("/")
    for i, part in enumerate(p_parts):
        if part == "#":
            return True
        if i >= len(t_parts):
            return False
        if part != "+" and part != t_parts[i]:
            return False
    return len(p_parts) == len(t_parts)


class MqttMap:
    """Parsed ``mqtt:`` section of a scenario."""

    def __init__(self, config: Optional[dict], known_components: Iterable[str]):
        config = config or {}
        known = set(known_components)
        self.subscribe: List[SubscribeRule] = []
        self.publish: List[PublishRule] = []
        for entry in config.get("subscribe") or []:
            if not isinstance(entry, dict) or not entry.get("topic"):
                raise MqttMapError(f"mqtt.subscribe entry needs 'topic': {entry!r}")
            cid, ctrl = entry.get("component"), entry.get("control")
            if cid not in known:
                raise MqttMapError(f"mqtt.subscribe '{entry['topic']}': unknown component '{cid}'")
            if not ctrl:
                raise MqttMapError(f"mqtt.subscribe '{entry['topic']}': missing 'control'")
            kind = str(entry.get("kind", "bool"))
            if kind not in ("bool", "number", "string"):
                raise MqttMapError(f"mqtt.subscribe '{entry['topic']}': unknown kind '{kind}'")
            self.subscribe.append(SubscribeRule(
                topic=str(entry["topic"]), component=str(cid), control=str(ctrl), kind=kind,
                on_payload=str(entry.get("on", "ON")), off_payload=str(entry.get("off", "OFF")),
                scale=float(entry.get("scale", 1.0)), drift=float(entry.get("offset", 0.0))))
        for entry in config.get("publish") or []:
            if not isinstance(entry, dict) or not entry.get("topic"):
                raise MqttMapError(f"mqtt.publish entry needs 'topic': {entry!r}")
            cid, sensor = entry.get("component"), entry.get("sensor")
            if cid not in known:
                raise MqttMapError(f"mqtt.publish '{entry['topic']}': unknown component '{cid}'")
            if not sensor:
                raise MqttMapError(f"mqtt.publish '{entry['topic']}': missing 'sensor'")
            self.publish.append(PublishRule(
                topic=str(entry["topic"]), component=str(cid), sensor=str(sensor),
                decimals=int(entry.get("decimals", 1)), retain=bool(entry.get("retain", False))))

    # ---- subscriptions -----------------------------------------------------
    def topics(self) -> List[str]:
        seen, out = set(), []
        for rule in self.subscribe:
            if rule.topic not in seen:
                seen.add(rule.topic)
                out.append(rule.topic)
        return out

    def match(self, topic: str) -> Optional[SubscribeRule]:
        for rule in self.subscribe:
            if _topic_matches(rule.topic, topic):
                return rule
        return None

    def control_value(self, rule: SubscribeRule, payload: Any) -> Any:
        if rule.kind == "bool":
            value = parse_bool_payload(payload)
            if value is None:
                raise MqttMapError(f"cannot parse {payload!r} as bool for {rule.topic}")
            return value
        if rule.kind == "number":
            return float(str(payload).strip()) * rule.scale + rule.drift
        return str(payload)

    # ---- publications ------------------------------------------------------
    def payloads(self, flat_sensors: Dict[str, Any]) -> List[tuple]:
        """(topic, payload, retain) triples for the mapped sensors present in flat_sensors."""
        out = []
        for rule in self.publish:
            key = f"{rule.component}.{rule.sensor}"
            if key not in flat_sensors:
                continue
            value = flat_sensors[key]
            if isinstance(value, bool):
                payload = "ON" if value else "OFF"
            elif isinstance(value, (int, float)):
                payload = f"{float(value):.{rule.decimals}f}"
            else:
                payload = str(value)
            out.append((rule.topic, payload, rule.retain))
        return out
