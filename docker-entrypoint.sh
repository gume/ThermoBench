#!/bin/sh
# Container entrypoint: runs the simulator web server (dashboard + REST API).
# Config via environment:
#   TB_SCENARIO   scenario file, relative to /app   (default scenarios/demo_house.yaml)
#   CONTAINER_PORT  listen port inside the container (default 8080)
#   TB_MQTT_HOST  if set, enables the MQTT bridge to this broker
#   TB_AUTOSTART  "1" starts the live simulation immediately
set -eu
cd /app
args="--host 0.0.0.0 --port ${CONTAINER_PORT:-8080} --scenario ${TB_SCENARIO:-scenarios/demo_house.yaml}"
if [ -n "${TB_MQTT_HOST:-}" ]; then
  args="$args --mqtt-host $TB_MQTT_HOST"
fi
if [ "${TB_AUTOSTART:-0}" = "1" ]; then
  args="$args --autostart"
fi
echo "[entrypoint] python3 -m thermobench.server $args $*"
exec python3 -m thermobench.server $args "$@"
