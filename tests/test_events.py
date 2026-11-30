"""Event log and command log: what happened, what was written, and from where.

`/api/history` is the event log; `/api/commands` is the command log; the recorded
sensor values moved to `/api/series`. These tests pin the three of them apart,
because they used to be one endpoint.
"""
import json
import re
from datetime import datetime

import pytest

from thermobench.engine import SimulationEngine


def test_history_is_an_event_log_with_both_clocks(api_client):
    api_client.post("/api/sim/step", json={"steps": 2})
    j = api_client.get("/api/history").get_json()
    assert j["ok"] is True
    events = j["events"]
    assert events, "the event log is never empty: loading a scenario is an event"
    first = events[0]
    assert first["kind"] == "scenario"
    assert "loaded" in first["message"]
    # a wall clock you can compare with the container logs...
    assert isinstance(first["wall"], float) and first["wall"] > 1_600_000_000
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", first["time"])
    datetime.strptime(first["time"], "%Y-%m-%dT%H:%M:%S.%fZ")
    # ...and a simulated clock you can compare with the chart
    assert "sim_time" in first
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)


def test_the_series_moved_to_its_own_endpoint(api_client):
    api_client.post("/api/sim/step", json={"steps": 5})
    series = api_client.get("/api/series").get_json()
    assert series["ok"] is True
    assert len(series["t"]) == 6  # initial + 5 steps
    assert series["points"] == 6
    assert "living.temperature" in series["series"]
    assert all(isinstance(v, (int, float)) for v in series["series"]["living.temperature"])
    # and /api/history is not that payload any more
    history = api_client.get("/api/history").get_json()
    assert "series" not in history and "t" not in history


def test_events_is_an_alias_of_history(api_client):
    a = api_client.get("/api/history").get_json()
    b = api_client.get("/api/events").get_json()
    assert [e["seq"] for e in a["events"]] == [e["seq"] for e in b["events"]]


def test_a_control_write_lands_in_the_command_log(api_client):
    api_client.post("/api/components/boiler1/controls/setpoint", json={"value": 61.0})
    j = api_client.get("/api/commands").get_json()
    entry = j["commands"][-1]
    assert entry["what"] == "control"
    assert entry["component"] == "boiler1"
    assert entry["target"] == "setpoint"
    assert entry["value"] == 61.0
    assert entry["ok"] is True
    assert entry["source"] == "rest"
    assert entry["time"].endswith("Z")
    # the previous value is recorded, which is what makes the log useful
    assert entry["previous"] is not None and entry["previous"] != 61.0


def test_a_rejected_write_is_logged_too(api_client):
    r = api_client.post("/api/components/boiler1/controls/setpoint", json={"value": 9999})
    assert r.status_code == 400
    cmd = api_client.get("/api/commands").get_json()["commands"][-1]
    assert cmd["ok"] is False and cmd["error"]
    event = api_client.get("/api/history").get_json()["events"][-1]
    assert event["kind"] == "control.rejected"
    assert "rejected" in event["message"]


def test_unknown_components_are_logged_as_rejections(api_client):
    api_client.post("/api/components/ghost/controls/on", json={"value": True})
    cmd = api_client.get("/api/commands").get_json()["commands"][-1]
    assert cmd["component"] == "ghost" and cmd["ok"] is False


def test_parameters_are_logged_with_what_param(api_client):
    api_client.post("/api/components/living/params/ua_w_per_k", json={"value": 40.0})
    cmd = api_client.get("/api/commands").get_json()["commands"][-1]
    assert cmd["what"] == "param"
    assert cmd["target"] == "ua_w_per_k"
    assert cmd["value"] == 40.0


def test_since_makes_polling_incremental(api_client):
    api_client.post("/api/sim/start")
    api_client.post("/api/sim/stop")
    all_events = api_client.get("/api/history?limit=-1").get_json()["events"]
    cut = all_events[-2]["seq"]
    newer = api_client.get(f"/api/history?since={cut}").get_json()["events"]
    assert newer and all(e["seq"] > cut for e in newer)
    assert len(newer) == 1


def test_kind_filter_and_limit(api_client):
    api_client.post("/api/sim/start")
    api_client.post("/api/sim/stop")
    sims = api_client.get("/api/history?kind=sim&limit=-1").get_json()["events"]
    assert [e["kind"] for e in sims] == ["sim", "sim"]
    assert "started" in sims[0]["message"] and "stopped" in sims[1]["message"]
    only_two = api_client.get("/api/history?limit=2").get_json()["events"]
    assert len(only_two) == 2


def test_bad_query_arguments_are_400s(api_client):
    assert api_client.get("/api/history?since=abc").status_code == 400
    assert api_client.get("/api/commands?limit=abc").status_code == 400


def test_the_engine_logs_scenario_switches(scenario_path):
    engine = SimulationEngine(scenario_path)
    before = engine.events.latest_seq()
    engine.switch_scenario({"name": "other", "components": [], "connections": []})
    events = engine.events.events(since=before)
    assert any(e["kind"] == "scenario" and "other" in e["message"] for e in events)


def test_the_engine_logs_mqtt_as_its_own_source(scenario_path):
    engine = SimulationEngine(scenario_path)
    engine.set_control("boiler1", "on", False, source="mqtt")
    cmd = engine.events.commands()[-1]
    assert cmd["source"] == "mqtt"
    assert engine.events.events()[-1]["source"] == "mqtt"


def test_a_momentary_control_records_its_duration(scenario_path):
    engine = SimulationEngine(scenario_path)
    engine.set_control("mixer1", "pulse_open", True, duration=5.0)
    cmd = engine.events.commands(component="mixer1")[-1]
    assert cmd["duration_s"] == 5.0
    assert "5s" in engine.events.events()[-1]["message"]


def test_the_rings_are_bounded():
    log = __import__("thermobench.events", fromlist=["EventLog"]).EventLog(
        max_events=3, max_commands=2)
    for i in range(10):
        log.record("test", f"event {i}")
    assert len(log.events()) == 3
    assert log.events()[-1]["message"] == "event 9"
    for i in range(5):
        log.command("c", "n", i)
    assert len(log.commands()) == 2


def test_the_dashboard_reads_the_series_not_the_event_log():
    js = (__import__("pathlib").Path(__file__).resolve().parents[1]
          / "thermobench" / "static" / "app.js").read_text()
    assert "/api/series" in js
    assert "/api/history" not in js
