"""REST API for the simulator (Flask blueprint factory)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from flask import Blueprint, Response, jsonify, request

from .component import ComponentError
from .diagram import build_diagram, render_svg
from .engine import EngineError
from .mqtt_map import MqttMapError
from .openapi import build_spec, component_catalog, scenario_json_schema
from .scenario import ScenarioError, _yaml_load, validate_scenario

SCENARIO_DIR = Path(__file__).resolve().parents[1] / "scenarios"
DOCS_DIR = Path(__file__).resolve().parents[1] / "docs"


def _truthy(value) -> bool:
    return str(value).lower() in ("1", "true", "yes", "on")


def _falsey(value) -> bool:
    return str(value).lower() in ("0", "false", "no", "off")


def _limit_arg(name: str = "limit", default: int = 200):
    """`?limit=` as a positive int; None means "all of it"."""
    raw = request.args.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise EngineError(f"'{name}' must be an integer") from None
    return None if value < 0 else value


def _int_arg(name: str):
    raw = request.args.get(name)
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise EngineError(f"'{name}' must be an integer") from None


def _slug(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(name)).strip("_")
    return slug or "scenario"


def make_api(engine) -> Blueprint:
    bp = Blueprint("api", __name__, url_prefix="/api")

    def err(exc: Exception, code: int = 400):
        return jsonify({"ok": False, "error": str(exc)}), code

    # ---- simulation control -------------------------------------------------
    @bp.get("/status")
    def status():
        return jsonify({"ok": True, **engine.status()})

    @bp.post("/sim/start")
    def sim_start():
        engine.start_live(source="rest")
        return jsonify({"ok": True, **engine.status()})

    @bp.post("/sim/stop")
    def sim_stop():
        engine.stop_live(source="rest")
        return jsonify({"ok": True, **engine.status()})

    @bp.post("/sim/restart")
    def sim_restart():
        run = None
        body = request.get_json(silent=True) or {}
        if "run" in body:
            run = bool(body["run"])
        engine.restart(run=run, source="rest")
        return jsonify({"ok": True, **engine.status()})

    @bp.post("/sim/step")
    def sim_step():
        if engine.running:
            return err(EngineError("simulation is running in live mode; stop it before stepping"), 409)
        body = request.get_json(silent=True) or {}
        try:
            steps = int(body.get("steps", 1))
            dt = body.get("dt")
            t = engine.step(steps, float(dt) if dt is not None else None, source="rest")
        except (EngineError, ValueError) as e:
            return err(e, 400)
        return jsonify({"ok": True, "sim_time": t})

    # ---- scenario / components ----------------------------------------------
    @bp.get("/scenario")
    def scenario():
        return jsonify({"ok": True, "scenario": engine.scenario})

    @bp.post("/scenario")
    def scenario_upload():
        """Validate a scenario document (YAML or JSON) and activate it."""
        raw = request.get_data(as_text=True)
        if not raw or not raw.strip():
            return err(ScenarioError("request body is empty; send a YAML or JSON scenario"), 400)
        ctype = (request.content_type or "").lower()
        try:
            if "json" in ctype:
                data = json.loads(raw)
            else:
                data = _yaml_load(raw)
            new = validate_scenario(data)
        except (ScenarioError, MqttMapError, json.JSONDecodeError, yaml.YAMLError) as e:
            return err(e, 400)

        run_arg = request.args.get("run")
        run = None if run_arg is None else (True if _truthy(run_arg) else False)
        save = _truthy(request.args.get("save", ""))

        saved = None
        source = new
        if save:
            SCENARIO_DIR.mkdir(parents=True, exist_ok=True)
            path = SCENARIO_DIR / f"{_slug(new['name'])}.yaml"
            path.write_text(yaml.safe_dump(new, sort_keys=False, allow_unicode=True))
            saved = str(path.relative_to(SCENARIO_DIR.parent))
            source = saved
        try:
            engine.switch_scenario(source, run=run, origin="rest")
        except (ScenarioError, MqttMapError, ComponentError) as e:
            return err(e, 400)

        st = engine.status()
        controls = {cid: sorted(c.controls) for cid, c in engine.components.items()}
        sensors = {cid: sorted(c.sensors) for cid, c in engine.components.items()}
        return jsonify({
            "ok": True, "name": st["name"], "running": st["running"],
            "sim_time": st["sim_time"], "saved": saved,
            "components": list(engine.components),
            "controls": controls, "sensors": sensors,
            "mqtt_mapped_topics": engine.mqtt_map.topics(),
            "next": {"components": "/api/components",
                     "state": "/api/state",
                     "sensors": "/api/sensors",
                     "controls": "/api/components/{component}/controls",
                     "start": "/api/sim/start",
                     "docs": "/docs"},
        })

    # ---- self-description ---------------------------------------------------
    @bp.get("/component-types")
    def component_types_api():
        return jsonify({"ok": True, "types": component_catalog()})

    @bp.get("/scenario/schema")
    def scenario_schema_api():
        return jsonify(scenario_json_schema())

    @bp.get("/openapi.json")
    def openapi_json():
        resp = jsonify(build_spec(server_url=request.script_root or "/"))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ---- the written guides, served from docs/ ------------------------------------
    # The OpenAPI document describes the endpoints; these are the how-to pages that
    # ship with the same build, so a client on the other side of the tunnel can read
    # them without the repository.
    def _guide_files() -> list[Path]:
        if not DOCS_DIR.is_dir():
            return []
        return sorted(DOCS_DIR.glob("*.md"), key=lambda p: (p.name != "README.md", p.name))

    @bp.get("/guides")
    def guides():
        out = []
        for p in _guide_files():
            try:
                text = p.read_text(encoding="utf-8")
            except OSError:
                continue
            title = next((ln.lstrip("# ").strip() for ln in text.splitlines()
                          if ln.startswith("# ")), p.stem)
            out.append({"name": p.name, "title": title, "bytes": len(text),
                        "path": f"/api/guides/{p.name}"})
        return jsonify({"ok": True,
                        "docs": out,
                        "index": (f"/api/guides/README.md" if (DOCS_DIR / "README.md").exists()
                                  else None)})

    @bp.get("/guides/<path:name>")
    def guide(name):
        p = (DOCS_DIR / name).resolve()
        if DOCS_DIR.resolve() not in p.parents or not p.is_file():
            return err(EngineError(f"unknown guide '{name}' (see /api/guides)"), 404)
        resp = Response(p.read_text(encoding="utf-8"), mimetype="text/markdown")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @bp.get("/connections")
    def connections():
        return jsonify({"ok": True, "connections": engine.scenario["connections"]})

    @bp.get("/components")
    def components():
        return jsonify({"ok": True, "components": engine.describe_components()})

    @bp.get("/components/<cid>")
    def component_detail(cid):
        snap = engine.snapshot()["components"].get(cid)
        if snap is None:
            return err(EngineError(f"unknown component '{cid}'"), 404)
        return jsonify({"ok": True, "id": cid,
                        "description": engine.describe_components()[cid], "state": snap})

    @bp.get("/components/<cid>/sensors")
    def sensors(cid):
        try:
            return jsonify({"ok": True, "component": cid,
                            "sensors": engine._get(cid).sensor_values()})
        except EngineError as e:
            return err(e, 404)

    @bp.get("/components/<cid>/controls")
    def controls(cid):
        try:
            comp = engine._get(cid)
        except EngineError as e:
            return err(e, 404)
        return jsonify({"ok": True, "component": cid,
                        "controls": comp.control_values(),
                        "specs": {n: {"kind": s.kind, "unit": s.unit, "momentary": s.momentary,
                                      "min": s.min, "max": s.max, "description": s.description}
                                  for n, s in comp.controls.items()}})

    @bp.post("/components/<cid>/controls/<name>")
    def set_control(cid, name):
        body = request.get_json(silent=True) or {}
        if "value" not in body:
            return err(EngineError("request body must contain 'value'"), 400)
        duration = body.get("duration")
        try:
            val = engine.set_control(cid, name, body["value"],
                                     float(duration) if duration is not None else None,
                                     source="rest")
        except (EngineError, ComponentError, ValueError) as e:
            return err(e, 400)
        return jsonify({"ok": True, "component": cid, "control": name, "value": val})

    @bp.post("/controls")
    def set_controls_bulk():
        body = request.get_json(silent=True) or {}
        results, errors = {}, {}
        for cid, ctrls in body.items():
            if not isinstance(ctrls, dict):
                errors[cid] = "expected an object of control=value"
                continue
            for name, value in ctrls.items():
                try:
                    engine.set_control(cid, name, value, source="rest")
                    results[f"{cid}.{name}"] = engine.get_control(cid, name)
                except (EngineError, ComponentError) as e:
                    errors[f"{cid}.{name}"] = str(e)
        code = 400 if errors else 200
        return jsonify({"ok": not errors, "set": results, "errors": errors}), code

    @bp.get("/components/<cid>/params")
    def params(cid):
        try:
            comp = engine._get(cid)
        except EngineError as e:
            return err(e, 404)
        return jsonify({"ok": True, "component": cid, "params": comp.param_values()})

    @bp.route("/components/<cid>/params/<name>", methods=["GET", "POST", "PUT"])
    def param(cid, name):
        try:
            if request.method == "GET":
                return jsonify({"ok": True, "component": cid, "param": name,
                                "value": engine.get_param(cid, name)})
            body = request.get_json(silent=True) or {}
            if "value" not in body:
                return err(EngineError("request body must contain 'value'"), 400)
            val = engine.set_param(cid, name, body["value"], source="rest")
            return jsonify({"ok": True, "component": cid, "param": name, "value": val})
        except (EngineError, ComponentError) as e:
            return err(e, 404 if isinstance(e, EngineError) else 400)

    # ---- aggregated views -----------------------------------------------------
    @bp.get("/sensors")
    def all_sensors():
        return jsonify({"ok": True, "sensors": engine.flat_sensors(),
                        "sim_time": engine.sim_time})

    @bp.get("/state")
    def state():
        return jsonify({"ok": True, **engine.snapshot()})

    # ---- logs -----------------------------------------------------------------
    # `/api/history` is the event log: timestamped things that happened (scenario
    # loaded, simulation started, control written, command rejected). The recorded
    # sensor values are a time series, and they live at `/api/series`.
    @bp.get("/history")
    @bp.get("/events")
    def history():
        try:
            since = _int_arg("since")
            limit = _limit_arg()
        except EngineError as e:
            return err(e, 400)
        kind = request.args.get("kind") or None
        if kind is not None and kind == "":
            kind = None
        out = engine.event_log(since=since, kind=kind, limit=limit)
        return jsonify({"ok": True, "since": since, "kind": kind, **out})

    @bp.get("/commands")
    def commands():
        """The command log: every control/parameter write, who sent it and the result."""
        try:
            since = _int_arg("since")
            limit = _limit_arg()
        except EngineError as e:
            return err(e, 400)
        component = request.args.get("component") or None
        return jsonify({"ok": True, "since": since, "component": component,
                        **engine.command_log(since=since, component=component, limit=limit)})

    @bp.get("/series")
    def series():
        """The recorded sensor time series (the old `/api/history` payload)."""
        data = engine.history_series()
        return jsonify({"ok": True, "points": len(data.get("t") or []), **data})

    # ---- scenario diagram ------------------------------------------------------
    @bp.get("/diagram")
    def diagram():
        return jsonify({"ok": True, **build_diagram(engine.snapshot())})

    @bp.get("/diagram.svg")
    def diagram_svg():
        svg = render_svg(build_diagram(engine.snapshot()))
        resp = Response(svg, mimetype="image/svg+xml")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return bp
