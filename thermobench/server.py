"""Web server entry point.

    python3 -m thermobench.server --scenario scenarios/demo_house.yaml \
        --host 0.0.0.0 --port 8080 [--autostart] [--mqtt-host 127.0.0.1]

Serves the dashboard at / and the REST API at /api/*.
"""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from flask import Flask, Response, send_from_directory

from .api import make_api
from .engine import SimulationEngine

log = logging.getLogger("thermobench")


def create_app(scenario_source, mqtt: dict | None = None, autostart: bool = False) -> Flask:
    engine = SimulationEngine(scenario_source, autostart=autostart)
    app = Flask(__name__,
                static_folder=str(Path(__file__).parent / "static"),
                static_url_path="/static")
    app.config["engine"] = engine
    app.register_blueprint(make_api(engine))
    if mqtt:
        from .mqtt_bridge import MqttBridge
        bridge = MqttBridge(engine, **mqtt)
        bridge.start()
        app.config["mqtt"] = bridge
        log.info("MQTT bridge enabled: %s:%s prefix=%s",
                 mqtt.get("host"), mqtt.get("port", 1883), mqtt.get("prefix", "thermobench"))

    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    @app.get("/docs")
    @app.get("/api/docs")
    def docs():
        from .openapi import swagger_ui_html
        return Response(swagger_ui_html(f"/api/openapi.json", "ThermoBench API"),
                        mimetype="text/html")

    return app


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="thermobench",
        description="ThermoBench L1 home heating/cooling simulator (web dashboard + REST API)")
    p.add_argument("--scenario", required=True, help="path to the scenario YAML file")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--autostart", action="store_true",
                   help="start the live simulation immediately")
    p.add_argument("--mqtt-host", default=None, help="enable MQTT bridge with this broker host")
    p.add_argument("--mqtt-port", type=int, default=1883)
    p.add_argument("--mqtt-prefix", default="thermobench")
    p.add_argument("--mqtt-username", default=None)
    p.add_argument("--mqtt-password", default=None)
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    mqtt = None
    if args.mqtt_host:
        mqtt = {"host": args.mqtt_host, "port": args.mqtt_port, "prefix": args.mqtt_prefix,
                "username": args.mqtt_username, "password": args.mqtt_password}
    app = create_app(args.scenario, mqtt=mqtt, autostart=args.autostart)
    pid_file = os.environ.get("TB_PID_FILE")
    if pid_file:
        Path(pid_file).write_text(str(os.getpid()))
    log.info("serving dashboard on http://%s:%d/ (scenario: %s)",
             args.host, args.port, args.scenario)
    app.run(host=args.host, port=args.port, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
