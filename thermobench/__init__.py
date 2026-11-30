"""ThermoBench L1: home heating/cooling simulator core."""
__version__ = "0.1.0"

from .component import Component, ComponentError, PortSpec, FieldSpec, register, create_component, component_types
from .engine import SimulationEngine, EngineError
from .scenario import load_scenario, ScenarioError

__all__ = [
    "Component", "ComponentError", "PortSpec", "FieldSpec", "register",
    "create_component", "component_types",
    "SimulationEngine", "EngineError",
    "load_scenario", "ScenarioError",
    "__version__",
]
