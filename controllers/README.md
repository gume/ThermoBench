# Controllers

External brains that drive the simulated plant through its controls and sensors.

```
controllers/<name>/
  controller.json    # metadata listed by GET /rapi/controllers and used by tbctl ctl
  ...                # code + Dockerfile
```

Each controller is optional and independent of the simulator: it may run as a container
(`docker-compose.yml`, profile `controllers`), or anywhere else that can reach the MQTT
broker or the REST API. Several may run at once, and they may come and go while the
simulation keeps running.

```bash
bin/tbctl controllers          # list local containers + registered remote controllers
bin/tbctl ctl heatpumpsn up    # start one
bin/tbctl ctl heatpumpsn down
```

* Concept, lifecycle, registry and how to write your own:
  [docs/CONTROLLERS.md](../docs/CONTROLLERS.md)
* How a scenario exposes topics for a controller: [docs/SCENARIO.md](../docs/SCENARIO.md)

## Available controllers

| name | transport | what it does |
|---|---|---|
| [heatpumpsn](heatpumpsn) | MQTT | emulation of the HeatpumpsN ESP32 firmware: heater, three pump relays and a pulsed three-way mixer |
