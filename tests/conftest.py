import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from thermobench.engine import SimulationEngine  # noqa: E402

SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "demo_house.yaml"


@pytest.fixture
def scenario_path():
    return str(SCENARIO)


@pytest.fixture
def engine(scenario_path):
    return SimulationEngine(scenario_path)


@pytest.fixture
def api_client(scenario_path):
    from thermobench.server import create_app
    app = create_app(scenario_path)
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client
