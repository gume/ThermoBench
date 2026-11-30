# Simulator <-> Home Assistant bridge: MQTT discovery for the simulated plant.
# Only needs an MQTT client and the simulator's REST API.
FROM python:3.12-slim

RUN pip install --no-cache-dir "paho-mqtt>=2.0,<3"

WORKDIR /app
COPY bridge.py /app/bridge.py
COPY controller_entities.py /app/controller_entities.py

ENV PYTHONUNBUFFERED=1
CMD ["python3", "/app/bridge.py"]
