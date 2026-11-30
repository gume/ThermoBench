"""Scenario file loading and validation.

A scenario is a YAML (or JSON) document:

    name: demo_house
    time: {dt: 5, tick_interval: 1.0, max_dt: 10, history: 7200}
    weather: {outdoor_temp: -2.0}
    components:
      - id: boiler1
        type: boiler
        params: {rated_power_kw: 24.0}
        controls: {on: true, setpoint: 65.0}
      ...
    connections:
      - {from: boiler1.supply_temp, to: mixer1.hot_temp}
      - [pump1.flow, rad_living.flow]     # list form also accepted
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Dict, Tuple

import yaml

from . import components as _components  # noqa: F401  (import registers all types)
from .component import component_types


class ScenarioError(Exception):
    pass


class _Loader(yaml.SafeLoader):
    """SafeLoader variant that resolves only true/false as booleans.

    YAML 1.1 (PyYAML default) also treats on/off/yes/no as booleans, which would turn
    a control key like ``on: true`` into ``True: True``. Component names in this
    project use ``on``/``off``, so those must stay strings.
    """


_Loader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers
          if tag != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def _yaml_load(text: str):
    return yaml.load(text, Loader=_Loader)


def _parse_ref(ref: Any) -> Tuple[str, str]:
    parts = str(ref).split(".")
    if len(parts) != 2 or not all(parts):
        raise ScenarioError(f"invalid port reference {ref!r} (expected 'component.port')")
    return parts[0], parts[1]


def load_scenario(source: Any) -> dict:
    """Load a scenario from a file path, YAML/JSON text, or an already-parsed dict."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        if path.exists():
            data = _yaml_load(path.read_text())
        elif isinstance(source, str) and ("\n" in source or source.strip().startswith("{")):
            data = _yaml_load(source)
        else:
            raise ScenarioError(f"scenario file not found: {source}")
    elif isinstance(source, str):
        data = _yaml_load(source)
    elif isinstance(source, dict):
        data = copy.deepcopy(source)
    else:
        raise ScenarioError(f"unsupported scenario source type: {type(source).__name__}")
    return validate_scenario(data)


def validate_scenario(data: Any) -> dict:
    if not isinstance(data, dict):
        raise ScenarioError("scenario must be a mapping")
    scenario: Dict[str, Any] = {
        "name": str(data.get("name", "scenario")),
        "time": dict(data.get("time") or {}),
        "weather": dict(data.get("weather") or {}),
        "components": [],
        "connections": [],
    }

    comps = data.get("components") or []
    if not isinstance(comps, list):
        raise ScenarioError("'components' must be a list")
    types = component_types()
    ids = set()
    id_to_cls = {}
    for c in comps:
        if not isinstance(c, dict) or "id" not in c or "type" not in c:
            raise ScenarioError(f"each component needs 'id' and 'type', got: {c!r}")
        cid, ctype = str(c["id"]), str(c["type"])
        if cid in ids:
            raise ScenarioError(f"duplicate component id '{cid}'")
        if ctype not in types:
            raise ScenarioError(
                f"component '{cid}': unknown type '{ctype}' (known: {sorted(types)})")
        ids.add(cid)
        id_to_cls[cid] = types[ctype]
        entry: Dict[str, Any] = {"id": cid, "type": ctype}
        if c.get("params"):
            # str(k): YAML 1.1 parses keys like "on"/"off" as booleans
            entry["params"] = {str(k): v for k, v in c["params"].items()}
        if c.get("controls"):
            entry["controls"] = {str(k): v for k, v in c["controls"].items()}
        scenario["components"].append(entry)

    conns = data.get("connections") or []
    if not isinstance(conns, list):
        raise ScenarioError("'connections' must be a list")
    for conn in conns:
        if isinstance(conn, dict):
            src, dst = conn.get("from"), conn.get("to")
        elif isinstance(conn, (list, tuple)) and len(conn) == 2:
            src, dst = conn
        else:
            raise ScenarioError(f"invalid connection entry: {conn!r} (expected {{from, to}})")
        if not src or not dst:
            raise ScenarioError(f"invalid connection entry: {conn!r}")
        try:
            sc, sp = _parse_ref(src)
            dc, dp = _parse_ref(dst)
        except ScenarioError as e:
            raise ScenarioError(f"connection '{src}' -> '{dst}': {e}") from e
        if sc not in ids or dc not in ids:
            raise ScenarioError(f"connection '{src}' -> '{dst}': unknown component")
        if sp not in id_to_cls[sc].output_ports:
            raise ScenarioError(
                f"connection '{src}': '{sc}' ({id_to_cls[sc].type_name}) has no output port '{sp}'")
        if dp not in id_to_cls[dc].input_ports:
            raise ScenarioError(
                f"connection '{dst}': '{dc}' ({id_to_cls[dc].type_name}) has no input port '{dp}'")
        scenario["connections"].append({"from": f"{sc}.{sp}", "to": f"{dc}.{dp}"})

    mqtt = data.get("mqtt")
    if mqtt is not None:
        if not isinstance(mqtt, dict):
            raise ScenarioError("'mqtt' must be a mapping with 'subscribe'/'publish' lists")
        from .mqtt_map import MqttMap, MqttMapError
        try:
            MqttMap(mqtt, ids)  # structural validation only
        except MqttMapError as e:
            raise ScenarioError(f"mqtt: {e}") from e
        scenario["mqtt"] = {"subscribe": list(mqtt.get("subscribe") or []),
                            "publish": list(mqtt.get("publish") or [])}

    return scenario
