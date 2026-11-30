"""Component framework: ports, controls, sensors, parameters, registry.

A component is a simulated device. It declares:
  - controls:    writable settings (on/off, setpoint, pulses) -> driven by API/MQTT/dashboard
  - sensors:     read-only measured values (temperatures, powers) -> published to API/MQTT/dashboard
  - params:      internal tunables (capacities, ratings); get/set/monitor, not part of the
                 control contract
  - input_ports: values arriving from other components' output ports via connections
  - output_ports: values this component produces for other components

Each simulation tick the engine feeds every input port from the output snapshot of the
previous tick (parallel update, one-tick delay on feedback loops), then calls
``step(dt, inputs)`` on every component.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

CP_WATER = 4186.0          # J/(kg*K)
LPM_TO_KG_S = 1.0 / 60.0   # litres per minute -> kg/s (water ~ 1 kg/L)


class ComponentError(Exception):
    """Invalid component configuration or value."""


@dataclass
class FieldSpec:
    kind: str = "number"            # "number" | "bool" | "string"
    default: Any = 0.0
    min: Optional[float] = None
    max: Optional[float] = None
    unit: str = ""
    description: str = ""
    momentary: bool = False         # controls only: value auto-releases after a duration


@dataclass
class PortSpec:
    direction: str                  # "input" | "output"
    kind: str = "number"            # "number" | "bool" | "string"
    unit: str = ""
    combine: str = "last"           # inputs only: how multiple connections merge: sum|average|last
    description: str = ""


def _default_for_kind(kind: str) -> Any:
    return {"number": 0.0, "bool": False, "string": ""}[kind]


class Component:
    """Base class for all simulated components. Subclass and set ``type_name``."""

    type_name = "base"
    controls: Dict[str, FieldSpec] = {}
    sensors: Dict[str, FieldSpec] = {}
    params: Dict[str, FieldSpec] = {}
    input_ports: Dict[str, PortSpec] = {}
    output_ports: Dict[str, PortSpec] = {}

    def __init__(self, comp_id: str, params: Optional[dict] = None,
                 controls: Optional[dict] = None):
        self.id = comp_id
        self._params = {n: s.default for n, s in self.params.items()}
        self._controls = {n: s.default for n, s in self.controls.items()}
        self._sensors = {n: (s.default if s.default is not None else _default_for_kind(s.kind))
                         for n, s in self.sensors.items()}
        self._outputs = {n: _default_for_kind(s.kind) for n, s in self.output_ports.items()}
        self.inputs: Dict[str, Any] = {n: None for n in self.input_ports}
        if params:
            for k, v in params.items():
                self.set_param(str(k), v)  # YAML 1.1 parses keys like "on" as bool
        if controls:
            for k, v in controls.items():
                self.set_control(str(k), v)

    # ---- value handling --------------------------------------------------
    @staticmethod
    def _coerce(spec: FieldSpec, value: Any, what: str) -> Any:
        try:
            if spec.kind == "number":
                v = float(value)
                if spec.min is not None and v < spec.min:
                    raise ComponentError(f"{what}: {v} below min {spec.min}")
                if spec.max is not None and v > spec.max:
                    raise ComponentError(f"{what}: {v} above max {spec.max}")
                return v
            if spec.kind == "bool":
                if isinstance(value, str):
                    low = value.strip().lower()
                    if low in ("true", "1", "on", "yes"):
                        return True
                    if low in ("false", "0", "off", "no"):
                        return False
                    raise ComponentError(f"{what}: cannot parse {value!r} as bool")
                return bool(value)
            return str(value)
        except (TypeError, ValueError) as exc:
            if isinstance(exc, ComponentError):
                raise
            raise ComponentError(f"{what}: invalid value {value!r} ({exc})") from exc

    def _field(self, table: Dict[str, FieldSpec], name: str, what: str) -> FieldSpec:
        spec = table.get(name)
        if spec is None:
            raise ComponentError(f"{self.id}: unknown {what} '{name}'")
        return spec

    def set_control(self, name: str, value: Any) -> None:
        spec = self._field(self.controls, name, "control")
        self._controls[name] = self._coerce(spec, value, f"{self.id}.control.{name}")

    def get_control(self, name: str) -> Any:
        self._field(self.controls, name, "control")
        return self._controls[name]

    def set_param(self, name: str, value: Any) -> None:
        spec = self._field(self.params, name, "param")
        self._params[name] = self._coerce(spec, value, f"{self.id}.param.{name}")

    def get_param(self, name: str) -> Any:
        self._field(self.params, name, "param")
        return self._params[name]

    def sensor_values(self) -> Dict[str, Any]:
        return dict(self._sensors)

    def control_values(self) -> Dict[str, Any]:
        return dict(self._controls)

    def param_values(self) -> Dict[str, Any]:
        return dict(self._params)

    # ---- simulation --------------------------------------------------------
    def step(self, dt: float, inputs: Dict[str, Any]) -> None:
        raise NotImplementedError

    # ---- introspection ------------------------------------------------------
    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "type": self.type_name,
            "controls": self.control_values(),
            "sensors": self.sensor_values(),
            "params": self.param_values(),
            "inputs": dict(self.inputs),
            "outputs": dict(self._outputs),
        }

    @classmethod
    def describe_class(cls) -> dict:
        def fields(table: Dict[str, FieldSpec]) -> dict:
            return {n: {"kind": s.kind, "default": s.default, "min": s.min, "max": s.max,
                        "unit": s.unit, "momentary": s.momentary, "description": s.description}
                    for n, s in table.items()}
        return {
            "type": cls.type_name,
            "controls": fields(cls.controls),
            "sensors": fields(cls.sensors),
            "params": fields(cls.params),
            "input_ports": {n: {"kind": p.kind, "unit": p.unit, "combine": p.combine,
                                "description": p.description}
                            for n, p in cls.input_ports.items()},
            "output_ports": {n: {"kind": p.kind, "unit": p.unit, "description": p.description}
                             for n, p in cls.output_ports.items()},
        }


_REGISTRY: Dict[str, type] = {}


def register(cls):
    """Class decorator: adds a Component subclass to the type registry."""
    if not getattr(cls, "type_name", None) or cls.type_name == "base":
        raise ComponentError("component class must define a unique type_name")
    _REGISTRY[cls.type_name] = cls
    return cls


def component_types() -> Dict[str, type]:
    return dict(_REGISTRY)


def create_component(type_name: str, comp_id: str, config: Optional[dict] = None) -> Component:
    config = config or {}
    cls = _REGISTRY.get(type_name)
    if cls is None:
        raise ComponentError(
            f"unknown component type '{type_name}' (known: {sorted(_REGISTRY)})")
    return cls(comp_id, config.get("params"), config.get("controls"))
