"""Optional MQTT bridge.

Topics (prefix = e.g. "thermobench", sim = scenario name):
  publish  {prefix}/{sim}/time                              sim time in seconds
  publish  {prefix}/{sim}/sensors/{component}/{sensor}      every sensor value, each tick
  subscribe {prefix}/{sim}/control/{component}/{control}/set   payload: value (JSON or raw)
  subscribe {prefix}/{sim}/param/{component}/{param}/set       payload: value
  subscribe {prefix}/{sim}/sim/{start|stop|restart|step}       payload ignored
"""
from __future__ import annotations

import json
import logging
import threading

log = logging.getLogger("thermobench.mqtt")


class MqttBridge:
    def __init__(self, engine, host: str, port: int = 1883, prefix: str = "thermobench",
                 username: str | None = None, password: str | None = None,
                 client_id: str = "thermobench-sim"):
        self.engine = engine
        self.host = host
        self.port = int(port)
        self.prefix = prefix.strip("/")
        try:
            import paho.mqtt.client as mqtt
        except ImportError as e:
            raise RuntimeError("paho-mqtt is not installed; MQTT bridge unavailable") from e
        self.client = mqtt.Client(client_id=client_id, clean_session=True)
        if username:
            self.client.username_pw_set(username, password)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.engine.add_listener(self._on_tick)

    def start(self) -> None:
        def _connect_loop():
            while True:
                try:
                    self.client.connect(self.host, self.port, keepalive=30)
                    self.client.loop_start()
                    log.info("MQTT connected to %s:%s", self.host, self.port)
                    return
                except Exception as e:
                    log.warning("MQTT connect to %s:%s failed (%s); retrying in 5s",
                                self.host, self.port, e)
                    threading.Event().wait(5)
        threading.Thread(target=_connect_loop, name="thermobench-mqtt", daemon=True).start()

    # ---- publishing -----------------------------------------------------------
    def _on_tick(self, sim_time: float, flat: dict) -> None:
        try:
            if not self.client.is_connected():
                return
            sim = self.engine.name
            for key, value in flat.items():
                cid, sname = key.split(".", 1)
                self.client.publish(f"{self.prefix}/{sim}/sensors/{cid}/{sname}", value)
            self.client.publish(f"{self.prefix}/{sim}/time", sim_time)
        except Exception as e:
            log.warning("MQTT publish failed: %s", e)

    # ---- subscribing ------------------------------------------------------------
    def _on_connect(self, client, userdata, flags, rc):
        if rc != 0:
            log.warning("MQTT connect rc=%s", rc)
            return
        sim = self.engine.name
        client.subscribe(f"{self.prefix}/{sim}/control/+/+/set")
        client.subscribe(f"{self.prefix}/{sim}/param/+/+/set")
        client.subscribe(f"{self.prefix}/{sim}/sim/+")
        log.info("MQTT subscribed under %s/%s/...", self.prefix, sim)

    def _on_message(self, client, userdata, msg):
        parts = msg.topic.split("/")
        payload = msg.payload.decode().strip()
        try:
            value = json.loads(payload)
        except ValueError:
            value = payload
        try:
            if len(parts) == 5 and parts[2] == "control":
                self.engine.set_control(parts[3], parts[4], value)
            elif len(parts) == 5 and parts[2] == "param":
                self.engine.set_param(parts[3], parts[4], value)
            elif len(parts) == 4 and parts[2] == "sim":
                cmd = parts[3]
                if cmd == "start":
                    self.engine.start_live()
                elif cmd == "stop":
                    self.engine.stop_live()
                elif cmd == "restart":
                    self.engine.restart()
                elif cmd == "step":
                    self.engine.step(1)
                else:
                    log.warning("unknown sim command %s", cmd)
        except Exception as e:
            log.warning("MQTT command on %s failed: %s", msg.topic, e)
