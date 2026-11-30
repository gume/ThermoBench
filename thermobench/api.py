"""REST API for the simulator (Flask blueprint factory)."""
from __future__ import annotations

from flask import Blueprint, Response, jsonify, request

from .component import ComponentError
from .diagram import build_diagram, render_svg
from .engine import EngineError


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
        engine.start_live()
        return jsonify({"ok": True, **engine.status()})

    @bp.post("/sim/stop")
    def sim_stop():
        engine.stop_live()
        return jsonify({"ok": True, **engine.status()})

    @bp.post("/sim/restart")
    def sim_restart():
        run = None
        body = request.get_json(silent=True) or {}
        if "run" in body:
            run = bool(body["run"])
        engine.restart(run=run)
        return jsonify({"ok": True, **engine.status()})

    @bp.post("/sim/step")
    def sim_step():
        if engine.running:
            return err(EngineError("simulation is running in live mode; stop it before stepping"), 409)
        body = request.get_json(silent=True) or {}
        try:
            steps = int(body.get("steps", 1))
            dt = body.get("dt")
            t = engine.step(steps, float(dt) if dt is not None else None)
        except (EngineError, ValueError) as e:
            return err(e, 400)
        return jsonify({"ok": True, "sim_time": t})

    # ---- scenario / components ----------------------------------------------
    @bp.get("/scenario")
    def scenario():
        return jsonify({"ok": True, "scenario": engine.scenario})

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
                                     float(duration) if duration is not None else None)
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
                    engine.set_control(cid, name, value)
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
            val = engine.set_param(cid, name, body["value"])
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

    @bp.get("/history")
    def history():
        return jsonify({"ok": True, **engine.history_series()})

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
