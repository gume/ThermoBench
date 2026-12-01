"""Tests for the scenario diagram layout and SVG rendering."""
import pytest

from thermobench.diagram import build_diagram, render_svg


@pytest.fixture
def snap(engine):
    return engine.snapshot()


@pytest.fixture
def diagram(snap):
    return build_diagram(snap)


def test_boiler_sits_on_top(diagram):
    boilers = [n for n in diagram["nodes"] if n["role"] == "boiler"]
    assert len(boilers) == 1
    others = [n for n in diagram["nodes"] if n["role"] != "boiler"]
    assert boilers[0]["y"] < min(n["y"] for n in others)


def test_one_column_per_circuit(diagram):
    cols = diagram["columns"]
    assert [c["circuit"] for c in cols] == ["main", "bedroom"]
    main, bedroom = cols
    assert main["emitters"] == ["rad_living", "floor_living"]
    assert bedroom["emitters"] == ["rad_bed"]
    assert main["pump"] == "pump1" and main["mixer"] == "mixer1"
    assert bedroom["pump"] == "pump2" and bedroom["mixer"] == "mixer2"
    assert main["fx"] < main["rx"] < bedroom["fx"]  # columns are side by side


def test_emitters_sit_between_forward_and_return(diagram):
    cols = {c["circuit"]: c for c in diagram["columns"]}
    emitters = [n for n in diagram["nodes"] if n["role"] == "emitter"]
    assert len(emitters) == 3
    for n in emitters:
        col = cols[n["column"]]
        assert col["fx"] < n["x"]
        assert n["x"] + n["w"] < col["rx"]


def test_rooms_and_ac_are_placed(diagram):
    by_role = {}
    for n in diagram["nodes"]:
        by_role.setdefault(n["role"], []).append(n)
    rooms = {n["id"] for n in by_role.get("room", [])}
    assert rooms == {"living", "bedroom"}
    acs = by_role.get("ac", [])
    assert [n["id"] for n in acs] == ["ac_living"]
    assert acs[0]["column"] == "main"
    # an air unit is part of its room box, under the emitter it shares the room with
    living = next(n for n in by_role["room"] if n["id"] == "living")
    assert living["y"] < acs[0]["y"] <= living["y"] + living["h"]
    assert acs[0]["y"] + acs[0]["h"] <= living["y"] + living["h"]
    assert living["x"] < acs[0]["x"]
    assert acs[0]["x"] + acs[0]["w"] < living["x"] + living["w"]


def test_live_values_are_included(diagram):
    boiler = next(n for n in diagram["nodes"] if n["role"] == "boiler")
    assert "supply_temp" in boiler["values"]
    living = next(n for n in diagram["nodes"] if n["role"] == "room" and n["id"] == "living")
    assert "temperature" in living["values"]
    assert living["controls"] == {}                     # a room has no thermostat
    ac = next(n for n in diagram["nodes"] if n["role"] == "ac")
    assert "setpoint" in ac["controls"]                  # the AC carries its own


def test_pipes_cover_supply_and_return(diagram):
    kinds = {p["kind"] for p in diagram["pipes"]}
    assert {"supply", "return", "cold", "air"} <= kinds


def test_svg_renders_units(diagram):
    svg = render_svg(diagram)
    assert svg.startswith("<svg")
    assert "BOILER" in svg
    for label in ("rad_living", "floor_living", "rad_bed", "living", "bedroom", "ac_living"):
        assert label in svg
    assert "MAIN CIRCUIT" in svg and "BEDROOM CIRCUIT" in svg
    assert 'class="diag-supply"' in svg and 'class="diag-return"' in svg
    assert "forward (supply)" in svg
    assert "</svg>" in svg


def test_svg_dimensions(diagram):
    svg = render_svg(diagram)
    assert f'width="{diagram["width"]:.0f}"' in svg
    assert f'height="{diagram["height"]:.0f}"' in svg


def test_the_pump_shows_its_two_pipe_thermometers(engine):
    """The forward/return readings sit at the pump, on its forward and return lines."""
    engine.step(600, 5.0)
    svg = render_svg(build_diagram(engine.snapshot()))
    pumps = [c for c in engine.components.values() if c.type_name == "pump"]
    assert pumps
    for p in pumps:
        s = p.sensor_values()
        assert f"fwd {s['flow_temp']:.1f} / ret {s['return_temp']:.1f} °C" in svg


def test_boiler_master_switch_is_drawn_apart_from_the_burner(engine):
    """Boiler on + burner off is a normal firing cycle and must not read as 'off'."""
    from thermobench.diagram import render_svg as svg_of

    engine.set_control("boiler1", "on", True)
    engine.set_control("boiler1", "heat_request", False)
    svg = svg_of(build_diagram(engine.snapshot()))
    assert "BOILER" in svg and "BOILER · off" not in svg

    engine.set_control("boiler1", "on", False)
    svg = svg_of(build_diagram(engine.snapshot()))
    assert "BOILER · off" in svg


def test_diagram_api(api_client):
    r = api_client.get("/api/diagram")
    assert r.status_code == 200
    j = r.get_json()
    assert j["ok"] is True
    assert len(j["columns"]) == 2
    assert any(n["role"] == "boiler" for n in j["nodes"])


def test_diagram_svg_api(api_client):
    r = api_client.get("/api/diagram.svg")
    assert r.status_code == 200
    assert r.content_type.startswith("image/svg+xml")
    assert b"<svg" in r.data
    assert b"BOILER" in r.data
    assert r.headers["Cache-Control"] == "no-store"


def test_diagram_follows_live_state(api_client):
    api_client.post("/api/sim/step", json={"steps": 120})
    r = api_client.get("/api/diagram")
    boiler = next(n for n in r.get_json()["nodes"] if n["role"] == "boiler")
    assert boiler["values"]["supply_temp"] > 20.0
