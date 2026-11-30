"""Optional MQTT bridge.

Two topic layers are served at once:

1. The generic simulator layer, always on:
     publish   {prefix}/{sim}/time                            sim time in seconds
     publish   {prefix}/{sim}/status                          online / offline (retained)
     publish   {prefix}/{sim}/sensors/{component}/{sensor}     every sensor, each tick
     publish   {prefix}/{sim}/controls/{component}/{control}   every control, each tick
     subscribe {prefix}/{sim}/control/{component}/{control}/set   payload: JSON or raw
     subscribe {prefix}/{sim}/control/{component}/{control}/pulse payload: seconds, or ""
     subscribe {prefix}/{sim}/param/{component}/{param}/set        payload: JSON or raw
     subscribe {prefix}/{sim}/sim/{start|stop|restart|step}        payload ignored

   The control values are published so that a controller (Home Assistant, a pod,
   your own script) can mirror the plant state without polling the REST API. The
   ``/pulse`` topic drives a momentary control for a duration, which is what a
   stateless MQTT client (e.g. an HA button) needs: the simulator releases the
   control itself.

2. The scenario's own mapping (``mqtt:`` section), used by external controllers that
   speak their own contract, e.g. the HeatpumpsN firmware:
     subscribe  whatever the controller publishes (its relay states)
     publish    whatever it needs as input (its temperature probes)

The mapping is rebuilt whenever the scenario is reloaded, so switching scenarios keeps
the controller topics consistent.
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
        self._mapped_topics: list[str] = []
        self._announced_sim: str | None = None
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
        self.engine.add_reload_listener(lambda _engine: self._resubscribe())

    # ---- connections -------------------------------------------------------------
    def start(self) -> None:
        def _connect_loop():
            while True:
                try:
                    # a client that mirrors the plant (Home Assistant, a dashboard)
                    # needs to know when the simulator goes away
                    self.client.will_set(self._status_topic(self.engine.name), "offline",
                                         retain=True)
                    self.client.connect(self.host, self.port, keepalive=30)
                    self.client.loop_start()
                    log.info("MQTT connected to %s:%s", self.host, self.port)
                    return
                except Exception as e:
                    log.warning("MQTT connect to %s:%s failed (%s); retrying in 5s",
                                self.host, self.port, e)
                    threading.Event().wait(5)
        threading.Thread(target=_connect_loop, name="thermobench-mqtt", daemon=True).start()

    def _status_topic(self, sim: str) -> str:
        return f"{self.prefix}/{sim}/status"

    def _generic_topics(self) -> list:
        sim = self.engine.name
        return [f"{self.prefix}/{sim}/control/+/+/set",
                f"{self.prefix}/{sim}/control/+/+/pulse",
                f"{self.prefix}/{sim}/param/+/+/set",
                f"{self.prefix}/{sim}/sim/+"]

    def _mapped(self) -> list:
        mqtt_map = getattr(self.engine, "mqtt_map", None)
        return mqtt_map.topics() if mqtt_map is not None else []

    def _resubscribe(self) -> None:
        """Re-bind subscriptions after a scenario switch (drops the old mapping)."""
        try:
            if not self.client.is_connected():
                return
            for topic in self._mapped_topics:
                self.client.unsubscribe(topic)
            self._subscribe_all()
        except Exception as e:
            log.warning("MQTT resubscribe failed: %s", e)

    def _subscribe_all(self) -> None:
        for topic in self._generic_topics():
            self.client.subscribe(topic)
        self._mapped_topics = self._mapped()
        for topic in self._mapped_topics:
            self.client.subscribe(topic)
            log.info("MQTT mapped subscribe %s", topic)

    def _announce(self, sim: str) -> None:
        """Publish the presence flag for the active scenario; retire the previous one."""
        previous = self._announced_sim
        if previous and previous != sim:
            self.client.publish(self._status_topic(previous), "offline", retain=True)
        self.client.publish(self._status_topic(sim), "online", retain=True)
        self._announced_sim = sim

    # ---- publishing -----------------------------------------------------------
    def _on_tick(self, sim_time: float, flat: dict) -> None:
        try:
            if not self.client.is_connected():
                return
            sim = self.engine.name
            if self._announced_sim != sim:
                self._announce(sim)
            for key, value in flat.items():
                cid, sname = key.split(".", 1)
                # on/off sensors travel as JSON booleans: "True" would not match
                # the payload_on/payload_off a discovery-driven client expects
                payload = json.dumps(value) if isinstance(value, bool) else value
                self.client.publish(f"{self.prefix}/{sim}/sensors/{cid}/{sname}", payload)
            for cid, comp in self.engine.components.items():
                for cname, value in comp.control_values().items():
                    self.client.publish(f"{self.prefix}/{sim}/controls/{cid}/{cname}",
                                        json.dumps(value))
            self.client.publish(f"{self.prefix}/{sim}/time", sim_time)
            mqtt_map = getattr(self.engine, "mqtt_map", None)
            if mqtt_map is not None and mqtt_map.publish:
                for topic, payload, retain in mqtt_map.payloads(flat):
                    self.client.publish(topic, payload, retain=retain)
        except Exception as e:
            log.warning("MQTT publish failed: %s", e)

    # ---- subscribing ------------------------------------------------------------
    def _on_connect(self, client, userdata, flags, rc):
        if rc != 0:
            log.warning("MQTT connect rc=%s", rc)
            return
        self._subscribe_all()
        sim = self.engine.name
        self._announce(sim)
        log.info("MQTT subscribed under %s/%s/... (%d mapped topics)",
                 self.prefix, sim, len(self._mapped_topics))

    def _on_message(self, client, userdata, msg):
        parts = msg.topic.split("/")
        payload = msg.payload.decode(errors="replace").strip()
        try:
            value = json.loads(payload)
        except ValueError:
            value = payload
        # 1. scenario mapping first: the controller's own contract
        mqtt_map = getattr(self.engine, "mqtt_map", None)
        if mqtt_map is not None:
            rule = mqtt_map.match(msg.topic)
            if rule is not None:
                try:
                    self.engine.set_control(rule.component, rule.control,
                                            mqtt_map.control_value(rule, payload))
                except Exception as e:
                    log.warning("MQTT mapped control on %s failed: %s", msg.topic, e)
                return
        # 2. generic simulator topics: {prefix}/{sim}/control|param|sim/<comp>/<name>/<op>
        try:
            if len(parts) >= 5 and parts[2] == "control":
                cid, name = parts[3], parts[4]
                op = parts[5] if len(parts) > 5 else "set"
                if op == "pulse":
                    duration = value if isinstance(value, (int, float)) else 1.0
                    self.engine.set_control(cid, name, True, float(duration))
                else:
                    self.engine.set_control(cid, name, value)
            elif len(parts) >= 5 and parts[2] == "param":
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
