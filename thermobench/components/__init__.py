"""Starter component kit. Importing this package registers all types."""
from .boiler import Boiler
from .pump import Pump
from .mixer import ThreeWayMixer
from .radiator import Radiator
from .floor import FloorHeating
from .ac import ACUnit
from .outside import Outside
from .room import Room

__all__ = ["Boiler", "Pump", "ThreeWayMixer", "Radiator", "FloorHeating", "ACUnit",
           "Outside", "Room"]
